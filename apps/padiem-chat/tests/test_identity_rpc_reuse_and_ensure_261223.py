"""#261223: identity RPC reuse recording, one ask per read, and the ensured answer.

Each contract is measured with a local stub (0.25 s per call):
1. ``identity_rpc_client reused=`` compares against every pooled connection the
   client still holds: alternating pooled reads are reused, a connection opened
   under concurrency is not.
2. One request does not ask the same read twice: the strict B62/B54 cross-check
   runs once before the ensure retry; the engine file target reads the pairing
   directory and the owner scope together.
3. The ok answer to ``ensure_connector_context_for_product_user`` is remembered
   in the existing owner-scope window; a refusal never is; logout, deletion,
   credential change, disconnect and pairing/owner change drop it at once.
"""
from __future__ import annotations

import asyncio
import datetime
import ipaddress
import json
import logging
import ssl
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from app import local_service_bridge, pc_work_context as pcx
from app import oracle_mesh_engine_auth as engine_auth
from app.auth_validation_cache import drop_cached_owner_scope_of, invalidate_auth_cache
from app.control_plane_identity import IdentityBridgeError
from app.identity_call_cache import CachedIdentityAuthority

TENANT = "tenant-fixture-261223"
SID = "session-fixture-261223"
B54_SID = "session-b54-fixture-261223"
OWNER = "usr_" + "f" * 32
SUBJECT = "subject-fixture-261223"
DELAY = 0.25
DEADLINE = 20.0
# Together: about one 0.25 s delay. Apart: two or more.
ONE_LEG_SECONDS = 0.42


def _bridge_error(code: str) -> IdentityBridgeError:
    return IdentityBridgeError(503, code, "fixture")


class _DelayedAuthority:
    """The identity authority behind the cache, 0.25 s per RPC, counting."""

    def __init__(self, *, scope_ready: bool = False, ensure_fails: bool = False):
        self.scope_ready = scope_ready
        self.ensure_fails = ensure_fails
        self.calls: list[str] = []
        self.ensure_calls = 0

    async def _enter(self, name: str):
        self.calls.append(name)
        await asyncio.sleep(DELAY)

    async def resolve_product_user_for_subject(self, *, product_id, canonical_subject_id):
        await self._enter("resolve_product_user_for_subject")
        return OWNER

    async def resolve_auth_session(self, *, session_id):
        await self._enter("resolve_auth_session")
        return SimpleNamespace(
            session_id=session_id, tenant_id=TENANT,
            subject=SimpleNamespace(subject_id=SUBJECT),
        )

    async def resolve_current_auth_session(self, *, product_id, product_user_id):
        await self._enter("resolve_current_auth_session")
        return SimpleNamespace(
            session_id=B54_SID, product_id=product_id, tenant_id=TENANT,
            subject=SimpleNamespace(subject_id=SUBJECT),
        )

    async def resolve_connector_owner_scope(self, *, session_id):
        await self._enter("resolve_connector_owner_scope")
        if not self.scope_ready:
            raise _bridge_error("canonical_scope_not_established")
        return {"account_ref": "acct-261223", "workspace_ref": TENANT,
                "owner_subject_id": SUBJECT}

    async def ensure_connector_context_for_product_user(self, *, product_user_id):
        await self._enter("ensure_connector_context_for_product_user")
        self.ensure_calls += 1
        if self.ensure_fails:
            raise _bridge_error("connector_context_ensure_rpc_disabled")
        self.scope_ready = True
        return None


class _Pairing:
    def __init__(self, *, delay: float = 0.0, has_link: bool = True, error=None):
        self.delay = delay
        self.has_link = has_link
        self.error = error
        self.asked = 0

    async def list_helper_update_preferences(self, *, user_id):
        self.asked += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error is not None:
            raise self.error
        if self.has_link and user_id == OWNER:
            return [{"link_id": "link-261223", "mesh_node_id": "node-own"}]
        return []


class _Links:
    def __init__(self, *, delay: float = 0.0, error=None):
        self.delay = delay
        self.error = error
        self.asked = 0

    async def links_for_owner(self, *, user_id):
        self.asked += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error is not None:
            raise self.error
        return [{
            "link_id": "link-261223", "user_id": OWNER, "mesh_node_id": "node-own",
            "label": "owner pc", "state": "active", "paused_at": None,
            "roots": [{"root_ref": None, "label": "D", "path": "D:", "state": "active"}],
        }]


def _state(authority, **extra):
    return SimpleNamespace(
        control_plane_identity_authority=authority,
        auth_validation_cache=None,
        settings=SimpleNamespace(local_verify_enabled=False),
        **extra,
    )


def _request(authority, **extra):
    return SimpleNamespace(app=SimpleNamespace(state=_state(authority, **extra)))


async def _b54(_authority, _owner_id):
    return SimpleNamespace(auth_session=SimpleNamespace(
        session_id=B54_SID, tenant_id=TENANT,
        subject=SimpleNamespace(subject_id=SUBJECT)))


def _scope_patches(authority):
    async def b62(_request, owner_id):
        return TENANT, await authority.resolve_auth_session(session_id=SID)

    return (
        patch("app.pc_work_context._resolve_owner_session", side_effect=b62),
        patch(
            "padiem_control_plane.b54_identity_bridge.resolve_current_b54_canonical_session",
            side_effect=_b54,
        ),
        patch("app.pc_work_context.pc_scope_tenant_only_enabled", lambda: False),
        patch("app.pc_work_context.account_key_mode_enabled", lambda: False),
    )


# ---------------------------------------------------------------- 1. reuse recording

def _self_signed(tmp: Path) -> tuple[Path, Path]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name)
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
            critical=False)
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = tmp / "cert.pem", tmp / "key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption()))
    return cert_path, key_path


class _StubServer:
    """Local TLS identity stub: counts sockets and which one served each call."""

    def __init__(self):
        self.connections = 0
        self.requests_per_connection: dict[int, int] = {}

    async def handle(self, reader, writer):
        self.connections += 1
        cid = self.connections
        self.requests_per_connection[cid] = 0
        try:
            while True:
                head = await reader.readuntil(b"\r\n\r\n")
                lines = head.decode("latin-1").split("\r\n")
                length = sum(
                    int(line.split(":", 1)[1]) for line in lines[1:]
                    if line.lower().startswith("content-length:")
                )
                if length:
                    await reader.readexactly(length)
                self.requests_per_connection[cid] += 1
                answer = json.dumps({"ok": True}).encode()
                writer.write(
                    b"HTTP/1.1 200 OK\r\ncontent-type: application/json\r\n"
                    + f"content-length: {len(answer)}\r\n\r\n".encode()
                    + answer
                )
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()


class _Lines(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines: list[str] = []

    def emit(self, record):
        self.lines.append(record.getMessage())


@pytest.mark.asyncio
async def test_a_pooled_connection_alternating_with_another_is_recorded_as_reused(tmp_path):
    """Two pooled sockets take turns; every call after them is still a reuse."""
    async def scenario():
        cert, key = _self_signed(tmp_path)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        stub = _StubServer()
        server = await asyncio.start_server(stub.handle, "127.0.0.1", 0, ssl=context)
        port = server.sockets[0].getsockname()[1]
        client = httpx.AsyncClient(
            verify=False, follow_redirects=False,
            limits=httpx.Limits(keepalive_expiry=75.0),
        )
        binding = local_service_bridge.HttpRpcBinding(
            f"https://127.0.0.1:{port}", "s" * 32, client=client)
        lines = _Lines()
        log = local_service_bridge._IDENTITY_RPC_LOG
        log.addHandler(lines)
        log.setLevel(logging.INFO)
        payload = {"product_id": "b62", "product_user_id": OWNER}
        try:
            # The cross-check shape opens two pooled connections at once.
            await asyncio.gather(
                binding.resolve_current_auth_session(payload),
                binding.resolve_current_auth_session(payload),
            )
            lines.lines.clear()
            for _ in range(3):
                await asyncio.gather(
                    binding.resolve_current_auth_session(payload),
                    binding.resolve_current_auth_session(payload),
                )
                await binding.resolve_connector_owner_scope({"session_id": SID})
                await binding.ensure_connector_context_for_product_user(payload)
        finally:
            log.removeHandler(lines)
            await client.aclose()
            server.close()
            await server.wait_closed()
        return stub, lines.lines

    stub, lines = await asyncio.wait_for(scenario(), timeout=DEADLINE)
    assert len(lines) == 12, lines
    assert all("reused=false" not in line for line in lines), lines
    assert all("reused=true" in line for line in lines), lines
    assert stub.connections == 2, stub.requests_per_connection


@pytest.mark.asyncio
async def test_a_connection_opened_under_concurrency_is_still_recorded_as_new(tmp_path):
    """A third concurrent call needs a third socket, and that one is not a reuse."""
    async def scenario():
        cert, key = _self_signed(tmp_path)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        stub = _StubServer()
        server = await asyncio.start_server(stub.handle, "127.0.0.1", 0, ssl=context)
        port = server.sockets[0].getsockname()[1]
        client = httpx.AsyncClient(
            verify=False, follow_redirects=False,
            limits=httpx.Limits(keepalive_expiry=75.0),
        )
        binding = local_service_bridge.HttpRpcBinding(
            f"https://127.0.0.1:{port}", "s" * 32, client=client)
        lines = _Lines()
        log = local_service_bridge._IDENTITY_RPC_LOG
        log.addHandler(lines)
        log.setLevel(logging.INFO)
        payload = {"product_id": "b62", "product_user_id": OWNER}
        try:
            await asyncio.gather(
                binding.resolve_current_auth_session(payload),
                binding.resolve_current_auth_session(payload),
            )
            lines.lines.clear()
            await asyncio.gather(
                binding.resolve_current_auth_session(payload),
                binding.resolve_connector_owner_scope({"session_id": SID}),
                binding.ensure_connector_context_for_product_user(payload),
            )
        finally:
            log.removeHandler(lines)
            await client.aclose()
            server.close()
            await server.wait_closed()
        return stub, lines.lines

    stub, lines = await asyncio.wait_for(scenario(), timeout=DEADLINE)
    assert stub.connections == 3
    assert sum("reused=false" in line for line in lines) == 1, lines
    assert sum("reused=true" in line for line in lines) == 2, lines


# ---------------------------------------------------------------- 2. one ask per read

@pytest.mark.asyncio
async def test_a_missing_scope_does_not_ask_the_owner_scope_again_before_ensure():
    inner = _DelayedAuthority()
    authority = CachedIdentityAuthority(inner)
    request = _request(authority, pc_device_pairing_store=_Pairing())
    patches = _scope_patches(authority)
    started = time.monotonic()
    with patches[0], patches[1], patches[2], patches[3]:
        result = await asyncio.wait_for(
            pcx._resolve_connector_scope_now(request, owner_id=OWNER, workspace_id=TENANT),
            timeout=DEADLINE,
        )
    elapsed = time.monotonic() - started
    assert result.ready is True and result.account_ref == "acct-261223"
    assert inner.ensure_calls == 1
    # One initial read (not established) and one after the ensure create it.
    assert inner.calls.count("resolve_connector_owner_scope") == 2, inner.calls
    # Three serial legs (sessions, scope, ensure) + the created scope: 1.0 s.
    assert elapsed >= DELAY
    assert elapsed < ONE_LEG_SECONDS * 4.2, elapsed


@pytest.mark.asyncio
async def test_engine_files_reads_the_directory_and_the_owner_scope_together():
    scope = {"account_ref": "acct-261223", "workspace_ref": TENANT}

    async def owner_scope(*, session_id):
        await asyncio.sleep(DELAY)
        return scope

    authority = SimpleNamespace(resolve_connector_owner_scope=owner_scope)
    links = _Links(delay=DELAY)
    state = SimpleNamespace(
        oracle_mesh_return_source=SimpleNamespace(
            configured=True, execution_mode=engine_auth.EXECUTION_MODE_MESH),
        control_plane_identity_authority=authority,
        pc_device_pairing_store=links,
    )
    request = SimpleNamespace(app=SimpleNamespace(state=state))
    started = time.monotonic()
    target, refusal = await asyncio.wait_for(engine_auth._engine_pc_files_target(
        request, session=SimpleNamespace(session_id=B54_SID, tenant_id=TENANT),
        selected_device_id=None, user_id=OWNER,
    ), timeout=DEADLINE)
    elapsed = time.monotonic() - started
    assert refusal is None and target["authorized"] is True
    assert links.asked == 1
    assert elapsed >= DELAY
    assert elapsed < ONE_LEG_SECONDS, elapsed


@pytest.mark.asyncio
async def test_one_failed_leg_keeps_the_earlier_refusal_and_leaves_no_task():
    async def owner_scope(*, session_id):
        raise _bridge_error("canonical_scope_not_established")

    authority = SimpleNamespace(resolve_connector_owner_scope=owner_scope)
    state = SimpleNamespace(
        oracle_mesh_return_source=SimpleNamespace(
            configured=True, execution_mode=engine_auth.EXECUTION_MODE_MESH),
        control_plane_identity_authority=authority,
        pc_device_pairing_store=_Links(error=RuntimeError("directory unreadable")),
    )
    request = SimpleNamespace(app=SimpleNamespace(state=state))
    before = asyncio.all_tasks()
    target, refusal = await asyncio.wait_for(engine_auth._engine_pc_files_target(
        request, session=SimpleNamespace(session_id=B54_SID, tenant_id=TENANT),
        selected_device_id=None, user_id=OWNER,
    ), timeout=DEADLINE)
    assert target is None and refusal.status_code == 503
    assert json.loads(bytes(refusal.body))["error"]["code"] == "oracle_mesh_device_directory_unavailable"
    assert not (asyncio.all_tasks() - before)


@pytest.mark.asyncio
async def test_a_cancelled_directory_read_leaves_nothing_running():
    started = asyncio.Event()

    async def owner_scope(*, session_id):
        started.set()
        await asyncio.sleep(DELAY * 20)
        return {"account_ref": "acct", "workspace_ref": TENANT}

    class SlowLinks(_Links):
        async def links_for_owner(self, *, user_id):
            await asyncio.sleep(DELAY * 20)
            return []

    authority = SimpleNamespace(resolve_connector_owner_scope=owner_scope)
    state = SimpleNamespace(
        oracle_mesh_return_source=SimpleNamespace(
            configured=True, execution_mode=engine_auth.EXECUTION_MODE_MESH),
        control_plane_identity_authority=authority,
        pc_device_pairing_store=SlowLinks(),
    )
    request = SimpleNamespace(app=SimpleNamespace(state=state))
    before = asyncio.all_tasks()
    task = asyncio.ensure_future(engine_auth._engine_pc_files_target(
        request, session=SimpleNamespace(session_id=B54_SID, tenant_id=TENANT),
        selected_device_id=None, user_id=OWNER,
    ))
    await asyncio.wait_for(started.wait(), timeout=DEADLINE)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0)
    assert not (asyncio.all_tasks() - before)


# ---------------------------------------------------------------- 3. the ensured answer

@pytest.mark.asyncio
async def test_a_successful_ensure_is_remembered_and_a_refusal_is_not():
    inner = _DelayedAuthority(scope_ready=True)
    authority = CachedIdentityAuthority(inner)
    started = time.monotonic()
    await asyncio.wait_for(authority.ensure_connector_context_for_product_user(
        product_user_id=OWNER), timeout=DEADLINE)
    await asyncio.wait_for(authority.ensure_connector_context_for_product_user(
        product_user_id=OWNER), timeout=DEADLINE)
    assert inner.ensure_calls == 1
    assert time.monotonic() - started < ONE_LEG_SECONDS

    refused = _DelayedAuthority(scope_ready=True, ensure_fails=True)
    refusing = CachedIdentityAuthority(refused)
    for _ in range(2):
        with pytest.raises(IdentityBridgeError) as caught:
            await refusing.ensure_connector_context_for_product_user(product_user_id=OWNER)
        assert caught.value.code == "connector_context_ensure_rpc_disabled"
    assert refused.ensure_calls == 2


@pytest.mark.asyncio
async def test_the_ensured_answer_is_dropped_by_logout_deletion_disconnect_and_owner_change():
    inner = _DelayedAuthority(scope_ready=True)
    authority = CachedIdentityAuthority(inner)
    request = _request(authority)

    # Logout, account deletion and credential change go through this helper.
    await authority.ensure_connector_context_for_product_user(product_user_id=OWNER)
    assert inner.ensure_calls == 1
    await invalidate_auth_cache(request, user_id=OWNER)
    await authority.ensure_connector_context_for_product_user(product_user_id=OWNER)
    assert inner.ensure_calls == 2

    # Disconnect, withdrawal, pairing and owner change go through this helper.
    drop_cached_owner_scope_of(request, OWNER)
    await authority.ensure_connector_context_for_product_user(product_user_id=OWNER)
    assert inner.ensure_calls == 3

    # Another account's drop never removes this owner's answer.
    drop_cached_owner_scope_of(request, "usr_" + "0" * 32)
    await authority.ensure_connector_context_for_product_user(product_user_id=OWNER)
    assert inner.ensure_calls == 3


def test_the_ensured_answer_lives_in_the_owner_scope_generation():
    from app import worker_cache_generation as generation

    assert generation.IDENTITY_OWNER_SCOPE != generation.IDENTITY_AUTH_SESSION
    from app.identity_call_cache import _scope_of_key

    assert _scope_of_key("ownercontext:" + "a" * 64) == generation.IDENTITY_OWNER_SCOPE

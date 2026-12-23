"""#261223: identity RPC reuse recording, one ask per read, and the ensured answer.

Each contract is measured with a local stub (0.25 s per call):
1. ``identity_rpc_client reused=`` compares against every pooled connection the
   client still holds: alternating pooled reads are reused, a connection opened
   under concurrency is not.
2. One request does not ask the same read twice: the strict B62/B54 cross-check
   runs once before the ensure retry; the engine file target reads the pairing
   directory and the owner scope together.
3. The ok answer to ``ensure_connector_context_for_product_user`` is never
  remembered: it is the authority's judgement of the account at that moment.
"""
from __future__ import annotations

import asyncio
import datetime
import gc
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


def _response_on(connection):
    stream = SimpleNamespace(get_extra_info=lambda _name: connection)
    return SimpleNamespace(extensions={"network_stream": stream})


class _Connection:
    pass


def test_a_connection_opened_after_the_pool_emptied_is_new_not_first():
    seen = local_service_bridge._LiveConnections()
    one, two = _Connection(), _Connection()
    answers = [local_service_bridge._connection_reused(_response_on(c), seen)[0]
               for c in (one, two, one, two, one)]
    assert answers == ["first", "false", "true", "true", "true"]
    del one, two
    gc.collect()
    assert len(seen) == 0
    assert local_service_bridge._connection_reused(_response_on(_Connection()), seen)[0] == "false"


def test_a_connection_that_cannot_be_held_weakly_never_fails_the_call():
    seen = local_service_bridge._LiveConnections()
    assert local_service_bridge._connection_reused(_response_on(object()), seen) == ("unknown", seen)


@pytest.mark.asyncio
async def test_ensures_sent_together_after_an_idle_pool_each_open_a_connection(tmp_path):
    """Why the ensure is slow: hourly per owner and sent together, it finds no
    pooled connection, so each one pays a real handshake."""
    cert, key = _self_signed(tmp_path)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    stub, lines = _StubServer(), _Lines()
    server = await asyncio.start_server(stub.handle, "127.0.0.1", 0, ssl=context)
    client = httpx.AsyncClient(
        verify=False, limits=httpx.Limits(keepalive_expiry=0.2))
    binding = local_service_bridge.HttpRpcBinding(
        f"https://127.0.0.1:{server.sockets[0].getsockname()[1]}", "s" * 32, client=client)
    log = local_service_bridge._IDENTITY_RPC_LOG
    log.addHandler(lines)
    log.setLevel(logging.INFO)
    try:
        await binding.resolve_current_auth_session({"product_id": "b62"})
        await asyncio.sleep(0.4)
        await asyncio.gather(*(
            binding.ensure_connector_context_for_product_user({"product_user_id": str(n)})
            for n in range(3)))
    finally:
        log.removeHandler(lines)
        await client.aclose()
        server.close()
        await server.wait_closed()
    assert stub.connections == 4
    assert sum("reused=false" in line for line in lines.lines) == 3, lines.lines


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


# ---------------------------------------------------------------- 3. the ensure answer

@pytest.mark.asyncio
async def test_an_ensure_ok_is_not_remembered_for_an_account_stopped_elsewhere():
    """Suspension, withdrawal, a cut link or a tenant change made by another
    product sends this host no signal. The next ask, in either worker, must
    reach the authority and be refused."""
    inner = _DelayedAuthority(scope_ready=True)
    workers = [CachedIdentityAuthority(inner), CachedIdentityAuthority(inner)]
    for worker in workers:
        await worker.ensure_connector_context_for_product_user(product_user_id=OWNER)
    assert inner.ensure_calls == 2
    inner.ensure_fails = True
    for worker in workers:
        with pytest.raises(IdentityBridgeError):
            await worker.ensure_connector_context_for_product_user(product_user_id=OWNER)
    assert inner.ensure_calls == 4


@pytest.mark.asyncio
async def test_a_scope_missing_again_after_an_ok_is_really_repaired():
    """A repair asks only after "no scope": an old ok must not stand in for it."""
    inner = _DelayedAuthority(scope_ready=True)
    authority = CachedIdentityAuthority(inner)
    await authority.ensure_connector_context_for_product_user(product_user_id=OWNER)
    inner.scope_ready = False
    patches = _scope_patches(authority)
    with patches[0], patches[1], patches[2], patches[3]:
        result = await pcx._resolve_connector_scope_now(
            _request(authority, pc_device_pairing_store=_Pairing()),
            owner_id=OWNER, workspace_id=TENANT)
    assert result.ready is True
    assert inner.ensure_calls == 2


@pytest.mark.asyncio
async def test_a_stopped_account_does_not_resume_pc_work_on_an_earlier_ok():
    inner = _DelayedAuthority(scope_ready=True)
    authority = CachedIdentityAuthority(inner)
    await authority.ensure_connector_context_for_product_user(product_user_id=OWNER)
    inner.scope_ready, inner.ensure_fails = False, True
    patches = _scope_patches(authority)
    with patches[0], patches[1], patches[2], patches[3]:
        result = await pcx._resolve_connector_scope_now(
            _request(authority, pc_device_pairing_store=_Pairing()),
            owner_id=OWNER, workspace_id=TENANT)
    assert result.ready is False
    assert inner.ensure_calls == 2


# ---------------------------------------------------------------- verdicts stay the same

@pytest.mark.parametrize("key_mode", [False, True])
@pytest.mark.parametrize("tenant_only", [False, True])
@pytest.mark.parametrize("require_strict", [False, True])
@pytest.mark.asyncio
async def test_every_switch_pair_keeps_the_verdict_and_repairs_only_after_strict(
        tenant_only, key_mode, require_strict):
    """The strict cross-check always runs before the repair, once when it was
    already the first resolution and after the looser one otherwise."""
    missing = pcx.PcConnectorScope(status="not_established")
    ready = pcx.PcConnectorScope(status="ready", account_ref="a", workspace_ref="w")
    refused = pcx.PcConnectorScope(status="owner_unavailable")
    loose_first = (tenant_only or key_mode) and not require_strict
    for strict_answer, link, expected in (
        (missing, True, "ready"), (missing, False, "not_established"),
        (refused, True, "owner_unavailable"),
        (ready, True, "ready"),
    ):
        seen, ensured = [], []

        async def crosscheck(_request, *, owner_id, workspace_id, pc_scope_tenant_only=False):
            seen.append("tenant" if pc_scope_tenant_only else "strict")
            if pc_scope_tenant_only:
                return missing
            return ready if ensured else strict_answer

        async def by_key(_request, *, owner_id, workspace_id):
            seen.append("key")
            return missing

        async def ensure(*, product_user_id):
            assert seen[-1] == "strict"
            ensured.append(product_user_id)

        request = _request(
            SimpleNamespace(ensure_connector_context_for_product_user=ensure),
            pc_device_pairing_store=_Pairing(has_link=link))
        with patch.object(pcx, "_resolve_connector_scope_crosscheck", crosscheck), \
                patch.object(pcx, "_resolve_connector_scope_tenant_only", by_key), \
                patch.object(pcx, "pc_scope_tenant_only_enabled", lambda: tenant_only), \
                patch.object(pcx, "account_key_mode_enabled", lambda: key_mode):
            result = await pcx._resolve_connector_scope_now(
                request, owner_id=OWNER, workspace_id=TENANT, require_strict=require_strict)
        assert result.status == expected
        assert bool(ensured) is (strict_answer is missing and link)
        head = [] if not loose_first else ["tenant" if tenant_only else "key"]
        assert seen == head + ["strict"] + (["strict"] if ensured else [])


def _engine_state(links, owner_scope):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        oracle_mesh_return_source=SimpleNamespace(
            configured=True, execution_mode=engine_auth.EXECUTION_MODE_MESH,
            command_target=lambda **_kwargs: None),
        control_plane_identity_authority=SimpleNamespace(
            resolve_connector_owner_scope=owner_scope),
        pc_device_pairing_store=links)))


@pytest.mark.parametrize("directory_fails,scope_fails,outcome", [
    (False, False, "acct"),       # both answered: the authority's account
    (False, True, OWNER),         # scope refused: the owner's own active link
    (True, False, 503),           # directory unreadable: refused first
    (True, True, 503),            # both failed: the same directory refusal
])
@pytest.mark.asyncio
async def test_each_failed_leg_keeps_its_answer_and_code(directory_fails, scope_fails, outcome):
    async def owner_scope(*, session_id):
        if scope_fails:
            raise _bridge_error("canonical_scope_not_established")
        return {"account_ref": "acct", "workspace_ref": TENANT}

    links = _Links(error=RuntimeError("unreadable") if directory_fails else None)
    target, refusal = await engine_auth._engine_pc_files_target(
        _engine_state(links, owner_scope),
        session=SimpleNamespace(session_id=B54_SID, tenant_id=TENANT),
        selected_device_id=None, user_id=OWNER)
    if outcome == 503:
        assert target is None and refusal.status_code == 503
        assert json.loads(bytes(refusal.body))["error"]["code"] == (
            "oracle_mesh_device_directory_unavailable")
    else:
        assert refusal is None and target["account_ref"] == outcome


@pytest.mark.asyncio
async def test_a_cancelled_scope_read_is_not_turned_into_the_paired_fallback():
    async def owner_scope(*, session_id):
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        await engine_auth._engine_pc_files_target(
            _engine_state(_Links(), owner_scope),
            session=SimpleNamespace(session_id=B54_SID, tenant_id=TENANT),
            selected_device_id=None, user_id=OWNER)

"""#261223: identity RPCs of one request on five paths, with 0.25 s per RPC.

Each path runs its real identity steps in request order (shared login, owner
resolution, PC scope, target) over a cold identity cache; steps with no identity
call are left out. ``steps`` is how many RPCs had to wait for an earlier one.
"""
from __future__ import annotations

import asyncio
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from starlette.requests import Request

from app import chat_pc_drive, claw_device_directory_routes, claw_memory_routes
from app import oracle_mesh_engine_auth as engine_auth
from app import pc_work_context as pcx
from app import voice_stt_routes
from app.config import Settings
from app.control_plane_identity import IdentityBridgeError
from app.control_plane_identity_shadow import IdentityShadowRecord
from app.identity_call_cache import CachedIdentityAuthority
from app.local_cpython import CurrentCanonicalSubjectResolver
from app.shared_auth_adapter import SharedChatAuth
from padiem_control_plane import CanonicalSubjectRef, SubjectType
from padiem_control_plane.auth_sessions import AuthSessionSnapshot

DELAY = 0.25
OWNER = "usr_" + "f" * 32
SUBJECT = "sub_" + "a" * 32
TENANT = "tenant-fixture-261223"
NODE = "node//" + "N" * 64
B62, B54 = "b62", "b54-padiem-claw"


def _session(product):
    now = datetime.now(timezone.utc)
    return AuthSessionSnapshot(
        session_id="session-" + product, product_id=product,
        subject=CanonicalSubjectRef(subject_type=SubjectType.USER, subject_id=SUBJECT),
        issued_at=now - timedelta(minutes=1), expires_at=now + timedelta(hours=1),
        tenant_id=TENANT)


class _Authority:
    def __init__(self, *, scope_ready=True, refuse=None):
        self.scope_ready, self.refuse = scope_ready, refuse
        self.calls = []
        self.answered = 0  # the longest chain of RPCs that waited for one another

    async def _rpc(self, name, label=None):
        self.calls.append(label or name)
        step = self.answered + 1
        await asyncio.sleep(DELAY)
        self.answered = max(self.answered, step)
        if self.refuse == (label or name):
            raise IdentityBridgeError(401, "canonical_auth_session_not_found", "fixture")

    async def resolve_product_user_for_subject(self, *, product_id, canonical_subject_id):
        await self._rpc("product_user")
        return OWNER

    async def resolve_auth_session(self, *, session_id):
        await self._rpc("auth_session")
        return _session(B62)

    async def resolve_current_auth_session(self, *, product_id, product_user_id):
        await self._rpc("current_session", "current_" + ("b62" if product_id == B62 else "b54"))
        return _session(product_id)

    async def resolve_connector_owner_scope(self, *, session_id):
        await self._rpc("owner_scope")
        if not self.scope_ready:
            raise IdentityBridgeError(503, "canonical_scope_not_established", "fixture")
        return {"account_ref": "acct", "workspace_ref": TENANT, "owner_subject_id": SUBJECT}

    async def ensure_connector_context_for_product_user(self, *, product_user_id):
        await self._rpc("ensure")
        self.scope_ready = True


class _Shadow:
    async def load_projection(self, product_user_id):
        now = datetime.now(timezone.utc)
        return IdentityShadowRecord(
            product_user_id=OWNER, canonical_subject_id=SUBJECT,
            auth_session_id="session-b62", session_revision=1, session_state="active",
            session_expires_at=now + timedelta(hours=1), observed_at=now)

    async def save_projection(self, _bridged):
        return None


class _Pairing:
    def __init__(self, linked):
        self.linked = linked

    async def links_for_owner(self, *, user_id):
        return [{"link_id": "link", "user_id": OWNER, "mesh_node_id": NODE, "label": "pc",
                 "state": "active", "paused_at": None,
                 "roots": [{"root_ref": None, "label": "D", "path": "D:", "state": "active"}],
                 }] if self.linked else []

    async def list_helper_update_preferences(self, *, user_id):
        return [{"link_id": "link", "mesh_node_id": NODE}] if self.linked else []


class _Verifier:
    def verify(self, _token):
        return {"accountId": SUBJECT, "sessionId": "shared", "expiresAt": int(time.time()) + 600}


def _request(inner, *, linked):
    authority = CachedIdentityAuthority(inner)
    state = SimpleNamespace(
        control_plane_identity_authority=authority, identity_shadow_store=_Shadow(),
        auth_validation_cache=None, settings=Settings(),
        pc_device_pairing_store=_Pairing(linked),
        oracle_mesh_return_source=SimpleNamespace(
            configured=True, execution_mode=engine_auth.EXECUTION_MODE_MESH,
            command_target=lambda **_kwargs: None))
    request = Request({"type": "http", "method": "GET", "path": "/api/voice/identity",
                       "query_string": b"", "headers": [], "state": {},
                       "app": SimpleNamespace(state=state)})
    return request, authority


async def _login(request, authority):
    auth = SharedChatAuth(verifier=_Verifier(), authority=authority, legacy=lambda _r: None,
                          canonical_session_lifetime_seconds=3600)
    assert await auth.user_id(request, "signed") == OWNER
    request.state.padiem_shared_user_id = OWNER


async def _pc_turn(request):
    session, _subject, workspace = await chat_pc_drive._resolve_chat_owner(request, OWNER)
    context = await pcx.resolve_pc_work_context(
        request, owner_id=OWNER, workspace_id=workspace, session_id=session.session_id)
    return session, context


async def _chat_stream(request, authority):
    await _login(request, authority)
    await CurrentCanonicalSubjectResolver(authority).resolve_subject_id(product_user_id=OWNER)
    await _pc_turn(request)


async def _mcp(request, _authority):
    session, context = await _pc_turn(request)
    if not context.execution.ready:
        return  # no PC to run on: refused before any folder is read
    await engine_auth._engine_pc_files_target(
        request, session=session, selected_device_id=None, user_id=OWNER)


async def _engine_files(request, _authority):
    uid, session, refusal = await engine_auth._engine_pc_files_owner(
        request, product="chat", subject_id=SUBJECT)
    assert refusal is None and uid == OWNER
    await engine_auth._engine_pc_files_target(
        request, session=session, selected_device_id=None, user_id=uid)


async def _voice(request, authority):
    await _login(request, authority)
    assert (await voice_stt_routes.voice_identity(request)).status_code == 200


async def _devices(request, authority):
    await _login(request, authority)
    assert (await claw_device_directory_routes.claw_device_directory(request)).status_code == 200


PATHS = {"/api/chat/stream": _chat_stream, "/api/mcp": _mcp,
         "/internal/chat/engine-pc-files": _engine_files,
         "/api/voice/identity": _voice, "/api/claw/local-access/devices": _devices}
LOGIN = {"product_user": 1, "current_b62": 1, "current_b54": 1}
PC = {"current_b62": 1, "current_b54": 1, "auth_session": 1, "owner_scope": 1}

#: (path, PC scope state) -> RPCs, RPC-long waits
EXPECTED = {
    ("/api/chat/stream", "ready"): ({**LOGIN, **PC}, 4),
    ("/api/chat/stream", "no_pc"): ({**LOGIN, **PC}, 4),
    ("/api/chat/stream", "repair"): ({**LOGIN, **PC, "owner_scope": 2, "ensure": 1}, 6),
    ("/api/mcp", "ready"): (PC, 3),
    ("/api/mcp", "no_pc"): (PC, 3),
    ("/api/mcp", "repair"): ({**PC, "owner_scope": 2, "ensure": 1}, 5),
    ("/internal/chat/engine-pc-files", "ready"): ({**LOGIN, "owner_scope": 1}, 4),
    ("/api/voice/identity", "ready"): (LOGIN, 2),
    ("/api/claw/local-access/devices", "ready"): ({**LOGIN, "auth_session": 1, "owner_scope": 1}, 4),
    ("/api/claw/local-access/devices", "no_pc"): ({**LOGIN, "auth_session": 1, "owner_scope": 1}, 4),
    ("/api/claw/local-access/devices", "repair"): (
        {**LOGIN, "auth_session": 1, "owner_scope": 2, "ensure": 1}, 6),
}


@pytest.mark.parametrize("path,scope", list(EXPECTED))
@pytest.mark.asyncio
async def test_one_cold_request_asks_each_identity_read_once(path, scope, monkeypatch):
    for module in (claw_device_directory_routes, claw_memory_routes):
        monkeypatch.setattr(module, "auth_ready", lambda _request: True)
        monkeypatch.setattr(module, "current_user_id", lambda _request: OWNER)
    monkeypatch.setattr("app.auth_routes.auth_ready", lambda _request: True)
    monkeypatch.setattr("app.auth_routes.current_user_id", lambda _request: OWNER)
    inner = _Authority(scope_ready=scope == "ready")
    request, authority = _request(inner, linked=scope != "no_pc")
    started = time.monotonic()
    await PATHS[path](request, authority)
    elapsed = time.monotonic() - started
    calls, steps = EXPECTED[path, scope]
    print(f"IDENTITY {path} {scope} calls={len(inner.calls)} steps={inner.answered} seconds={elapsed:.2f} {inner.calls}")
    assert Counter(inner.calls) == Counter(calls)
    assert inner.answered == steps
    assert elapsed >= steps * DELAY - 0.05


@pytest.mark.parametrize("refuse", ["product_user", "current_b62", "current_b54"])
@pytest.mark.asyncio
async def test_a_refused_engine_owner_read_keeps_the_same_refusal(refuse):
    request, _authority = _request(_Authority(refuse=refuse), linked=True)
    uid, session, refusal = await engine_auth._engine_pc_files_owner(
        request, product="chat", subject_id=SUBJECT)
    assert uid is None and session is None and refusal.status_code == 401
    assert b"canonical_session_required" in refusal.body


@pytest.mark.parametrize("leg", ["b62", "b54"])
@pytest.mark.asyncio
async def test_a_cancelled_engine_owner_read_is_raised_not_refused(leg):
    class Cancelled(_Authority):
        async def resolve_current_auth_session(self, *, product_id, product_user_id):
            if product_id == (B62 if leg == "b62" else B54):
                raise asyncio.CancelledError()
            return _session(product_id)

    request, _authority = _request(Cancelled(), linked=True)
    request.app.state.control_plane_identity_authority = Cancelled()
    with pytest.raises(asyncio.CancelledError):
        await engine_auth._engine_pc_files_owner(request, product="chat", subject_id=SUBJECT)

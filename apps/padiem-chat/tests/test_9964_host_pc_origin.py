"""The host composition keeps owner and browser-origin checks on PC commands."""
from __future__ import annotations

import json
import time

import httpx
import pytest

from app import cpython_shared_login
from app.control_plane_identity import IdentityBridgeError
from app.local_cpython import build_app
from app.shared_auth_compare_flow import _b64
from app.shared_login_flow import ACCESS_COOKIE
from _support.owner_pc_command_route import OWNER_PC_COMMAND_PATH, mount_owner_pc_command

UID = "usr_" + "1" * 32
TOKEN = "synthetic-shared-access"
ORIGIN = "https://chat.example.invalid"


class Verifier:
    async def verify(self, token):
        if token != TOKEN:
            raise ValueError("invalid test token")
        return {"accountId": "sub_fixture", "expiresAt": int(time.time()) + 300}


class Authority:
    async def resolve_product_user_for_subject(self, *, product_id, canonical_subject_id):
        assert product_id == "b62" and canonical_subject_id == "sub_fixture"
        return UID

    async def resolve_current_auth_session(self, **kwargs):
        raise IdentityBridgeError(503, "canonical_auth_session_not_found", "fixture")


def make_host(tmp_path, monkeypatch):
    env = {
        "PADIEM_LOCAL_DEV": "1",
        "PADIEM_CHAT_RUNTIME_MODE": "mock",
        "PADIEM_CHAT_AUTH_MODE": "password",
        "PADIEM_CHAT_WEB_PROVIDER": "off",
        "PADIEM_CHAT_PUBLIC_BASE_URL": ORIGIN,
        "PADIEM_CHAT_LOCAL_DATA_DIR": str(tmp_path),
        "PADIEM_CHAT_SESSION_SECRET": "test-local-secret-0123456789abcdef",
        "PADIEM_CHAT_LOCAL_IDENTITY_RPC_ORIGIN": "https://identity.example.invalid",
        "PADIEM_CHAT_LOCAL_IDENTITY_RPC_SECRET": "fixture-identity-secret-0123456789abcdef",
        "PADIEM_CHAT_SHARED_LOGIN_ENABLED": "true",
        "PADIEM_CHAT_SHARED_AUTH_CLIENT_PRIVATE_JWK": json.dumps({"kty": "EC", "crv": "P-256", "x": "x", "y": "y", "d": "d"}),
        "PADIEM_CHAT_SHARED_AUTH_COMPARE_STATE_KEY": _b64(b"x" * 32),
        "PADIEM_CHAT_SHARED_AUTH_CLIENT_KID": "synthetic",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(cpython_shared_login, "NativeES256Signer", lambda: object())
    monkeypatch.setattr(cpython_shared_login, "NativeTokenVerifier", lambda audience: Verifier())
    app = build_app()
    mount_owner_pc_command(app)
    flow = app.state.shared_login_flow
    assert flow is not None
    flow.auth._authority = Authority()
    return app


@pytest.mark.asyncio
async def test_synthetic_bridge_error_mapping_and_origin_denials(tmp_path, monkeypatch):
    """Exercise the mapping when the bridge raises; this is not a real bridge."""
    app = make_host(tmp_path, monkeypatch)
    seen = []
    bridge_user: list[str | None] = [None]

    async def resolve_scope(request):
        seen.append(True)
        if bridge_user[0] is None:
            raise IdentityBridgeError(503, "canonical_scope_not_established", "fixture")
        from types import SimpleNamespace
        from _support.connector_one_click import session
        return SimpleNamespace(product_user_id=bridge_user[0], auth_session=session())

    from app import claw_connector_enrollment_routes as owner
    from app import claw_memory_routes

    async def workspace(request, user_id):
        assert user_id == UID
        return "workspace-fixture"

    monkeypatch.setattr(owner, "resolve_current_b54_canonical_session", resolve_scope)
    monkeypatch.setattr(claw_memory_routes, "_resolve_memory_workspace", workspace)
    await app.state.history_store.upsert_shared_user(UID, "sub_fixture", "fixture@example.invalid", "Fixture", "")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN,
                                 cookies={ACCESS_COOKIE: TOKEN}, timeout=20) as client:
        response = await client.post(OWNER_PC_COMMAND_PATH, headers={"Origin": ORIGIN},
                                     json={"messages": [{"role": "user", "content": "내 PC에서 `whoami` 실행해"}]})
        assert response.status_code == 409, response.text
        assert response.json()["error"]["code"] == "pc_connection_required"
        assert len(seen) == 1
        denied = await client.post(OWNER_PC_COMMAND_PATH, headers={"x-test-no-origin": "1"},
                                   json={"messages": [{"role": "user", "content": "내 PC에서 `whoami` 실행해"}]})
        assert denied.status_code == 403
        hostile = await client.post(OWNER_PC_COMMAND_PATH, headers={"Origin": "https://other.example.invalid"},
                                    json={"messages": [{"role": "user", "content": "내 PC에서 `whoami` 실행해"}]})
        assert hostile.status_code == 403
        assert len(seen) == 1
        bridge_user[0] = "usr_" + "2" * 32
        foreign = await client.post(OWNER_PC_COMMAND_PATH, headers={"Origin": ORIGIN},
                                    json={"messages": [{"role": "user", "content": "내 PC에서 `whoami` 실행해"}]})
        assert foreign.status_code == 401
        assert foreign.json()["error"]["code"] == "canonical_session_required"
        assert len(seen) == 2


@pytest.mark.asyncio
async def test_host_real_b54_session_resolver_reaches_device_check(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from _support.connector_one_click import session
    from _support.pc_recovery_pairing import active_owner_pairing
    from app import claw_memory_routes, oracle_mesh_dispatch as dispatch

    class Identity(Authority):
        def __init__(self):
            self.active = True
            self.failure_code = "canonical_auth_session_not_found"
            self.lookups = []

        async def resolve_current_auth_session(self, *, product_id, product_user_id=None, **kwargs):
            self.lookups.append((product_id, product_user_id))
            if product_id != "b54-padiem-claw" or not self.active:
                raise IdentityBridgeError(503, self.failure_code, "fixture")
            assert product_user_id == UID
            return session()

        async def resolve_connector_owner_scope(self, **kwargs):
            return {"account_ref": "account-fixture", "workspace_ref": "workspace-fixture"}

    app = make_host(tmp_path, monkeypatch)
    app.state.pc_device_pairing_store = active_owner_pairing(UID, "node.fixture")
    identity = Identity()
    app.state.shared_login_flow.auth._authority = identity
    app.state.control_plane_identity_authority = identity
    await app.state.history_store.upsert_shared_user(UID, "sub_fixture", "fixture@example.invalid", "Fixture", "")

    async def workspace(request, user_id, *args):
        assert user_id == UID
        return "workspace-fixture"

    async def owner_scope(*args, **kwargs):
        return "account-fixture", "workspace-fixture", False

    async def no_device(*args, **kwargs):
        return None

    monkeypatch.setattr(claw_memory_routes, "_resolve_memory_workspace", workspace)
    monkeypatch.setattr(dispatch, "_dispatch_workspace_id", workspace)
    monkeypatch.setattr(dispatch, "_channel_source", lambda request: SimpleNamespace(execution_mode=dispatch.EXECUTION_MODE_MESH))
    monkeypatch.setattr(dispatch, "_command_owner_scope", owner_scope)
    monkeypatch.setattr(dispatch, "_command_intent_target", no_device)
    payload = {"messages": [{"role": "user", "content": "내 PC에서 `whoami` 실행해"}]}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN,
                                 cookies={ACCESS_COOKIE: TOKEN}, timeout=20) as client:
        response = await client.post(OWNER_PC_COMMAND_PATH, headers={"Origin": ORIGIN}, json=payload)
        assert response.status_code == 403, response.text
        assert response.json()["error"]["code"] == "oracle_mesh_command_unverified"
        assert ("b54-padiem-claw", UID) in identity.lookups
        identity.active = False
        denied = await client.post(OWNER_PC_COMMAND_PATH, headers={"Origin": ORIGIN}, json=payload)
        assert denied.status_code == 401, denied.text
        assert denied.json()["error"]["code"] == "canonical_session_required"
        # The real B54 resolver contains authority exceptions and returns no
        # session. A missing scope therefore fails closed as 401, not the 409
        # that a directly mocked resolver can produce.
        identity.failure_code = "canonical_scope_not_established"
        missing_scope = await client.post(OWNER_PC_COMMAND_PATH, headers={"Origin": ORIGIN}, json=payload)
        assert missing_scope.status_code == 401, missing_scope.text
        assert missing_scope.json()["error"]["code"] == "canonical_session_required"

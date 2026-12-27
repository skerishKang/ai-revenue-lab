"""Real local host regression for owner-scope recovery; external identity is synthetic."""
from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from padiem_control_plane.contracts import CanonicalSubjectRef, SubjectType

from _support import pc_device_pairing as pairing
from _support.connector_one_click import session
from _support.migrated_db_template import copy_migrated_database
from _support.owner_pc_command_route import OWNER_PC_COMMAND_PATH, mount_owner_pc_command
from app import cpython_shared_login
from app.control_plane_identity import IdentityBridgeError
from app.connector_account_shadow import AccountConnectorReadClient
from app import pc_command_scope_recovery
from app.control_plane_identity_shadow import D1IdentityShadowStore
from app.identity_call_cache import CachedIdentityAuthority
from app.local_cpython import build_app
from app.oracle_mesh_source import OracleMeshReturnSource
from app.pc_device_pairing_store import D1PcPairingStore
from app.shared_auth_compare_flow import _b64
from app.shared_login_flow import ACCESS_COOKIE

UID = "usr_" + "1" * 32
OTHER = "usr_" + "2" * 32
SUBJECT = "sub_fixture"
TOKEN = "synthetic-shared-access"
ORIGIN = "https://chat.example.invalid"
NODE = "node/meshdomain/fixture-pc"
FOREIGN_NODE = "node/meshdomain/foreign-pc"
B62_SESSION = "canonical.session.b62"
B54_SESSION = "canonical.session.b54"


class Verifier:
    async def verify(self, token):
        assert token == TOKEN
        return {"accountId": SUBJECT, "sessionId": "shared.session.fixture", "expiresAt": int(time.time()) + 300}


class AccountTransport:
    """Only the external account RPC is synthetic; the adapter is production code."""
    def __init__(self, identity):
        self.identity = identity
        self.override = None

    async def resolve_connector_owner_scope_for_subject(self, payload):
        assert set(payload) == {"product_id", "canonical_subject_id"}
        assert isinstance(payload["canonical_subject_id"], str) and payload["canonical_subject_id"]
        self.identity.scope_reads.append("account:" + payload["product_id"])
        if self.override is not None:
            return self.override
        if not self.identity.ready:
            return {"ok": False, "error": {"code": "canonical_scope_not_established", "message": "fixture"}}
        return {"ok": True, "scope": {"account_ref": "account.1", "workspace_ref": "tenant.1", "owner_subject_id": SUBJECT}}


class Identity(AccountConnectorReadClient):
    def __init__(self):
        self._binding = AccountTransport(self)
        self.lookups = []
        self.scope_reads = []
        self.ensure_calls = []
        self.ready = False
        self.after_ensure = None
        self.b54_subject = SUBJECT

    async def resolve_product_user_for_subject(self, *, product_id, canonical_subject_id):
        assert (product_id, canonical_subject_id) == ("b62", SUBJECT)
        return UID

    async def resolve_current_auth_session(self, *, product_id, product_user_id):
        assert product_user_id == UID
        self.lookups.append(product_id)
        subject = self.b54_subject if product_id == "b54-padiem-claw" else SUBJECT
        sid = B54_SESSION if product_id == "b54-padiem-claw" else B62_SESSION
        return replace(session(product=product_id), session_id=sid,
                       subject=CanonicalSubjectRef(SubjectType.USER, subject))

    async def resolve_auth_session(self, *, session_id):
        assert session_id == B62_SESSION
        self.lookups.append("b62-shadow")
        return replace(session(product="b62"), session_id=B62_SESSION,
                       subject=CanonicalSubjectRef(SubjectType.USER, SUBJECT))

    async def resolve_connector_owner_scope(self, *, session_id):
        self.scope_reads.append(session_id)
        if not self.ready:
            raise IdentityBridgeError(503, "canonical_scope_not_established", "fixture")
        return {"account_ref": "account.1", "workspace_ref": "tenant.1"}

    async def ensure_connector_context_for_product_user(self, *, product_user_id):
        self.ensure_calls.append(product_user_id)
        self.ready = True
        if self.after_ensure is not None:
            await self.after_ensure()


def host(tmp_path, monkeypatch, mode):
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
    env["PADIEM_CHAT_CONNECTOR_ACCOUNT_KEY_ENABLED"] = "true" if mode == "account-key" else "false"
    env["PADIEM_CHAT_PC_SCOPE_TENANT_ONLY_ENABLED"] = "true" if mode == "tenant-only" else "false"
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(cpython_shared_login, "NativeES256Signer", lambda: object())
    monkeypatch.setattr(cpython_shared_login, "NativeTokenVerifier", lambda audience: Verifier())
    copy_migrated_database(tmp_path / "chat.sqlite3", loader="local_cpython")
    helper_ready = {"task_present": True, "install_dir_present": True, "pipe_open": True,
                    "interactive_session": True, "helper_build": "a" * 12}
    with sqlite3.connect(tmp_path / "chat.sqlite3") as conn:
        conn.execute(
            "INSERT INTO mesh_device_helper_ready (device_id, state_json, received_at) VALUES (?, ?, ?)",
            (NODE, json.dumps(helper_ready),
             datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")),
        )
    app = build_app()
    mount_owner_pc_command(app)
    assert app.state.settings.connector_account_key_enabled is (mode == "account-key")
    assert app.state.settings.pc_scope_tenant_only_enabled is (mode == "tenant-only")
    identity = Identity()
    authority = app.state.control_plane_identity_authority
    assert isinstance(authority, CachedIdentityAuthority)
    authority._inner = identity
    app.state.shared_login_flow.auth._authority = authority
    mapping = [{"account_ref": "account.1", "device_id": NODE, "node_ref": NODE,
                "root_ref": "root", "path_relative": "fixture.txt", "file_path": "C:/fixture.txt",
                "command_exec": True}]
    app.state.oracle_mesh_return_source = OracleMeshReturnSource(mapping, "synthetic-mesh-secret-0123456789", "mesh")
    db = pairing.database()
    app.state.pc_device_pairing_store = D1PcPairingStore(pairing.RealSQLiteD1(db))
    app.state.identity_shadow_store = D1IdentityShadowStore(pairing.RealSQLiteD1(db))
    now = datetime.now(timezone.utc)
    db.execute("INSERT INTO control_plane_identity_shadow (product_user_id, canonical_subject_id, auth_session_id, session_revision, session_state, session_expires_at, observed_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
               (UID, SUBJECT, B62_SESSION, 1, "active", (now + timedelta(hours=1)).isoformat(), now.isoformat()))
    return app, identity, db


async def create_link(store, user_id=UID, node=NODE):
    issued = await store.issue_code(user_id=user_id, issued_at=pairing._now())
    return await store.redeem_code(code=issued["code"], mesh_node_id=node,
                                   label=None, now=pairing._now(), verified=True)


async def send(app, *, origin=True, device=None):
    payload = {"messages": [{"role": "user", "content": "내 PC에서 `whoami` 실행해"}]}
    if device:
        payload["device_id"] = device
    headers = {"Origin": ORIGIN} if origin is True else ({"Origin": ""} if origin == "empty" else {"x-test-no-origin": "1"})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN,
                                 cookies={ACCESS_COOKIE: TOKEN}, timeout=20) as client:
        return await client.post(OWNER_PC_COMMAND_PATH, headers=headers, json=payload)


def dispatch_count(tmp_path):
    with sqlite3.connect(tmp_path / "chat.sqlite3") as conn:
        return conn.execute("SELECT count(*) FROM oracle_mesh_dispatch").fetchone()[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["normal", "account-key", "tenant-only"])
@pytest.mark.parametrize("linked", [True, False], ids=["owned-active", "no-link"])
async def test_owner_recovery_host(tmp_path, monkeypatch, mode, linked):
    app, identity, db = host(tmp_path, monkeypatch, mode)
    try:
        await app.state.history_store.upsert_shared_user(UID, SUBJECT, "fixture@example.invalid", "Fixture", "")
        if linked:
            link = await create_link(app.state.pc_device_pairing_store)
            assert link["state"] == "active"
        response = await send(app)
        if linked:
            assert identity.ensure_calls == [UID], (identity.scope_reads, response.text)
            assert response.status_code == 200, response.text
            assert dispatch_count(tmp_path) == 1
        else:
            assert identity.ensure_calls == []
            assert response.status_code == 409, response.text
            assert response.json()["error"]["code"] == "pc_connection_required"
            assert dispatch_count(tmp_path) == 0
    finally:
        db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["normal", "account-key", "tenant-only"])
async def test_pause_after_ensure_prevents_dispatch(tmp_path, monkeypatch, mode):
    app, identity, db = host(tmp_path, monkeypatch, mode)
    try:
        await app.state.history_store.upsert_shared_user(UID, SUBJECT, "fixture@example.invalid", "Fixture", "")
        store = app.state.pc_device_pairing_store
        link = await create_link(store)

        async def pause():
            await store.pause_link(user_id=UID, link_id=link["link_id"], now=pairing._now())

        identity.after_ensure = pause
        response = await send(app)
        assert identity.ensure_calls == [UID], response.text
        assert dispatch_count(tmp_path) == 0, response.text
        assert response.status_code == 409, response.text
        assert response.json()["error"]["code"] == "pc_connection_required"
    finally:
        db.close()


@pytest.mark.asyncio
async def test_paused_after_first_recovery_is_not_queued_on_next_request(tmp_path, monkeypatch):
    app, identity, db = host(tmp_path, monkeypatch, "normal")
    try:
        await app.state.history_store.upsert_shared_user(UID, SUBJECT, "fixture@example.invalid", "Fixture", "")
        store = app.state.pc_device_pairing_store
        link = await create_link(store)
        first = await send(app)
        assert first.status_code == 200, first.text
        assert identity.ensure_calls == [UID]
        assert dispatch_count(tmp_path) == 1
        await store.pause_link(user_id=UID, link_id=link["link_id"], now=pairing._now())
        second = await send(app)
        assert second.status_code == 409, second.text
        assert second.json()["error"]["code"] == "pc_connection_required"
        assert dispatch_count(tmp_path) == 1
        assert identity.ensure_calls == [UID]
    finally:
        db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["normal", "account-key", "tenant-only"])
async def test_final_link_read_failure_is_503_not_no_link(tmp_path, monkeypatch, mode):
    app, identity, db = host(tmp_path, monkeypatch, mode)
    try:
        await app.state.history_store.upsert_shared_user(UID, SUBJECT, "fixture@example.invalid", "Fixture", "")
        store = app.state.pc_device_pairing_store
        await create_link(store)
        original = store.list_helper_update_preferences
        calls = 0

        async def broken_after_ensure(*, user_id):
            nonlocal calls
            calls += 1
            if identity.ready:
                raise OSError("synthetic final link read failure")
            return await original(user_id=user_id)

        monkeypatch.setattr(store, "list_helper_update_preferences", broken_after_ensure)
        response = await send(app)
        assert identity.ensure_calls == [UID], response.text
        assert calls >= 2
        assert response.status_code == 503, response.text
        assert response.json()["error"]["code"] == "oracle_mesh_device_directory_unavailable"
        assert dispatch_count(tmp_path) == 0
    finally:
        db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("origin", [False, "empty"], ids=["missing", "empty"])
async def test_missing_origin_cannot_recover(tmp_path, monkeypatch, origin):
    app, identity, db = host(tmp_path, monkeypatch, "normal")
    try:
        await app.state.history_store.upsert_shared_user(UID, SUBJECT, "fixture@example.invalid", "Fixture", "")
        await create_link(app.state.pc_device_pairing_store)
        response = await send(app, origin=origin)
        assert response.status_code == 403, response.text
        assert response.json()["error"]["code"] == "origin_rejected"
        assert identity.lookups == []
        assert identity.ensure_calls == []
        assert dispatch_count(tmp_path) == 0
    finally:
        db.close()


@pytest.mark.asyncio
async def test_foreign_target_cannot_recover(tmp_path, monkeypatch):
    app, identity, db = host(tmp_path, monkeypatch, "normal")
    try:
        await app.state.history_store.upsert_shared_user(UID, SUBJECT, "fixture@example.invalid", "Fixture", "")
        store = app.state.pc_device_pairing_store
        await create_link(store)
        await create_link(store, user_id=OTHER, node=FOREIGN_NODE)
        seen = []
        original = pc_command_scope_recovery.recover_command_scope

        async def observe(request, **kwargs):
            seen.append(kwargs.get("device_id"))
            return await original(request, **kwargs)

        monkeypatch.setattr(pc_command_scope_recovery, "recover_command_scope", observe)
        response = await send(app, device=FOREIGN_NODE)
        assert seen == [FOREIGN_NODE], (seen, response.text)
        assert identity.ensure_calls == [], response.text
        assert dispatch_count(tmp_path) == 0, response.text
        assert response.status_code == 403, response.text
        assert response.json()["error"]["code"] == "oracle_mesh_command_unverified"
    finally:
        db.close()


@pytest.mark.asyncio
async def test_pairing_store_failure_is_unavailable(tmp_path, monkeypatch):
    app, identity, db = host(tmp_path, monkeypatch, "normal")
    try:
        await app.state.history_store.upsert_shared_user(UID, SUBJECT, "fixture@example.invalid", "Fixture", "")
        store = app.state.pc_device_pairing_store
        await create_link(store)

        async def unavailable(*, user_id):
            assert user_id == UID
            raise OSError("synthetic pairing store failure")

        monkeypatch.setattr(store, "list_helper_update_preferences", unavailable)
        response = await send(app)
        assert identity.ensure_calls == [], response.text
        assert dispatch_count(tmp_path) == 0, response.text
        assert response.status_code == 503, response.text
        assert response.json()["error"]["code"] == "oracle_mesh_device_directory_unavailable"
    finally:
        db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["normal", "account-key", "tenant-only"])
async def test_mismatched_b54_subject_cannot_recover(tmp_path, monkeypatch, mode):
    app, identity, db = host(tmp_path, monkeypatch, mode)
    try:
        await app.state.history_store.upsert_shared_user(UID, SUBJECT, "fixture@example.invalid", "Fixture", "")
        await create_link(app.state.pc_device_pairing_store)
        identity.b54_subject = "foreign.subject"
        response = await send(app)
        assert response.status_code == 403, response.text
        assert response.json()["error"]["code"] == "connector_owner_forbidden"
        assert identity.ensure_calls == []
        assert dispatch_count(tmp_path) == 0
    finally:
        db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["normal", "account-key", "tenant-only"])
async def test_established_scope_with_mismatched_subjects_never_queues(tmp_path, monkeypatch, mode):
    app, identity, db = host(tmp_path, monkeypatch, mode)
    try:
        await app.state.history_store.upsert_shared_user(UID, SUBJECT, "fixture@example.invalid", "Fixture", "")
        await create_link(app.state.pc_device_pairing_store)
        identity.ready = True
        identity.b54_subject = "foreign.subject"
        response = await send(app)
        assert response.status_code == 403, response.text
        assert response.json()["error"]["code"] == "connector_owner_forbidden"
        assert identity.ensure_calls == []
        assert dispatch_count(tmp_path) == 0
    finally:
        db.close()


@pytest.mark.asyncio
async def test_adopted_device_alias_uses_owner_scoped_map_before_queue(tmp_path, monkeypatch):
    app, identity, db = host(tmp_path, monkeypatch, "normal")
    node = "node/meshdomain/adopted-execution-node"
    try:
        await app.state.history_store.upsert_shared_user(UID, SUBJECT, "fixture@example.invalid", "Fixture", "")
        await create_link(app.state.pc_device_pairing_store)
        mapping = [{"account_ref": "account.1", "device_id": NODE, "node_ref": node,
                    "root_ref": "root", "path_relative": "fixture.txt", "file_path": "C:/fixture.txt",
                    "command_exec": True}]
        app.state.oracle_mesh_return_source = OracleMeshReturnSource(
            mapping, "synthetic-mesh-secret-0123456789", "mesh",
        )
        response = await send(app)
        assert response.status_code == 200, response.text
        assert identity.ensure_calls == [UID]
        with sqlite3.connect(tmp_path / "chat.sqlite3") as conn:
            rows = conn.execute("SELECT device_id, node_ref FROM oracle_mesh_dispatch").fetchall()
        assert rows == [(NODE, node)]
    finally:
        db.close()


@pytest.mark.asyncio
async def test_selected_device_without_any_links_requires_connection(tmp_path, monkeypatch):
    app, identity, db = host(tmp_path, monkeypatch, "normal")
    try:
        await app.state.history_store.upsert_shared_user(UID, SUBJECT, "fixture@example.invalid", "Fixture", "")
        response = await send(app, device=NODE)
        assert response.status_code == 409, response.text
        assert response.json()["error"]["code"] == "pc_connection_required"
        assert identity.ensure_calls == []
        assert dispatch_count(tmp_path) == 0
    finally:
        db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("wire", [
    {"ok": False, "error": {"code": "unknown_private_error", "message": "secret"}},
    {"ok": True, "scope": {"account_ref": "account.1"}},
], ids=["closed-error", "invalid-schema"])
async def test_account_adapter_rejects_bad_wire(tmp_path, monkeypatch, wire):
    app, identity, db = host(tmp_path, monkeypatch, "account-key")
    try:
        await app.state.history_store.upsert_shared_user(UID, SUBJECT, "fixture@example.invalid", "Fixture", "")
        await create_link(app.state.pc_device_pairing_store)
        identity._binding.override = wire
        response = await send(app)
        assert any(x.startswith("account:") for x in identity.scope_reads), response.text
        assert response.status_code == 503, response.text
        assert response.json()["error"]["code"] == "oracle_mesh_device_directory_unavailable"
        assert identity.ensure_calls == []
        assert dispatch_count(tmp_path) == 0
    finally:
        db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["pause", "revoke", "store-error"])
async def test_scope_ready_link_changes_before_queue(tmp_path, monkeypatch, action):
    from app import pc_helper_update_routes
    app, identity, db = host(tmp_path, monkeypatch, "normal")
    try:
        await app.state.history_store.upsert_shared_user(UID, SUBJECT, "fixture@example.invalid", "Fixture", "")
        store = app.state.pc_device_pairing_store
        link = await create_link(store)
        identity.ready = True
        original = pc_helper_update_routes.command_update_denial
        reached = []

        async def mutate(*args, **kwargs):
            result = await original(*args, **kwargs)
            reached.append(True)
            if action == "pause":
                await store.pause_link(user_id=UID, link_id=link["link_id"], now=pairing._now())
            elif action == "revoke":
                await store.revoke_link(user_id=UID, link_id=link["link_id"], now=pairing._now())
            else:
                async def unavailable(*, user_id):
                    raise OSError("synthetic prequeue store failure")
                monkeypatch.setattr(store, "list_helper_update_preferences", unavailable)
            return result

        monkeypatch.setattr(pc_helper_update_routes, "command_update_denial", mutate)
        response = await send(app)
        assert reached == [True], response.text
        expected = (503, "oracle_mesh_device_directory_unavailable") if action == "store-error" else (409, "pc_connection_required")
        assert response.status_code == expected[0], response.text
        assert response.json()["error"]["code"] == expected[1]
        assert identity.ensure_calls == []
        assert dispatch_count(tmp_path) == 0
    finally:
        db.close()
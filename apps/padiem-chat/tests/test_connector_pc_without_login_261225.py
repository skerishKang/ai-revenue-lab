"""A connector keeps the PC tools after the web login ends, and only those.

The MCP entry, the bearer check, the token and history stores (every committed
migration), owner resolution, dispatch and the signed Engine callbacks are the
real ones. The identity authority and the PC's presence are the only fakes.
"""
from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import hmac
import json
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from app import chat_pc_drive, claw_pc_browser_routes, mesh_presence_rule, pc_presence_instant
from app import oracle_mesh_read_return_routes as mesh
from app.claw_memory_routes import _resolve_memory_workspace
from app.claw_pc_browser_command import PC_BROWSER_OPS
from app.config import Settings
from app.control_plane_identity import IdentityBridgeError
from app.d1_sqlite import SqliteD1
from app.history import D1HistoryStore
from app.mcp_gateway_execution import _connector_scope, execute_mcp_pc_tool
from app.mcp_gateway_store import D1McpGatewayStore
from app.mcp_gateway_transport import MCP_GATEWAY_PATH, mcp_gateway_endpoint
from _support.migrated_db_template import apply_copied_migrations
from _support.pc_owner_crosscheck import owner_shadow_store
from padiem_control_plane.auth_sessions import AuthSessionSnapshot
from padiem_control_plane.contracts import CanonicalSubjectRef, SubjectType

OWNER, OTHER = "usr_" + "a" * 32, "usr_" + "b" * 32
SUBJECT, OTHER_SUBJECT = "sub_" + "a" * 32, "sub_" + "b" * 32
TENANT = "tenant.fixture"
DEVICE, OTHER_DEVICE = "node//" + "N" * 64, "node//" + "M" * 64
SECRET, CHANNEL_SECRET = "s" * 32, "u" * 32
RUN, WEB_RUN = "chat_pcq_" + "1" * 32, "chat_pcq_" + "2" * 32
MODERN, PREFIX = "2026-07-28", "io.modelcontextprotocol/"


class _Authority:
    """Two members. ``login`` is the web login; an account outlives it."""

    def __init__(self):
        self.login, self.accounts, self.down, self.lookups = False, {OWNER, OTHER}, False, []

    def _session(self, product_id):
        now = datetime.now(timezone.utc)
        return AuthSessionSnapshot(
            session_id="session." + product_id, product_id=product_id,
            subject=CanonicalSubjectRef(subject_type=SubjectType.USER, subject_id=SUBJECT),
            issued_at=now - timedelta(minutes=1), expires_at=now + timedelta(hours=1), tenant_id=TENANT)

    async def resolve_current_auth_session(self, *, product_id, product_user_id):
        if not self.login:
            raise IdentityBridgeError(401, "canonical_auth_session_not_found", "fixture")
        return self._session(product_id)

    async def resolve_auth_session(self, *, session_id):
        if not self.login or not session_id.startswith("session."):
            raise IdentityBridgeError(401, "canonical_auth_session_not_found", "fixture")
        return self._session(session_id.removeprefix("session."))

    async def resolve_connector_owner_scope(self, *, session_id):
        await self.resolve_auth_session(session_id=session_id)
        return {"account_ref": "account.a", "workspace_ref": "workspace.a", "owner_subject_id": SUBJECT}

    async def resolve_product_user_for_subject(self, *, product_id, canonical_subject_id):
        user = {SUBJECT: OWNER, OTHER_SUBJECT: OTHER}.get(canonical_subject_id)
        if user not in self.accounts:
            raise IdentityBridgeError(401, "canonical_product_identity_link_not_found", "fixture")
        return user

    async def resolve_connector_account_for_product_user(self, *, product_user_id):
        self.lookups.append(product_user_id)
        if self.down or product_user_id not in self.accounts:
            raise IdentityBridgeError(503, "control_plane_identity_unavailable", "fixture")
        mine = product_user_id == OWNER
        return {"canonical_subject_id": SUBJECT if mine else OTHER_SUBJECT,
                "tenant_id": TENANT if mine else "tenant.other",
                "account_ref": "account.a" if mine else "account.b",
                "workspace_ref": "workspace.a" if mine else "workspace.b"}


class _Pairing:
    def __init__(self):
        self.linked = {OWNER: DEVICE, OTHER: OTHER_DEVICE}

    def _links(self, user_id):
        device = self.linked.get(user_id)
        return [] if device is None else [{
            "link_id": "link." + user_id[-4:], "user_id": user_id, "mesh_node_id": device,
            "label": "PC-" + user_id[-1], "state": "active", "paused_at": None,
            "roots": [{"root_ref": "pcroot_a", "label": "D", "path": "D:/work", "state": "active"}]}]

    async def links_for_owner(self, *, user_id):
        return self._links(user_id)

    async def link_for(self, *, user_id, mesh_node_id):
        return next((row for row in self._links(user_id) if row["mesh_node_id"] == mesh_node_id), None)

    async def list_helper_update_preferences(self, *, user_id):
        return self._links(user_id)

    async def is_managed_link(self, **_kwargs):
        return False


class _Presence:
    async def load(self, *, device_id):
        return {"device_id": device_id}


def _mapping(account, device):
    return {"account_ref": account, "device_id": device, "node_ref": device, "root_ref": "root_a",
            "path_relative": "a.txt", "file_path": "D:/work/a.txt", "command_exec": True}


class Rig:
    def __init__(self, tmp_path):
        connection = sqlite3.connect(str(tmp_path / "chat.sqlite3"), isolation_level=None, check_same_thread=False)
        connection.row_factory = sqlite3.Row
        apply_copied_migrations(connection)
        for user, subject in ((OWNER, SUBJECT), (OTHER, OTHER_SUBJECT)):
            connection.execute(
                "INSERT INTO users (id, auth_provider, provider_subject, email, display_name, picture_url, "
                "created_at, updated_at) VALUES (?, 'google', ?, ?, '', '', '2026-12-01', '2026-12-01')",
                (user, "shared:" + subject, user[-4:] + "@example.test"))
        self.db, self.authority, self.pairing = connection, _Authority(), _Pairing()
        d1 = SqliteD1(connection)
        self.tokens, self.history = D1McpGatewayStore(d1), D1HistoryStore(d1)
        app = Starlette(routes=[
            Route(MCP_GATEWAY_PATH, mcp_gateway_endpoint, methods=["POST"]),
            Route("/internal/chat/engine-pc-files", mesh.oracle_mesh_engine_chat_files_call, methods=["POST"]),
            Route("/internal/chat/engine-pc-browser",
                  claw_pc_browser_routes.oracle_mesh_engine_chat_browser_call, methods=["POST"]),
            Route("/internal/claw/engine-desktop", mesh.oracle_mesh_engine_desktop_call, methods=["POST"]),
        ])
        for name, value in dict(
            settings=Settings.from_values(
                auth_mode="password", session_secret="s" * 48,
                public_base_url="https://chat.example.test", connector_token_account_enabled="true",
                mcp_pc_shell_enabled="true", mcp_pc_shell_user_mode_enabled="true"),
            account_data_db=d1, mcp_gateway_store=self.tokens, history_store=self.history,
            pc_device_pairing_store=self.pairing, mesh_device_presence_store=_Presence(),
            control_plane_identity_authority=self.authority,
            identity_shadow_store=owner_shadow_store(owner=OWNER, subject=SUBJECT, session_id="session.b62"),
            mcp_gateway_executor=execute_mcp_pc_tool, claw_engine_desktop_secret=SECRET,
            oracle_mesh_return_source=mesh.build_oracle_mesh_return_source(
                [_mapping("account.a", DEVICE), _mapping("account.b", OTHER_DEVICE)],
                CHANNEL_SECRET, mesh.EXECUTION_MODE_MESH),
        ).items():
            setattr(app.state, name, value)
        self.app, self.client = app, TestClient(app)
        self.token = self.connect(OWNER, DEVICE)

    def switch(self, enabled):
        self.app.state.settings = dataclasses.replace(
            self.app.state.settings, connector_token_account_enabled=enabled)

    def connect(self, user, device):
        issued = asyncio.run(self.tokens.issue_token(user_id=user, device_id=device, name="AI"))
        return SimpleNamespace(id=issued["id"], secret=issued["token"])

    def tool(self, name, arguments=None, *, token=None):
        response = self.client.post(MCP_GATEWAY_PATH, headers={
            "Authorization": "Bearer " + (token or self.token).secret,
            "Accept": "application/json, text/event-stream", "MCP-Protocol-Version": MODERN,
            "Mcp-Method": "tools/call", "Mcp-Name": name,
        }, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "_meta": {PREFIX + "protocolVersion": MODERN, PREFIX + "clientCapabilities": {}},
            "name": name, "arguments": arguments or {}}})
        if response.status_code != 200:
            return response.status_code, response.text
        return 200, response.json()["result"]["structuredContent"]

    def stage(self, *, run_id=RUN, user=OWNER, token=None, web=False):
        """The run row exactly as the connector lane (or a web PC turn) writes it."""
        scope = {} if web else {
            "title_prefix": "외부 AI PC 작업: ", **_connector_scope(token_id=(token or self.token).id)}
        asyncio.run(self.history.record_chat_pc_drive_run(
            user_id=user, run_id=run_id, workspace_id=TENANT, user_text="외부 AI 도구 요청: pc_list",
            conversation_id=None, action="pc_files_query", **scope))

    def callback(self, lane, payload, *, scope):
        raw = json.dumps(payload, sort_keys=True).encode()
        stamp = str(int(time.time()))
        sign = lambda *parts: hmac.new(  # noqa: E731
            SECRET.encode(), b".".join((stamp.encode(), raw, *parts)), hashlib.sha256).hexdigest()
        encoded = json.dumps(scope, sort_keys=True, separators=(",", ":"))
        return self.client.post(lane, content=raw, headers={
            "X-Claw-Engine-Time": stamp, "X-Claw-Engine-Proof": sign(),
            "X-Claw-PC-Scope": encoded, "X-Claw-PC-Scope-Proof": sign(encoded.encode())})

    def files(self, *, run_id=RUN, subject=SUBJECT, device=DEVICE, mode="dispatch"):
        payload = {"subject_id": subject, "run_id": run_id, "device_id": device, "mode": mode}
        if mode == "dispatch":
            payload.update(op="list", path=".", tool_call_ref=run_id + ":list_files:" + "b" * 24)
        return self.callback("/internal/chat/engine-pc-files", payload, scope={
            "version": 1, "requested": "files", "admitted": "files", "source": "declared",
            "ops": ["list", "read"], "app_id": "padiem-chat"})

    def browser(self, *, run_id=RUN, subject=SUBJECT, device=DEVICE):
        return self.callback("/internal/chat/engine-pc-browser", {
            "subject_id": subject, "run_id": run_id, "device_id": device, "mode": "dispatch",
            "op": "browser_open", "arguments": {"url": "https://example.com"}, "page_url": None,
            "tool_call_ref": "pc_browser_" + "a" * 64,
        }, scope={"version": 1, "requested": "browser", "admitted": "browser", "source": "declared",
                  "ops": list(PC_BROWSER_OPS), "app_id": "padiem-chat"})

    def dispatched(self):
        return [dict(row) for row in self.db.execute(
            "SELECT user_id, device_id, run_id FROM oracle_mesh_dispatch")]


@pytest.fixture
def rig(tmp_path, monkeypatch):
    async def online(_state, _device_id, **_kwargs):
        return True

    monkeypatch.setattr(pc_presence_instant, "pc_online_now", online)
    monkeypatch.setattr(mesh_presence_rule, "mesh_presence_connected", lambda _row, **_kwargs: True)
    return Rig(tmp_path)


def _end(rig, how):
    if how == "connector_disconnected":
        asyncio.run(rig.tokens.revoke_token(user_id=OWNER, token_id=rig.token.id))
    elif how == "password_changed":  # the password change revokes every token first
        asyncio.run(rig.tokens.revoke_all_tokens(user_id=OWNER))
    elif how == "pc_disconnected":
        rig.pairing.linked.pop(OWNER)
    elif how == "account_deleted":
        rig.db.execute("DELETE FROM padiem_mcp_audit WHERE user_id=?", (OWNER,))
        rig.db.execute("DELETE FROM padiem_mcp_tokens WHERE user_id=?", (OWNER,))
        rig.authority.accounts.discard(OWNER)
    else:
        rig.authority.down = True


ENDINGS = ["connector_disconnected", "password_changed", "pc_disconnected", "account_deleted"]


def test_the_pc_list_and_a_command_work_after_the_login_ended(rig):
    status, listed = rig.tool("pc_devices")
    assert status == 200 and [row["ready"] for row in listed["devices"]] == [True], listed
    assert "guidance" not in listed["devices"][0]
    status, started = rig.tool("pc_shell_start", {"command": "whoami", "mode": "user"})
    assert status == 200 and started.get("job_id"), started
    assert [(row["user_id"], row["device_id"]) for row in rig.dispatched()] == [(OWNER, DEVICE)]


def test_file_and_browser_steps_work_after_the_login_ended(rig):
    rig.stage()
    context = rig.files(mode="context")
    assert context.status_code == 200 and context.json()["roots"], context.text
    listed = rig.files()
    assert listed.status_code == 200, listed.text
    rig.stage(run_id=WEB_RUN)
    opened = rig.browser(run_id=WEB_RUN)
    assert opened.status_code == 200, opened.text
    assert {(row["user_id"], row["device_id"]) for row in rig.dispatched()} == {(OWNER, DEVICE)}
    assert len(rig.dispatched()) == 2


@pytest.mark.parametrize("how", ENDINGS)
def test_every_way_to_end_the_connection_blocks_the_next_call(rig, how):
    rig.stage()
    assert rig.tool("pc_devices")[0] == 200 and rig.files(mode="context").status_code == 200
    _end(rig, how)
    assert rig.tool("pc_devices")[0] == 401
    assert rig.tool("pc_shell_start", {"command": "whoami", "mode": "user"})[0] == 401
    assert rig.files().status_code == 401 and rig.browser().status_code == 401
    assert rig.dispatched() == []


def test_an_authority_that_does_not_answer_allows_nothing(rig):
    rig.stage()
    _end(rig, "authority_down")
    _status, listed = rig.tool("pc_devices")
    assert [row["ready"] for row in listed["devices"]] == [False]
    rig.tool("pc_shell_start", {"command": "whoami", "mode": "user"})
    assert rig.files().status_code == 401 and rig.browser().status_code == 401
    assert rig.dispatched() == []


def test_another_members_pc_opens_on_no_path(rig):
    rig.stage()
    status, refused = rig.tool("pc_shell_start", {"command": "whoami", "mode": "user", "device": "PC-b"})
    assert status != 200 or refused["status"] != "running"
    # A callback cannot name another PC, another member's run, or another member.
    assert rig.files(device=OTHER_DEVICE).status_code == 403
    assert rig.browser(device=OTHER_DEVICE).status_code == 403
    assert rig.files(subject=OTHER_SUBJECT, device=OTHER_DEVICE).status_code == 401
    theirs = rig.connect(OTHER, OTHER_DEVICE)
    rig.stage(run_id=WEB_RUN, user=OTHER, token=theirs)
    assert rig.files(run_id=WEB_RUN).status_code == 401
    assert rig.browser(run_id=WEB_RUN).status_code == 401
    assert rig.dispatched() == []


def test_a_run_no_connector_started_needs_the_login(rig):
    rig.stage(run_id=WEB_RUN, web=True)
    assert rig.files(run_id=WEB_RUN).status_code == 401
    assert rig.browser(run_id=WEB_RUN).status_code == 401
    assert rig.files(run_id="chat_pcq_" + "9" * 32).status_code == 401
    assert rig.authority.lookups == []


def test_nothing_but_the_pc_tools_opens_with_this_proof(rig):
    from app import connector_token_account as proof
    from app.connector_account_shadow import mode_connector_read
    from app.pc_file_exchange_routes import _resolve_chat_owner as exchange_owner

    rig.stage()
    desktop = rig.callback("/internal/claw/engine-desktop", {
        "subject_id": SUBJECT, "run_id": RUN, "mode": "run_status"}, scope={})
    assert desktop.status_code == 401

    async def inside_a_proved_request():
        proof.remember_verified_connector_token(owner_id=OWNER, token_id=rig.token.id)
        request = SimpleNamespace(app=rig.app, state=SimpleNamespace(), cookies={}, headers={})
        account = await proof.connector_token_account(rig.app.state, owner_id=OWNER)
        assert account is not None
        # Memory, the PC file exchange screen and every web owner check still ask for the login.
        assert await _resolve_memory_workspace(request, OWNER) is None
        rig.authority.login = True  # the same call, to show the refusal is the login's
        assert await _resolve_memory_workspace(request, OWNER) == TENANT
        rig.authority.login = False
        for owner in (chat_pc_drive._resolve_chat_owner, exchange_owner):
            with pytest.raises(chat_pc_drive.ChatPCDriveError):
                await owner(request, OWNER)
        for method in ("consent", "workspace", "context"):
            with pytest.raises(IdentityBridgeError):
                await mode_connector_read(
                    rig.authority, method, session_id=account.session_id, device_id=DEVICE)
        with pytest.raises(IdentityBridgeError):
            await rig.authority.resolve_auth_session(session_id=account.session_id)

    asyncio.run(inside_a_proved_request())


def test_off_is_exactly_the_login_refusal(rig):
    rig.switch(False)
    rig.stage()
    _status, listed = rig.tool("pc_devices")
    assert [row["reason"] for row in listed["devices"]] == ["chat_pc_login_expired"]
    rig.tool("pc_shell_start", {"command": "whoami", "mode": "user"})
    assert rig.files().status_code == 401 and rig.browser().status_code == 401
    assert rig.dispatched() == [] and rig.authority.lookups == []


@pytest.mark.parametrize("enabled", [True, False])
def test_a_live_login_is_used_first_and_never_asks_for_the_token_account(rig, enabled):
    rig.switch(enabled)
    rig.authority.login = True
    rig.stage()
    assert rig.files().status_code == 200
    status, started = rig.tool("pc_shell_start", {"command": "whoami", "mode": "user"})
    assert status == 200 and started.get("job_id"), started
    assert rig.authority.lookups == []


def test_an_oauth_connection_lasts_while_it_can_be_refreshed(rig):
    now = datetime.now(timezone.utc)
    issued = asyncio.run(rig.tokens.issue_oauth_tokens(
        client_name="AI", client_id="mcpc_" + "c" * 32, user_id=OWNER, device_id=DEVICE,
        scope="pc", resource="https://chat.example.test/api/mcp", now=now - timedelta(hours=2)))
    token = SimpleNamespace(id=issued["access_token"].split(".")[0])
    rig.stage(token=token)
    assert rig.files().status_code == 200  # the hour-long half lapsed mid-job
    rig.db.execute("UPDATE padiem_mcp_tokens SET refresh_expires_at='2026-01-01T00:00:00.000Z' WHERE id=?", (token.id,))
    assert rig.files().status_code == 401

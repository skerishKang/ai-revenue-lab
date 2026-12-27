"""End-to-end PC tool turns through the real MCP gateway and shell lane.

The gateway, MCP validation, owner/device gates, dispatch staging, shell wait
loop and result projection are real.  Only the PC agent/queue consumer, the
existing owner-context lookup and the mesh source are boundary doubles.
"""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import pytest
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from app import mcp_gateway_shell as shell, member_grade_access
from app.control_plane_identity import IdentityBridgeError
from app.mcp_gateway_execution import execute_mcp_pc_tool
from app.mcp_gateway_transport import MCP_GATEWAY_PATH, mcp_gateway_endpoint
from padiem_ai_core.output_store import OutputStore
from padiem_control_plane.auth_sessions import AuthSessionSnapshot
from padiem_control_plane.contracts import CanonicalSubjectRef, SubjectType

from _support.pc_owner_crosscheck import attach_owner_identity

OWNER = "usr_" + "a" * 32
DEVICE = "dev_" + "b" * 32
TOKEN = "mcp_" + "c" * 32
TOKEN_ID = "mcp_" + "d" * 32
DISPLAY_NAME = "PADIEM-COMMAND-"
RUN_ID = "chat_pcq_" + "e" * 32
CONVERSATION = "chat_" + "f" * 32
OUTPUT = "PC 명령 출력: 완료"
PREFIX = "io.modelcontextprotocol/"
MODERN = "2026-07-28"


def _public_row(row: dict[str, Any]) -> dict[str, Any]:
    return {
        key: row.get(key)
        for key in (
            "dispatch_id", "user_id", "device_id", "run_id", "kind", "state",
            "claimed", "termination", "exit_code", "command_id", "revision_ref",
            "result_sha256", "result_bytes", "user_mode",
        )
    }


class _GatewayStore:
    def __init__(self) -> None:
        self.audit_records: list[dict[str, Any]] = []
        self.receipts: set[str] = set()

    async def authenticate(self, token: str):
        if token != TOKEN:
            return None
        return {"user_id": OWNER, "device_id": DEVICE, "token_id": TOKEN_ID, "name": "시험 AI"}

    async def audit(self, **kwargs: Any) -> None:
        self.audit_records.append(dict(kwargs))
        job_id = kwargs.get("job_receipt_id")
        if isinstance(job_id, str):
            self.receipts.add(job_id)

    async def owns_job_receipt(self, *, identity: dict[str, Any], job_id: str) -> bool:
        return job_id in self.receipts and identity.get("user_id") == OWNER


class _Pairing:
    def __init__(self, *, managed: bool = False) -> None:
        self.managed = managed

    async def is_managed_link(self, *, user_id: str, mesh_node_id: str) -> bool:
        return bool(self.managed and user_id == OWNER and mesh_node_id == DEVICE)

    async def link_for(self, *, user_id: str, mesh_node_id: str):
        if user_id == OWNER and mesh_node_id == DEVICE:
            return {"mesh_node_id": DEVICE, "user_id": OWNER}
        return None

    async def links_for_owner(self, *, user_id: str):
        if user_id != OWNER:
            return []
        return [{"mesh_node_id": DEVICE, "label": DISPLAY_NAME}]

    async def list_helper_update_preferences(self, *, user_id: str):
        """#9976: the owner's active PC link, read the way the strict check reads it."""
        if user_id != OWNER:
            return []
        return [{"link_id": "link_fixture", "mesh_node_id": DEVICE}]


B62_SESSION = "session_fixture"
B54_SESSION = "session_b54_fixture"
SUBJECT = "sub_" + "f" * 32
OWNER_WORKSPACE = "workspace_fixture"


def _owner_snapshot(*, product_id: str, session_id: str):
    return AuthSessionSnapshot(
        session_id=session_id, product_id=product_id,
        subject=CanonicalSubjectRef(subject_type=SubjectType.USER, subject_id=SUBJECT),
        issued_at=datetime.now(timezone.utc) - timedelta(minutes=1),
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        tenant_id=OWNER_WORKSPACE,
    )


class _Authority:
    """Canonical identity authority with the owner's active session per product."""

    def __init__(self) -> None:
        self.established = True

    async def resolve_connector_owner_scope(self, *, session_id: str):
        assert session_id in {B62_SESSION, B54_SESSION}
        if not self.established:
            # The canonical scope has not been established yet: the lane must
            # repair it through ensure_connector_context_for_product_user.
            raise IdentityBridgeError(503, "canonical_scope_not_established", "fixture")
        return {"account_ref": "account_fixture", "workspace_ref": OWNER_WORKSPACE}

    async def ensure_connector_context_for_product_user(self, *, product_user_id: str):
        assert product_user_id == OWNER
        self.established = True

    async def resolve_current_auth_session(self, *, product_id: str, product_user_id: str):
        assert product_user_id == OWNER
        return _owner_snapshot(
            product_id=product_id,
            session_id=B62_SESSION if product_id == "b62" else B54_SESSION,
        )

    async def resolve_auth_session(self, *, session_id: str):
        assert session_id in {B62_SESSION, B54_SESSION}
        return _owner_snapshot(
            product_id="b62" if session_id == B62_SESSION else "b54-padiem-claw",
            session_id=session_id,
        )


class _Admin:
    def __init__(self, *, admin: bool) -> None:
        self.admin = admin

    async def is_global_model_admin(self, *, user_id: str) -> bool:
        return bool(self.admin and user_id == OWNER)


class _MeshSource:
    configured = True
    execution_mode = "mesh"

    def command_target(self, *, account_ref: str, device_id: str):
        assert account_ref == "account_fixture"
        assert device_id == DEVICE
        return {"device_id": DEVICE, "node_ref": DEVICE}


class _History:
    """The fake PC agent's queue and result store.

    ``complete_after`` is the number of public dispatch reads after which the
    fake consumer finishes the oldest pending job.  Zero leaves it queued for a
    stop test; three exercises two growth intervals before the result.
    """

    def __init__(self, *, complete_after: int = 1) -> None:
        self.complete_after = complete_after
        self.runs: dict[str, dict[str, Any]] = {}
        self.rows: dict[str, dict[str, Any]] = {}
        self.queue: list[dict[str, Any]] = []
        self.cancel_calls: list[tuple[str, str]] = []
        self.output_reads: list[dict[str, Any]] = []
        self._public_reads = 0

    async def record_chat_pc_drive_run(self, **kwargs: Any) -> str:
        self.runs[kwargs["run_id"]] = {
            "run_id": kwargs["run_id"],
            "workspace_id": kwargs["workspace_id"],
            "conversation_id": CONVERSATION,
        }
        return CONVERSATION

    async def get_claw_run(self, user_id: str, run_id: str):
        if user_id != OWNER:
            return None
        return self.runs.get(run_id)

    async def get_local_task_correlation(self, user_id: str, run_id: str):
        return None

    async def create_oracle_mesh_dispatch(self, **kwargs: Any) -> dict[str, Any]:
        dispatch_id = "dsp_" + secrets.token_hex(16)
        now = datetime.now(timezone.utc)
        row = {
            **kwargs,
            "dispatch_id": dispatch_id,
            "state": "pending",
            "claimed": False,
            "termination": None,
            "exit_code": None,
            "result_sha256": None,
            "result_bytes": None,
            "expires_at": (now + timedelta(seconds=kwargs.get("ttl_seconds", 60))).isoformat(),
            "output": OUTPUT,
        }
        self.rows[dispatch_id] = row
        self.queue.append(row)
        return dict(row)

    async def get_pc_output_dispatch_for_owner(self, *, user_id: str, dispatch_id: str):
        row = self.rows.get(dispatch_id)
        if row is None or row.get("user_id") != user_id:
            return None
        return dict(row)

    async def get_oracle_mesh_dispatch_for_owner(self, *, user_id: str, dispatch_id: str):
        row = self.rows.get(dispatch_id)
        if row is None or row.get("user_id") != user_id:
            return None
        self._public_reads += 1
        if (self.complete_after and self._public_reads >= self.complete_after
                and row["state"] == "pending"):
            raw = row["output"].encode("utf-8")
            row.update({
                "state": "done",
                "termination": "exited",
                "exit_code": 0,
                "result_sha256": hashlib.sha256(raw).hexdigest(),
                "result_bytes": len(raw),
            })
        return _public_row(row)

    async def read_oracle_mesh_original(self, *, user_id: str, dispatch_id: str,
                                        conversation_id: str, message_id: str):
        row = self.rows.get(dispatch_id)
        if row is None or row.get("user_id") != user_id or row["state"] != "done":
            return None
        raw = row["output"].encode("utf-8")
        return raw, row["result_sha256"]

    async def store_pc_output(self, **kwargs: Any) -> dict[str, Any]:
        row = self.rows[kwargs["dispatch_id"]]
        row["output_ref"] = {
            "handle": "a" * 64,
            "size": len(kwargs["content"].encode("utf-8")),
            "truncated": False,
        }
        return dict(row["output_ref"])

    async def read_pc_output(self, **kwargs: Any):
        self.output_reads.append(dict(kwargs))
        row = next(
            row for row in self.rows.values()
            if row.get("run_id") == kwargs.get("run_id")
        )
        raw = row["output"].encode("utf-8")
        start = kwargs["offset"]
        data = raw[start:start + kwargs["length"]]
        end = start + len(data)
        return {"handle": kwargs["handle"], "content": data.decode("utf-8"),
                "offset": start, "bytes_returned": len(data), "next_offset": end,
                "committed_bytes": len(raw), "eof": end == len(raw)}

    async def cancel_oracle_mesh_dispatches_for_run(self, *, user_id: str, run_id: str) -> int:
        self.cancel_calls.append((user_id, run_id))
        count = 0
        for row in self.rows.values():
            if row.get("user_id") == user_id and row.get("run_id") == run_id and row["state"] == "pending":
                row["state"], row["termination"] = "failed", "cancelled"
                count += 1
        return count


def _install_owner_boundaries(monkeypatch: pytest.MonkeyPatch) -> None:
    from app import mcp_gateway_execution as execution

    async def owner(_request, _uid):
        return SimpleNamespace(session_id="session_fixture", tenant_id="tenant_fixture"), "sub_" + "1" * 32, "workspace_fixture"

    async def context(_request, **_kwargs):
        return SimpleNamespace(
            selection_offline=False,
            selected_device_id=DEVICE,
            selected_confirmed=True,
            tool_available=True,
            execution_device_id=DEVICE,
        )

    async def grant(*_args, **_kwargs):
        return True

    def run_id():
        return RUN_ID

    async def notice(*_args, **_kwargs):
        return None

    monkeypatch.setitem(vars(execution), "_resolve_chat_owner", owner)
    monkeypatch.setattr(execution, "resolve_pc_work_context", context)
    monkeypatch.setitem(vars(execution), "_check_mesh_grant", grant)
    monkeypatch.setitem(vars(execution), "_new_lane_run_id", run_id)
    monkeypatch.setitem(vars(execution), "_append_lane_notice", notice)


def _app(monkeypatch: pytest.MonkeyPatch, *, user_mode: bool, complete_after: int,
         admin: bool = False, managed: bool = False):
    _install_owner_boundaries(monkeypatch)
    monkeypatch.setattr(member_grade_access, "_PC_TOOL_LIMITS_CACHE", {})
    history = _History(complete_after=complete_after)
    gateway_store = _GatewayStore()
    app = Starlette(routes=[
        Route(MCP_GATEWAY_PATH, mcp_gateway_endpoint, methods=["POST", "GET", "DELETE", "OPTIONS"]),
    ])
    app.state.settings = SimpleNamespace(
        public_base_url="https://chat.example.test",
        mcp_pc_shell_enabled=True,
        mcp_pc_shell_user_mode_enabled=user_mode,
    )
    app.state.mcp_gateway_store = gateway_store
    app.state.pc_device_pairing_store = _Pairing(managed=managed)
    app.state.central_model_admin_authorizer = _Admin(admin=admin)
    app.state.history_store = history
    app.state.mcp_gateway_executor = execute_mcp_pc_tool
    authority = _Authority()
    app.state.control_plane_identity_authority = authority
    app.state.oracle_mesh_return_source = _MeshSource()
    # #9976: the strict owner cross-check re-reads both canonical sessions.
    attach_owner_identity(
        app.state, owner=OWNER, subject=SUBJECT, tenant=OWNER_WORKSPACE,
        session_id=B62_SESSION, authority=authority,
    )
    return app, history, gateway_store


def _call(client: TestClient, name: str | None, arguments: dict[str, Any] | None = None):
    method = "tools/list" if name is None else "tools/call"
    params = {"_meta": {PREFIX + "protocolVersion": MODERN, PREFIX + "clientCapabilities": {}}}
    headers = {
        "Authorization": "Bearer " + TOKEN,
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": MODERN,
        "Mcp-Method": method,
    }
    if name is not None:
        params.update(name=name, arguments=arguments)
        headers["Mcp-Name"] = name
    return client.post(MCP_GATEWAY_PATH, headers=headers, json={
        "jsonrpc": "2.0", "id": secrets.randbelow(1_000_000) + 1,
        "method": method, "params": params,
    })


def test_pc_shell_omitting_mode_with_user_mode_on_queues_user_mode_without_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The requested default: user mode ON + no ``mode`` means the user lane."""
    app, history, _ = _app(monkeypatch, user_mode=True, complete_after=1)
    with TestClient(app) as client:
        response = _call(client, "pc_shell", {"command": "whoami", "wait_seconds": 1})

    assert response.status_code == 200, response.text
    assert len(history.queue) == 1
    queued = history.queue[0]
    assert queued["user_mode"] is True
    assert '"timeout_seconds":0' in queued["command_text"]


def test_explicit_user_mode_queues_user_mode_and_zero_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, history, _ = _app(monkeypatch, user_mode=True, complete_after=1)
    with TestClient(app) as client:
        response = _call(
            client,
            "pc_shell",
            {"command": "whoami", "mode": "user", "wait_seconds": 1},
        )

    assert response.status_code == 200, response.text
    queued = history.queue[0]
    assert queued["user_mode"] is True
    assert '"timeout_seconds":0' in queued["command_text"]


def test_explicit_system_stays_system_when_user_mode_is_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, history, _ = _app(monkeypatch, user_mode=True, complete_after=1,
                           admin=True, managed=True)
    with TestClient(app) as client:
        response = _call(
            client,
            "pc_shell",
            {"command": "whoami", "mode": "system", "wait_seconds": 1},
        )

    assert response.status_code == 200, response.text
    queued = history.queue[0]
    assert queued["user_mode"] is False
    assert "PADIEM_MCP_COMMAND_B64" in queued["command_text"]
    assert "timeout_seconds" not in queued["command_text"]


def test_pc_shell_with_user_mode_off_keeps_the_existing_system_payload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # #7565: with the switch off the omitted mode is SYSTEM, so this payload is
    # only reached by an administrator on a managed PC.
    app, history, _ = _app(monkeypatch, user_mode=False, complete_after=1,
                           admin=True, managed=True)
    with TestClient(app) as client:
        response = _call(client, "pc_shell", {"command": "whoami", "wait_seconds": 1})

    assert response.status_code == 200, response.text
    assert len(history.queue) == 1
    queued = history.queue[0]
    assert queued["user_mode"] is False
    assert "PADIEM_MCP_COMMAND_B64" in queued["command_text"]
    assert "timeout_seconds" not in queued["command_text"]


def test_pc_shell_stop_accepts_device_and_reaches_the_queued_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, history, gateway_store = _app(monkeypatch, user_mode=True, complete_after=0)
    with TestClient(app) as client:
        started = _call(client, "pc_shell_start", {"command": "whoami", "mode": "user"})
        assert started.status_code == 200, started.text
        job_id = started.json()["result"]["structuredContent"]["job_id"]
        assert job_id in gateway_store.receipts

        stopped = _call(
            client,
            "pc_shell_stop",
            {"job_id": job_id, "device": DISPLAY_NAME},
        )

    assert stopped.status_code == 200, stopped.text
    result = stopped.json()["result"]["structuredContent"]
    assert result["status"] == "stopping"
    assert history.cancel_calls == [(OWNER, RUN_ID)]
    assert history.rows[job_id]["state"] == "failed"
    assert history.rows[job_id]["termination"] == "cancelled"


def test_pc_shell_hands_back_a_receipt_before_the_consumer_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, history, _ = _app(monkeypatch, user_mode=True, complete_after=3)
    sleeps: list[float] = []

    async def recording_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr(shell.asyncio, "sleep", recording_sleep)

    with TestClient(app) as client:
        response = _call(
            client,
            "pc_shell",
            {"command": "whoami", "mode": "user", "wait_seconds": 30},
        )
        assert response.status_code == 200, response.text
        receipt = response.json()["result"]["structuredContent"]
        assert receipt["status"] == "queued"
        job_id = receipt["job_id"]
        assert history._public_reads == 1 and receipt["output"] == ""

        # The server observes queued -> completed within one bounded read,
        # so the client no longer needs to issue a second poll to see the result.
        first_read = _call(client, "pc_shell_read", {"job_id": job_id})
        assert first_read.status_code == 200, first_read.text
        first_result = first_read.json()["result"]["structuredContent"]
        assert (first_result["status"], first_result["job_id"], first_result["output"]) == (
            "completed", job_id, OUTPUT,
        )

        final = _call(client, "pc_shell_read", {"job_id": job_id})
        assert final.status_code == 200, final.text

    result = final.json()["result"]["structuredContent"]
    assert (result["status"], result["job_id"], result["output"]) == ("completed", job_id, OUTPUT)
    assert history._public_reads == 4 and sleeps == [1.0]
    assert len(history.queue) == 1 and history.cancel_calls == []


@pytest.mark.parametrize("length", [65_537, 90_000])
def test_admin_reads_a_large_range_through_the_mcp_gateway(monkeypatch, tmp_path, length):
    app, history, _ = _app(monkeypatch, user_mode=True, complete_after=0, admin=True)
    output = "a" * 65_534 + "한글🙂" + "b" * 24_440
    raw = output.encode("utf-8")
    store = OutputStore(tmp_path)
    ref = store.store(raw, owner=OWNER, source="test")
    reads = []

    async def store_verified_output(**kwargs):
        assert kwargs["content"] == output and kwargs["user_id"] == OWNER
        return ref

    async def read_page(**kwargs):
        reads.append(kwargs["length"])
        return store.read_page(kwargs["handle"], owner=kwargs["user_id"],
                               offset=kwargs["offset"], length=min(kwargs["length"], 65_536))

    monkeypatch.setattr(history, "store_pc_output", store_verified_output)
    monkeypatch.setattr(history, "read_pc_output", read_page)
    with TestClient(app) as client:
        tools = _call(client, None).json()["result"]["tools"]
        schema = next(tool["inputSchema"] for tool in tools if tool["name"] == "pc_shell_read")
        assert "maximum" not in schema["properties"]["length"]

        started = _call(client, "pc_shell_start", {"command": "echo synthetic"}).json()
        job = started["result"]["structuredContent"]["job_id"]
        history.rows[job].update(claimed=True, output=output)
        args = {"job_id": job, "length": length, "wait_seconds": 0}
        running = _call(client, "pc_shell_read", args).json()["result"]["structuredContent"]
        assert running["status"] == "running"
        assert tuple(running[k] for k in ("offset", "bytes_returned", "next_offset",
                                          "committed_bytes", "eof")) == (0, 0, 0, 0, False)
        assert not reads

        history.complete_after = 1
        first = _call(client, "pc_shell_read", args).json()["result"]["structuredContent"]
        repeated = _call(client, "pc_shell_read", args).json()["result"]["structuredContent"]
        second = _call(client, "pc_shell_read", {**args, "offset": first["next_offset"]}).json()
        final = second["result"]["structuredContent"]

    assert first == repeated
    # The queue answers one window per call; the answer joins the windows, so the first
    # answer carries the whole requested range (both ends here are character boundaries).
    assert reads and max(reads) <= length
    expected_first = min(length, len(raw))
    assert first["status"] == "completed" and first["offset"] == 0
    assert first["bytes_returned"] == first["next_offset"] == expected_first
    assert first["eof"] is (expected_first == len(raw))
    assert final["eof"] is True and final["offset"] == first["next_offset"]
    assert final["offset"] + final["bytes_returned"] == final["next_offset"] == len(raw)
    assert first["committed_bytes"] == final["committed_bytes"] == len(raw)
    assert first["output"] + final["output"] == output
    assert (first["output"] + final["output"]).encode("utf-8") == raw
    assert len(history.queue) == 1


def test_member_read_limit_is_preserved_in_tools_list_and_call(monkeypatch):
    app, history, _ = _app(monkeypatch, user_mode=True, complete_after=1)
    with TestClient(app) as client:
        tools = _call(client, None).json()["result"]["tools"]
        schema = next(tool["inputSchema"] for tool in tools if tool["name"] == "pc_shell_read")
        assert schema["properties"]["length"]["maximum"] == 65_536
        started = _call(client, "pc_shell_start", {"command": "echo synthetic"}).json()
        args = {"job_id": started["result"]["structuredContent"]["job_id"], "length": 65_536}
        boundary = _call(client, "pc_shell_read", args).json()["result"]["structuredContent"]
        assert boundary["eof"] is True and boundary["output"] == OUTPUT
        for length in (65_537, 90_000):
            refused = _call(client, "pc_shell_read", {**args, "length": length}).json()
            assert refused["error"]["code"] == -32602

    assert [read["length"] for read in history.output_reads] == [65_536]


def test_system_mode_runs_for_an_admin_on_a_managed_pc(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, history, gateway_store = _app(
        monkeypatch, user_mode=True, complete_after=1, admin=True, managed=True,
    )
    with TestClient(app) as client:
        response = _call(
            client,
            "pc_shell",
            {"command": "whoami", "mode": "system", "wait_seconds": 1},
        )

    assert response.status_code == 200, response.text
    queued = history.queue[0]
    assert queued["user_mode"] is False
    assert "PADIEM_MCP_COMMAND_B64" in queued["command_text"]
    assert [row["status"] for row in gateway_store.audit_records] == ["requested", "completed"]
    assert all(row.get("command_bytes") == len("whoami") for row in gateway_store.audit_records)


def test_system_mode_is_denied_for_an_admin_on_an_unmanaged_pc(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, history, gateway_store = _app(
        monkeypatch, user_mode=True, complete_after=1, admin=True, managed=False,
    )
    with TestClient(app) as client:
        response = _call(
            client,
            "pc_shell",
            {"command": "whoami", "mode": "system", "wait_seconds": 1},
        )

    assert response.status_code == 200, response.text
    result = response.json()["result"]["structuredContent"]
    assert result["status"] == "denied"
    assert result["deny_reason"] == "pc_shell_system_denied"
    assert result["answer"] == "SYSTEM 실행은 관리자와 관리(계약) PC에서만 허용됩니다."
    assert history.queue == []
    assert [row["status"] for row in gateway_store.audit_records] == ["requested", "denied"]
    assert all(row.get("command_bytes") == len("whoami") for row in gateway_store.audit_records)


def test_system_mode_is_denied_for_a_non_admin_on_a_managed_pc(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, history, gateway_store = _app(
        monkeypatch, user_mode=True, complete_after=1, admin=False, managed=True,
    )
    with TestClient(app) as client:
        response = _call(
            client,
            "pc_shell",
            {"command": "whoami", "mode": "system", "wait_seconds": 1},
        )

    result = response.json()["result"]["structuredContent"]
    assert result["status"] == "denied"
    assert result["deny_reason"] == "pc_shell_system_denied"
    assert history.queue == []
    assert [row["status"] for row in gateway_store.audit_records] == ["requested", "denied"]


def test_pc_shell_start_uses_the_same_system_rule(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, history, _ = _app(
        monkeypatch, user_mode=True, complete_after=0, admin=False, managed=False,
    )
    with TestClient(app) as client:
        response = _call(client, "pc_shell_start", {"command": "whoami", "mode": "system"})

    assert response.status_code == 200, response.text
    result = response.json()["result"]["structuredContent"]
    assert result["status"] == "denied"
    assert result["deny_reason"] == "pc_shell_system_denied"
    assert history.queue == []


# #7565: the SYSTEM rule must not depend on the user-mode switch. With the
# switch off the default (omitted) mode is SYSTEM, which is exactly the case
# the switch-on tests above never reached.
@pytest.mark.parametrize("tool, arguments", [
    ("pc_shell", {"command": "whoami", "wait_seconds": 1}),
    ("pc_shell_start", {"command": "whoami"}),
])
@pytest.mark.parametrize("admin, managed", [(False, False), (False, True), (True, False)])
def test_system_rule_applies_with_user_mode_off(
    monkeypatch: pytest.MonkeyPatch, tool, arguments, admin, managed,
) -> None:
    app, history, gateway_store = _app(
        monkeypatch, user_mode=False, complete_after=1, admin=admin, managed=managed,
    )
    with TestClient(app) as client:
        response = _call(client, tool, arguments)

    assert response.status_code == 200, response.text
    result = response.json()["result"]["structuredContent"]
    assert result["status"] == "denied"
    assert result["deny_reason"] == "pc_shell_system_denied"
    assert history.queue == []
    assert [row["status"] for row in gateway_store.audit_records] == ["requested", "denied"]


def test_system_default_runs_for_an_admin_on_a_managed_pc_with_user_mode_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, history, _ = _app(monkeypatch, user_mode=False, complete_after=0,
                           admin=True, managed=True)
    with TestClient(app) as client:
        response = _call(client, "pc_shell_start", {"command": "whoami"})

    assert response.status_code == 200, response.text
    receipt = response.json()["result"]["structuredContent"]
    assert receipt["status"] == "queued"
    assert len(history.queue) == 1
    assert history.queue[0]["dispatch_id"] == receipt["job_id"]
    assert history.queue[0]["user_mode"] is False


# #9214: a member's active ownership pairing grants that PC, not SYSTEM.
# The real Mesh grant is used here (no deployment ownership-map row). This
# checks the authorization boundary together with the real MCP shell dispatch.
@pytest.mark.parametrize("admin,managed,mode,allowed", [
    (False, False, "system", False),
    (False, False, "user", True),
    (True, True, "system", True),
])
def test_active_member_pairing_never_promotes_to_system(
    monkeypatch: pytest.MonkeyPatch, admin: bool, managed: bool,
    mode: str, allowed: bool,
) -> None:
    from app import chat_pc_drive, mcp_gateway_execution as execution

    app, history, gateway_store = _app(
        monkeypatch, user_mode=True, complete_after=1, admin=admin, managed=managed,
    )

    class PairedOnly(_Pairing):
        async def links_for_owner(self, *, user_id: str):
            if user_id != OWNER:
                return []
            return [{
                "user_id": OWNER, "mesh_node_id": DEVICE,
                "state": "active", "label": DISPLAY_NAME,
            }]

    class NoDeploymentGrant(_MeshSource):
        def command_target(self, *, account_ref: str, device_id: str):
            return None

        def command_target_matches(self, *, account_ref: str, device_id: str):
            return []

    app.state.pc_device_pairing_store = PairedOnly(managed=managed)
    # The administrator retains the historical deployment-map command grant.
    # The member exercises the new owner-pairing-only USER dispatch path.
    app.state.oracle_mesh_return_source = (
        _MeshSource() if admin else NoDeploymentGrant()
    )
    # _app stubs the final grant for unrelated tests; use the actual pairing
    # authorization here so the member reaches exactly the new #9214 path.
    monkeypatch.setitem(vars(execution), "_check_mesh_grant", chat_pc_drive._check_mesh_grant)

    with TestClient(app) as client:
        response = _call(
            client, "pc_shell",
            {"command": "whoami", "mode": mode, "wait_seconds": 1},
        )

    assert response.status_code == 200, response.text
    result = response.json()["result"]["structuredContent"]
    if allowed:
        assert result["status"] in ("completed", "queued"), result
        assert len(history.queue) == 1
        assert history.queue[0]["user_mode"] is (mode == "user")
        assert [row["status"] for row in gateway_store.audit_records] == [
            "requested", "completed",
        ]
    else:
        assert result["status"] == "denied"
        assert result["deny_reason"] == "pc_shell_system_denied"
        assert history.queue == []
        assert [row["status"] for row in gateway_store.audit_records] == [
            "requested", "denied",
        ]


@pytest.mark.parametrize("tool,arguments", [
    ("pc_shell", {"command": "whoami", "mode": "system", "wait_seconds": 1}),
    ("pc_shell_start", {"command": "whoami", "mode": "system"}),
])
def test_member_pairing_alone_refuses_both_system_shell_entrypoints(
    monkeypatch: pytest.MonkeyPatch, tool: str, arguments: dict[str, Any],
) -> None:
    from app import chat_pc_drive, mcp_gateway_execution as execution

    app, history, _ = _app(
        monkeypatch, user_mode=True, complete_after=1, admin=False, managed=False,
    )

    class PairedOnly(_Pairing):
        async def links_for_owner(self, *, user_id: str):
            return ([{
                "user_id": OWNER, "mesh_node_id": DEVICE,
                "state": "active", "label": DISPLAY_NAME,
            }] if user_id == OWNER else [])

    app.state.pc_device_pairing_store = PairedOnly(managed=False)
    monkeypatch.setitem(vars(execution), "_check_mesh_grant", chat_pc_drive._check_mesh_grant)
    with TestClient(app) as client:
        response = _call(client, tool, arguments)
    assert response.status_code == 200, response.text
    result = response.json()["result"]["structuredContent"]
    assert result["status"] == "denied"
    assert result["deny_reason"] == "pc_shell_system_denied"
    assert history.queue == []


def test_active_pairing_runs_user_shell_without_connector_subject(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A verified owner may dispatch USER work without a shadow owner scope."""
    from app import chat_pc_drive, mcp_gateway_execution as execution
    from app import oracle_mesh_dispatch

    app, history, _ = _app(
        monkeypatch, user_mode=True, complete_after=1, admin=False, managed=False,
    )

    class PairedOnly(_Pairing):
        async def links_for_owner(self, *, user_id: str):
            return ([{
                "mesh_node_id": DEVICE, "user_id": OWNER,
                "state": "active", "label": DISPLAY_NAME,
            }] if user_id == OWNER else [])

    class NoMap(_MeshSource):
        def command_target(self, *, account_ref: str, device_id: str):
            return None

    # #9976: an owner whose canonical connector scope is not established yet.
    # The lane repairs it through ensure_connector_context_for_product_user on
    # the strength of the active link alone, and only then may queue.
    authority = _Authority()
    authority.established = False
    app.state.control_plane_identity_authority = authority
    attach_owner_identity(
        app.state, owner=OWNER, subject=SUBJECT, tenant=OWNER_WORKSPACE,
        session_id=B62_SESSION, authority=authority,
    )
    app.state.pc_device_pairing_store = PairedOnly()
    app.state.oracle_mesh_return_source = NoMap()
    # A fresh Mesh-only receipt is connectivity evidence, not an owner grant.
    app.state.mesh_device_presence_store = SimpleNamespace(
        load=lambda *, device_id: {
            "device_id": device_id,
            "source": "mesh",
            "credential_generation": None,
            "connected": True,
            "received_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    monkeypatch.setitem(vars(execution), "_check_mesh_grant", chat_pc_drive._check_mesh_grant)

    with TestClient(app) as client:
        response = _call(
            client, "pc_shell",
            {"command": "whoami", "mode": "user", "wait_seconds": 1},
        )
    assert response.status_code == 200, response.text
    result = response.json()["result"]["structuredContent"]
    # The scope was repaired before anything was queued.
    assert authority.established is True
    assert result["status"] in {"queued", "completed"}, result
    assert len(history.queue) == 1
    assert history.queue[0]["user_mode"] is True

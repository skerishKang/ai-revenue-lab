"""PC 선택·세션·채팅 스트림의 HTTP 경계 시험 준비."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace

import httpx
import pytest
from starlette.requests import Request

from _support.mcp_pc_session_rig import UID, DEVICE as SESSION_DEVICE
from app import chat_pc_session, oracle_mesh_dispatch as mesh_dispatch

import app.chat_pc_drive as lane
import app.pc_work_context as pc_work_context
from app.auth import SESSION_COOKIE, create_session_token
from app.config import Settings
from app.main import create_app
from app.orchestration_bridge import B62EngineOrchestrationBridge, B62OrchestrationResult
from app.orchestration_routes import install_orchestration_routes

ORIGIN = "https://chat.example.test"
OWNER = "usr_" + "4" * 32
SESSION_SECRET = "issue-5573-http-boundary-session-secret-000000000000"
DEVICE = "node/meshdomain1/owner-pc"
OTHER_DEVICE = "node/meshdomain1/other-owner-pc"
SECOND = "node/meshdomain1/n0t1$K_lipvoice"
PC_TEXT = (
    "내 PC의 MeshCentralTrial 폴더에서 파일 목록을 보고, "
    "meshcentral-padiem-trial.txt 파일 내용을 읽어줘"
)
LIST_ONLY = "PC의 5015-conditions-20261022 폴더에 있는 파일 목록만 보여줘"
PLAIN_TEXT = "3과 5의 최소공배수를 한 문장으로 답해줘"
PC_RUN = "chat_pcq_" + "a" * 32


def _settings() -> Settings:
    return Settings.from_values(
        runtime_mode="mock", auth_mode="google", public_base_url=ORIGIN,
        google_client_id="unit-test-client.apps.googleusercontent.com",
        google_client_secret="unit-test-secret",
        session_secret=SESSION_SECRET, session_max_age_seconds=3600,
    )


class _Store:
    """Chat history that records every staging attempt, with a failable seam."""

    def __init__(self):
        self.staged = []
        self.pending_turns = []
        self.answers = []
        self.fail = None
        self.run_row = None

    def _fail(self, method):
        if self.fail == method:
            raise RuntimeError("D1_ERROR: database is locked")

    async def get_user(self, user_id):
        return None

    async def append_exchange(self, user_id, conversation_id, user_text, answer, **options):
        return conversation_id or ("chat_" + "n" * 32)

    async def record_chat_pc_drive_run(self, **fields):
        self._fail("record_chat_pc_drive_run")
        self.staged.append(fields)
        if self.run_row is None:
            self.run_row = {**fields, "conversation_id": "chat_" + "s" * 32}
        return "chat_" + "s" * 32

    async def get_claw_run(self, user_id, run_id):
        self._fail("get_claw_run")
        return self.run_row

    async def seal_run_terminal(self, **fields):
        self._fail("seal_run_terminal")
        return True

    async def append_local_task_result(self, **fields):
        self._fail("append_local_task_result")
        return True

    async def begin_chat_stream_turn(self, **fields):
        self.pending_turns.append(fields)
        return "chat_" + "s" * 32

    async def finish_chat_stream_turn(self, **fields):
        self.answers.append(fields)
        return "chat_" + "s" * 32

    async def get_pc_run_scope_notice(self, *, user_id: str, run_id: str):
        return None


class _Bridge(B62EngineOrchestrationBridge):
    """The ordinary Engine turn, recorded instead of sent."""

    def __init__(self):
        super().__init__(client=object(), store=object())
        self.requests = []

    async def start(self, **fields):
        self.requests.append(fields)
        return B62OrchestrationResult({}, "ok", fields["user_text"], fields["conversation_id"], "complete")


def chat_request(payload, store, model, *, app=None):
    from _support.turn_save import chat_app

    request = Request({"type": "http", "method": "POST", "path": "/api/chat/stream",
                       "headers": [(b"content-type", b"application/json")],
                       "app": app or chat_app(store, model)})
    request._body = json.dumps(payload).encode()
    return request


async def stream_body(request):
    from app.chat_routes import api_chat_stream

    response = await api_chat_stream(request)
    iterator = getattr(response, "body_iterator", None)
    body = bytes(response.body) if iterator is None else b"".join([bytes(chunk) async for chunk in iterator])
    return response.status_code, body


def sse_frames(body):
    from _support.turn_save import last_sse

    text = body.decode() if isinstance(body, bytes) else body
    return [last_sse(frame) for frame in text.split("\n\n") if frame.startswith("event:")]


class RecordingModel:
    def __init__(self, answer="ok", *, tool=None):
        self.calls = []
        self.answer = answer
        self.tool = tool

    async def stream_text_auto(self, messages, **options):
        from app.b14_client import ChatStreamEvent, ChatToolCall
        from app.model_policy import resolve_request_model_policy

        self.calls.append(dict(messages=messages, policy=resolve_request_model_policy(messages), **options))
        if self.tool:
            yield ChatStreamEvent(tool_call=ChatToolCall(id="tc1", name=self.tool, arguments={}))
        else:
            yield ChatStreamEvent(delta_content=self.answer)
            yield ChatStreamEvent(done=True)


def _wire(monkeypatch, *, selected=True, devices=True, mesh_ready=True,
          tools_declared=True):
    context = pc_work_context.PcWorkContext(
        broker_status="ready" if devices else "no_device",
        devices=(
            pc_work_context.PcWorkDevice(DEVICE, None, "CONNECTED", True),
        ) if devices else (),
        execution=pc_work_context.PcExecutionTarget(
            status="ready" if mesh_ready else "no_target",
            device_id=DEVICE if mesh_ready else None,
        ),
        mapping="confirmed" if mesh_ready else "unknown",
        selected_device_id=DEVICE if selected is True else None,
        saved_selection_status=(
            pc_work_context.SAVED_SELECTION_SELECTED if selected is True
            else pc_work_context.SAVED_SELECTION_UNAVAILABLE
            if selected is False else pc_work_context.SAVED_SELECTION_NONE
        ),
    )

    store = _Store()
    app = create_app(settings=_settings(), history_store=store)
    bridge = _Bridge()
    install_orchestration_routes(app, bridge)
    app.state.b14_client = RecordingModel(tool="files_list")

    async def _state(request, **kwargs):
        return lane.PC_CONNECTION_AVAILABLE if mesh_ready else lane.PC_CONNECTION_UNKNOWN

    monkeypatch.setattr(lane, "chat_pc_connection_state", _state)

    async def _declares(request, model_id):
        return tools_declared

    async def _owner(request, uid):
        return SimpleNamespace(session_id="sess_5573"), OWNER, "tenant-1"

    async def _grant(request, session, *, device_id=None, owner_ref=None):
        return True

    async def _read(request, *, owner_id, workspace_id):
        return SimpleNamespace(status=context.saved_selection_status, device_id=context.selected_device_id)

    async def _resolve(request, **kwargs):
        return context

    async def _file_target(*args, **kwargs):
        return {"root": "C:/approved"}, None
    from app import oracle_mesh_read_return_routes as mesh_routes
    monkeypatch.setattr(mesh_routes, "_engine_pc_files_target", _file_target)
    monkeypatch.setattr(lane, "chat_pc_route_declares_tools", _declares)
    monkeypatch.setattr(lane, "_resolve_chat_owner", _owner)
    monkeypatch.setattr(lane, "_check_mesh_grant", _grant)
    monkeypatch.setattr(pc_work_context, "read_saved_device_selection", _read)
    monkeypatch.setattr(pc_work_context, "resolve_pc_work_context", _resolve)
    monkeypatch.setattr(
        pc_work_context, "render_pc_work_context",
        lambda ctx: "selected PC: " + DEVICE,
    )
    return app, bridge, store


def _client(app):
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=ORIGIN,
    )
    client.cookies.set(
        SESSION_COOKIE, create_session_token(_settings(), OWNER, canonical_session_id="session_test_a"),
        domain="chat.example.test", path="/",
    )
    return client


async def _post(app, text, *, device_id=None, pc_run_id=None):
    body = {"messages": [{"role": "user", "content": text}], "skill": "auto"}
    if device_id is not None:
        body["device_id"] = device_id
    if pc_run_id is not None:
        body["pc_run_id"] = pc_run_id
    async with _client(app) as client:
        return await client.post(
            "/api/chat/stream", headers={"Origin": ORIGIN}, json=body,
        )


CID = "chat_" + "9" * 32


@pytest.fixture
def app_rig(rig, monkeypatch):
    request, history, helper, queue = rig
    request.app.state.settings.chat_pc_session_enabled = True
    history.messages, history.notices = [], []
    history.conversations = {CID, "chat_" + "8" * 32}
    request.app.state.fixture_user = UID

    async def verify(req):
        return SimpleNamespace(session_id="session_fixture", tenant_id="workspace"), None

    async def workspace(*args):
        return "workspace"

    async def selected(req, *, owner_id, workspace_id):
        assert (owner_id, workspace_id) == (UID, "workspace")
        return SimpleNamespace(status="selected", device_id=SESSION_DEVICE)

    monkeypatch.setattr("app.pc_work_context.read_saved_device_selection", selected)

    async def conversation(uid, cid, **kwargs):
        return {"id": cid} if uid == UID and cid in history.conversations else None

    async def stage(**fields):
        cid = fields["conversation_id"] or CID
        history.runs[fields["run_id"]] = {**fields, "conversation_id": cid}
        history.messages.append({"role": "user", "content": fields["user_text"], "conversation_id": cid})
        return cid

    async def begin(**fields):
        return await stage(**fields)

    async def record(**fields):
        history.runs[fields["run_id"]] = {**fields, "created_at": datetime.now(timezone.utc).isoformat()}

    async def run(uid, rid):
        value = history.runs.get(rid)
        return value if value and value["user_id"] == uid else None

    async def recent(uid, **kwargs):
        return [v for v in reversed(list(history.runs.values())) if v["user_id"] == uid]

    async def context(uid, cid, **kwargs):
        return {"id": cid, "messages": [m for m in history.messages if m["conversation_id"] == cid]}

    async def private_turn(*, user_id, run_id):
        row = await run(user_id, run_id)
        if row is None:
            return None
        rows = [m for m in history.messages if m["conversation_id"] == row["conversation_id"]]
        return rows[-1]["content"] if rows else None

    async def consume(uid, rid, *, action):
        value = await run(uid, rid)
        if value and value.get("action") == action and value.get("status") == "waiting_approval":
            value["status"] = "cancelled"
            return True
        return False

    async def notice(**fields):
        history.notices.append(fields)
        return True

    async def memory(method, *, ref, text=None):
        if method == "take_desktop_text":
            return await queue.take_desktop_text(ref=ref)
        assert method == "deposit_desktop_text"
        queue.values[ref] = text
        return True

    from app import auth_routes, claw_connector_enrollment_routes, oracle_mesh_read_return_routes
    monkeypatch.setattr(claw_connector_enrollment_routes, "_verified_owner_request", verify)
    monkeypatch.setattr(auth_routes, "current_user_id", lambda req: req.app.state.fixture_user)
    monkeypatch.setattr(oracle_mesh_read_return_routes, "_dispatch_workspace_id", workspace)
    monkeypatch.setattr(mesh_dispatch, "_dispatch_workspace_id", workspace)
    monkeypatch.setattr(history, "record_chat_pc_drive_run", stage)
    monkeypatch.setattr(history, "get_conversation", conversation, raising=False)
    monkeypatch.setattr(history, "get_claw_run", run, raising=False)
    monkeypatch.setattr(history, "begin_chat_stream_turn", begin, raising=False)
    monkeypatch.setattr(history, "record_claw_run", record, raising=False)
    monkeypatch.setattr(history, "list_recent_claw_runs", recent, raising=False)
    monkeypatch.setattr(history, "get_conversation_model_context", context, raising=False)
    monkeypatch.setattr(history, "read_pc_session_confirmation_turn", private_turn, raising=False)
    monkeypatch.setattr(history, "consume_pc_command_confirmation", consume, raising=False)
    monkeypatch.setattr(history, "append_step_result_message", notice, raising=False)
    monkeypatch.setattr(queue, "call", memory)
    return rig


def turn(rig, text, *, cid=CID, **options):
    response = asyncio.run(chat_pc_session.handle_owner_turn(rig[0], user_text=text, conversation_id=cid,
                                                  selected_device=SESSION_DEVICE, **options))
    return None if response is None else json.loads(bytes(response.body))


def opened(rig):
    result = turn(rig, "PC 세션 시작 `python`")
    assert result is not None and result["pc_session"]["ok"] is True, result
    return result["pc_session"]["job_id"]


def card(rig, job, **fields):
    request = Request({"type": "http", "method": "POST", "path": chat_pc_session.API_PATH,
                       "headers": [(b"content-type", b"application/json")], "app": rig[0].app})
    request._body = json.dumps({"conversation_id": CID, "op": "input", "job_id": job, **fields}).encode()
    response = asyncio.run(chat_pc_session.session_card_request(request))
    return json.loads(bytes(response.body))

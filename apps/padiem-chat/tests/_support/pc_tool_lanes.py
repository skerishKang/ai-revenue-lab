"""작업 길과 채팅 길에 같은 PC 일을 시키는 시험 도구.

저장소, 두 길의 처리 순서, PC 일을 남기고 기다리고 판정하는 코드는 실제 것이다. 모델과 엔진,
PC로 나가는 마지막 한 걸음만 대역이다.
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from starlette.requests import Request

from _support.lane_screen import CountingGate
from _support.multi_tool_result_storage import _dispatch_arguments
from _support.turn_save import (
    ANSWER, OWNER, body, chat_app, open_store, orchestration_request, post, saved_turns, sign_in,
)
from app import chat_pc_drive, chat_routes, claw_routes, orchestration_routes, pc_delegation_routes
from app import oracle_mesh_read_return_routes as mesh_routes
from app.claw_local_task_result_projection import result_message_id
from app.d1_sqlite import SqliteD1
from app.orchestration_bridge import B62EngineOrchestrationBridge, D1OrchestrationStateStore
from padiem_ai_engine_client import PadiemAiEngineClient, PadiemAiEngineClientError

ASK = "내 PC 바탕화면 파일 목록 보여줘"
LISTED = "바탕화면 파일은 notes.txt 하나입니다."
RUN = "chat_pcq_" + "a" * 32
WORKSPACE = "ws-pc-lanes"
PAUSE = {"approval_pause": {"continuation_id": "pause_1", "expires_at": "2099-01-01T00:00:00+00:00"},
         "continuation_ref": "cont_12345678"}
HANG = "hang"


def event(**fields):
    return SimpleNamespace(**{
        "tool_call": None, "delta_thought": None, "delta_content": None, "done": False,
        "finish_reason": None, "model": "test-model", **fields})


def tool_call(name="files_list"):
    return event(tool_call=SimpleNamespace(name=name, arguments={}))


class PcModel:
    """차례마다 준비한 사건을 흘린다. 도구를 받지 않은 차례에는 글로 답한다.

    그냥 "네"라고만 하면, 도구를 꼭 부르라고 한 때에만 도구를 부른다.
    """

    def __init__(self, *turns):
        self.turns = list(turns)
        self.calls = 0
        self.offered: list[list[str]] = []

    async def stream_text_auto(self, messages, *, tools=(), tool_choice="auto", **_options):
        self.calls += 1
        self.offered.append([tool.name for tool in tools])
        asked = tool_choice == "required" or messages[-1]["content"] != "네"
        events = self.turns.pop(0) if self.turns and tools and asked else (event(delta_content=ANSWER), event(done=True))
        for item in events:
            yield item


class ResumeClient:
    """승인 뒤 엔진 대역. 승인하면 PC로 명령을 내보내고, 엔진처럼 이어 가기를 한 번만 쓴다."""

    def __init__(self):
        self.error: Exception | None = None
        self.answer: str | None = LISTED
        self.next_pause = None
        self.resumed: list[str] = []
        self.on_approved = None
        self.gate: asyncio.Event | None = None
        self.reached = asyncio.Event()

    async def resume_orchestration(self, request):
        outcome = request["decision"]["outcome"]
        self.resumed.append(outcome)
        if outcome == "denied":
            raise PadiemAiEngineClientError("denied", code="approval_denied", status=409)
        if self.on_approved is not None:
            await self.on_approved(request["session_id"])
        self.reached.set()
        if self.gate is not None:
            await self.gate.wait()
        if self.error is not None:
            raise self.error
        return self._raw("approval_paused" if self.next_pause else "run_completed")

    async def cancel_orchestration_pause(self, _request):
        return {"status": "cancelled", "events": self._raw("run_cancelled")["events"]}

    def _raw(self, last):
        return {
            "events": [{"event_id": f"evt_{at}", "run_id": "run_1", "trace_id": "trace_1",
                        "app_id": "padiem-chat", "kind": kind, "sequence": at}
                       for at, kind in enumerate(("run_started", last), start=1)],
            "execution": {"answer": None if self.next_pause else self.answer},
            "approval_pause": self.next_pause,
            **({"continuation_ref": "cont_87654321"} if self.next_pause else {})}


class PcBridge(B62EngineOrchestrationBridge):
    """시작은 ``script``대로 답하는 대역이고, 멈춤 저장과 이어 가기는 실제 코드다."""

    def __init__(self, script, store):
        super().__init__(client=ResumeClient(), store=store)
        self.script = script
        self.before_answer = None  # PC로 명령이 나가고 결과가 오는 순서
        self.started: list[dict] = []
        self.reached = asyncio.Event()

    async def start(self, **asked):
        self.started.append(asked)
        if self.before_answer is not None:
            await self.before_answer(asked["session_id"])
        self.reached.set()
        if self.script == HANG:
            await asyncio.Event().wait()
        if isinstance(self.script, Exception):
            raise self.script
        answer, orchestration = self.script
        await self._persist_pause(
            public=orchestration, user_id=asked["user_id"], user_text=asked["user_text"],
            conversation_id=asked["conversation_id"], engine_request={
                "session_id": asked["session_id"], "agent_plan": dict(asked["agent_plan"])})
        return SimpleNamespace(
            answer=answer, orchestration=orchestration, user_text=asked["user_text"],
            conversation_id=asked["conversation_id"], decision_status=None)


class PcLanes:
    def __init__(self, monkeypatch, *, script=(LISTED, {}), events=None, wait=None, sends=True, arrives=None):
        """``sends``면 PC로 명령이 나가고, ``arrives``면 엔진이 답하기 전에 결과가 확인된다."""
        self.store, self.db = open_store()
        self.bridge = PcBridge(script, D1OrchestrationStateStore(SqliteD1(self.db)))
        self.client = self.bridge._client
        self.gate = CountingGate()
        self.model = PcModel(*([events or (tool_call(),)] * 4))
        self.online = True
        self.reachable = True
        arrives = script == (LISTED, {}) if arrives is None else arrives

        async def on_approved(run_id):
            await self.send_to_pc(run_id)
            await self.finish_late(run_id)

        self.client.on_approved = on_approved
        paused = isinstance(script, tuple) and script[0] is None

        async def before_answer(run_id):
            if sends and not paused:
                await self.send_to_pc(run_id)
            if arrives:
                await self.finish_late(run_id)

        self.bridge.before_answer = before_answer
        self.waits: list[float | None] = []
        self.commands: list[str] = []
        sign_in(monkeypatch)
        monkeypatch.setattr(claw_routes, "auth_ready", lambda request: True)
        monkeypatch.setattr(claw_routes, "current_user_id", lambda request: OWNER)

        async def context(_request, **_asked):
            return None if not self.online else {
                "workspace_id": WORKSPACE, "subject_id": "sub", "pc_tools": {
                    "device_id": "device-1", "allowed_scopes": ["query_drives", "files_list", "files"]}}

        async def offered(_request, *, user_text=None, **_who):
            return chat_pc_drive.pc_tools_for_turn(user_text) if self.online else ()

        async def yes(*_args, **_kwargs):
            return True

        async def none(*_args, **_kwargs):
            return None

        async def execute(request, *, selected_tool, run_id=None, result_wait_seconds=None, declared_plan=None,
                          conversation_messages=None, **asked):
            """주인과 PC를 확인한 다음부터는 실제 코드다."""
            self.waits.append(result_wait_seconds)
            await chat_pc_drive._refuse_existing_client_run_id(self.store, uid=OWNER, client_run_id=run_id)
            if not self.reachable:
                raise chat_pc_drive.ChatPCDriveError(
                    "chat_pc_target_unavailable", "선택한 PC의 서버 실행 대상을 확인할 수 없습니다.", 409)
            return await chat_pc_drive._execute_chat_pc_files_lane(
                request, store=self.store, uid=OWNER, subject_id="sub", workspace_id=WORKSPACE,
                agent_plan=chat_pc_drive.chat_pc_plan_for_tool(selected_tool), run_id=run_id,
                result_wait_seconds=result_wait_seconds if wait is None else wait, **asked)

        async def dispatch(_request, *, command, **_rest):
            self.commands.append(command)
            return SimpleNamespace(status_code=200, body=b"{}")

        monkeypatch.setattr(chat_pc_drive, "resolve_chat_pc_stream_context", context)
        monkeypatch.setattr(chat_pc_drive, "execute_chat_pc_drive_lane", execute)
        monkeypatch.setattr(chat_pc_drive, "chat_pc_route_declares_tools", yes)
        monkeypatch.setattr(orchestration_routes, "model_supports_pc_tools", lambda _model: True)
        monkeypatch.setattr(chat_routes, "_chat_pc_tools_for_turn", offered)
        monkeypatch.setattr(pc_delegation_routes, "load_pc_delegation", none)
        monkeypatch.setattr(mesh_routes, "dispatch_oracle_mesh_command_intent", dispatch)

    def chat_state(self):
        app = chat_app(self.store, self.model)
        app.state.orchestration_bridge = self.bridge
        app.state.usage_gate_enforced, app.state.usage_gate = True, self.gate
        return app

    async def frames(self, lane, text=ASK, **extra):
        """(상태 코드, [(신호, 값)]). 두 길의 신호를 같은 이름과 칸으로 맞춘다."""
        payload = body(text=text, **extra)
        if lane == "chat":
            status, sent = await post(self.chat_state(), "/api/chat/stream", payload)
            if not sent.startswith("event:"):
                return status, [_whole(status, json.loads(sent))]
            return status, _sse(sent)
        request = orchestration_request(self.store, self.bridge, payload, model=self.model)
        request.app.state.usage_gate_enforced, request.app.state.usage_gate = True, self.gate
        response = await orchestration_routes.api_orchestration(request)
        if not hasattr(response, "body_iterator"):
            return response.status_code, [_whole(response.status_code, json.loads(response.body))]
        chunks = [chunk if isinstance(chunk, str) else chunk.decode() async for chunk in response.body_iterator]
        if chunks[0].startswith("event:"):
            return 200, _sse("".join(chunks))
        found = []
        for value in map(json.loads, chunks):
            kind = value.pop("type")
            if kind == "delta":
                value = {"delta": value["text"]}
            elif kind == "error":
                value["error"] = {"code": value.pop("code")}
            elif kind == "progress":
                value["type"] = "progress"
            found.append((kind, value))
        return 200, found

    async def send_to_pc(self, run_id=RUN):
        await self.store.create_oracle_mesh_dispatch(**{
            **_dispatch_arguments("call_list_" + "1" * 20, suffix="list", command="Get-ChildItem"),
            "user_id": OWNER, "run_id": run_id})

    async def finish_late(self, run_id=RUN, *, status="completed", content=LISTED):
        """PC의 확인된 결과가 도착한다. 답을 보낸 뒤에 와도 같은 곳에 남는다."""
        run = await self.store.get_claw_run(OWNER, run_id)
        self.db.execute("UPDATE oracle_mesh_dispatch SET state=? WHERE run_id=?", (
            "done" if status == "completed" else "failed", run_id))
        return await self.store.append_local_task_result(
            user_id=OWNER, run_id=run_id, summary="verified-" + status, content=content, status=status,
            message_id=result_message_id(
                conversation_id=run["conversation_id"], command_id="oracle_mesh_cmd_list",
                revision_ref="oracle_mesh_rev_list"))

    async def look_up(self, run_id=RUN):
        """화면이 실행 번호로 결과를 묻는다."""
        request = Request({
            "type": "http", "method": "GET", "path": "/", "headers": [], "app": self.chat_state(),
            "path_params": {"run_id": run_id}})
        response = await claw_routes.claw_pending_result(request)
        return json.loads(response.body).get("result", {})

    async def decide(self, outcome="approved"):
        request = orchestration_request(self.store, self.bridge, {
            "continuationRef": PAUSE["continuation_ref"], "pauseId": "pause_1", "outcome": outcome,
            "requiresTrustedDecision": True})
        response = await orchestration_routes.api_orchestration_resume(request)
        return response.status_code, json.loads(response.body)

    async def withdraw(self):
        request = orchestration_request(
            self.store, self.bridge, {"continuationRef": PAUSE["continuation_ref"]})
        response = await orchestration_routes.api_orchestration_cancel(request)
        return response.status_code, json.loads(response.body)

    def sent_commands(self):
        return self.db.execute("SELECT COUNT(*) AS n FROM oracle_mesh_dispatch").fetchone()["n"]

    def saved(self):
        return saved_turns(self.db)

    def runs(self):
        return [(row["action"], row["status"]) for row in self.db.execute(
            "SELECT action, status FROM claw_run_history ORDER BY rowid")]


def _whole(status, value):
    return ("done" if status == 200 else "error"), value


def _sse(text):
    found = []
    for frame in text.strip().split("\n\n"):
        rows = frame.split("\n")
        if rows[0].startswith("event: "):
            found.append((rows[0][7:], json.loads(next(row[6:] for row in rows if row.startswith("data: ")))))
    return found


def kinds(frames):
    return [value["kind"] for name, value in frames if name == "progress"]


__all__ = [
    "ASK", "HANG", "LISTED", "PAUSE", "PcLanes", "RUN", "event", "kinds", "tool_call",
]

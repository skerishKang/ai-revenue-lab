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
from app.orchestration_bridge import B62EngineOrchestrationBridge, B62OrchestrationResult

ASK = "내 PC 바탕화면 파일 목록 보여줘"
LISTED = "바탕화면 파일은 notes.txt 하나입니다."
RUN = "chat_pcq_" + "a" * 32
WORKSPACE = "ws-pc-lanes"
PAUSE = {"approval_pause": {"pause_id": "pause_1"}, "continuation_ref": "cont_12345678"}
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


class PcBridge(B62EngineOrchestrationBridge):
    """엔진 대역: ``script``대로 답하고, 멈춘 일은 처음 받은 대화로 이어 간다."""

    def __init__(self, script):
        super().__init__(client=object(), store=object())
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
        return SimpleNamespace(
            answer=answer, orchestration=orchestration, user_text=asked["user_text"],
            conversation_id=asked["conversation_id"], decision_status=None)

    async def resume(self, *, user_id, continuation_ref, pause_id, outcome, **_rest):
        asked = self.started[-1]
        assert (user_id, continuation_ref, pause_id) == (OWNER, PAUSE["continuation_ref"], "pause_1")
        return B62OrchestrationResult(
            {"events": [], "approval_pause": None, "continuation_ref": None},
            LISTED if outcome == "approved" else None, asked["user_text"], asked["conversation_id"],
            decision_status=outcome)


class PcLanes:
    def __init__(self, monkeypatch, *, script=(LISTED, {}), events=None, wait=None, sends=True, arrives=None):
        """``sends``면 PC로 명령이 나가고, ``arrives``면 엔진이 답하기 전에 결과가 확인된다."""
        self.store, self.db = open_store()
        self.bridge = PcBridge(script)
        self.gate = CountingGate()
        self.model = PcModel(*([events or (tool_call(),)] * 4))
        self.online = True
        self.reachable = True
        arrives = script == (LISTED, {}) if arrives is None else arrives

        async def before_answer(run_id):
            if sends:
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

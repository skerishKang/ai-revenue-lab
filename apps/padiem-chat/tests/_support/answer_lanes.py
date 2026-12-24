"""같은 질문을 답 만드는 길마다 보내고 남은 결과를 같은 칸으로 돌려준다. 모델은 모두 대역이다."""
from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

from kagent.p01_adapter import P01AdapterError, P01DispatchClass

from _support.claw_general_routing import _make_outcome
from _support.live_sse_relay import HEADERS as LIVE_HEADERS, _event, _streaming_adapter
from _support.turn_save import (
    OWNER, QUESTION, ScriptedBridge, ScriptedModel, body, chat_app, claw_body, claw_client,
    last_sse, open_store, orchestration_request, post, saved_turns, sign_in,
)
from app import (
    chat_continue_routes, chat_routes, claw_general_run_history, history_reference,
    native_calendar_adapter, orchestration_routes,
)
from app.b14_client import ChatRuntimeError, ChatStreamEvent
from app.calendar_store import D1CalendarStore
from app.d1_sqlite import SqliteD1
from app.history import D1HistoryStore
from padiem_ai_core.orchestration_events import OrchestrationEventKind

LANES = ("work", "chat", "completed", "continue", "claw")
HANDED = "orchestration_not_applicable"
FOOTER = "\n[턴상태: 완료]"
UNFINISHED = "\n[턴상태: 진행중]"
ANSWER = "끝까지 만든 답입니다"
PART = "먼저 받은 앞부분"
REFUSED = "refused"


class FailingStore(D1HistoryStore):
    """켜면 답을 넣거나 고치지 못하는 저장소. 남은 횟수만큼만 실패시킬 수도 있다."""

    failures = 0

    def _fail(self):
        if self.failures:
            self.failures -= 1
            raise RuntimeError("store is down")

    async def append_exchange(self, *args, **kwargs):
        self._fail()
        return await super().append_exchange(*args, **kwargs)

    async def _run(self, sql, *values):
        if self.failures > 1 and "UPDATE messages" in sql:
            raise RuntimeError("row is stuck")
        return await super()._run(sql, *values)


class LaneModel(ScriptedModel):
    """(글, 끝 이유)를 차례로 답하고, 무엇을 받았는지 기억한다. REFUSED 는 거절이다."""

    def __init__(self, turns):
        super().__init__(*turns)
        self.received: list[str] = []

    def _next(self, messages, options):
        self.calls += 1
        self.received.append(json.dumps(
            [messages, options.get("additional_system_context")], ensure_ascii=False))
        turn = self.turns.pop(0)
        if turn == REFUSED:
            raise ChatRuntimeError(502, "provider_error", "AI 연결에 실패했습니다.")
        return turn

    async def stream_text_auto(self, messages, **options):
        text, reason = self._next(messages, options)
        yield ChatStreamEvent(delta_content=text)
        if reason != "silent":
            yield ChatStreamEvent(done=True, finish_reason=reason)

    async def complete(self, messages, **options):
        return {"answer": self._next(messages, options)[0]}


class LaneAdapter:
    """Claw 길의 엔진 대역. 모델 대역과 같은 순서를 따른다."""

    def __init__(self, model):
        self.model = model
        self.adapter = _streaming_adapter()
        self.adapter.execute = AsyncMock(side_effect=self._execute)

    async def _execute(self, run, *, on_event, **options):
        await on_event(_event(1, OrchestrationEventKind.RUN_STARTED))
        try:
            text, _reason = self.model._next(repr(run), options)
        except ChatRuntimeError:
            raise P01AdapterError(
                "p01_engine_stream_failed", "internal", dispatch_class=P01DispatchClass.UNKNOWN,
            ) from None
        await on_event(_event(2, OrchestrationEventKind.RUN_COMPLETED))
        return _make_outcome(status="completed", answer=text)


class CountingGate:
    def __init__(self):
        self.calls = 0

    async def authorize(self, **_who):
        self.calls += 1
        return SimpleNamespace(allowed=True)


def prepare(monkeypatch) -> None:
    sign_in(monkeypatch)
    for module in (chat_continue_routes, claw_general_run_history, history_reference):
        monkeypatch.setattr(module, "auth_ready", lambda request: True)
        monkeypatch.setattr(module, "current_user_id", lambda request: OWNER)

    async def workspace(_request, _uid):
        return "ws_lanes"

    monkeypatch.setattr(native_calendar_adapter, "_require_owner", lambda request: OWNER)
    monkeypatch.setattr(native_calendar_adapter, "_resolve_memory_workspace", workspace)


class Lane:
    """한 길과 그 길이 쓰는 저장소·한도·달력."""

    def __init__(self, name: str, turns):
        self.name = name
        self.store, self.db = open_store(FailingStore)
        self.gate = CountingGate()
        self.model = LaneModel(turns)
        self.reply: dict = {}

    def _state(self, state) -> None:
        state.usage_gate_enforced, state.usage_gate = True, self.gate
        state.calendar_store = D1CalendarStore(SqliteD1(self.db))

    async def _post(self, path, payload):
        app = chat_app(self.store, self.model)
        self._state(app.state)
        _status, text = await post(app, path, payload)
        return last_sse(text)[1] if text.startswith("event:") else json.loads(text)

    async def _work(self, payload):
        """화면처럼 작업 길에 먼저 보내고, 넘기라는 답이면 채팅 길에 보낸다."""
        first = {key: value for key, value in payload.items() if key != "timezone"}
        request = orchestration_request(self.store, ScriptedBridge(), first, model=self.model)
        self._state(request.app.state)
        response = await orchestration_routes.api_orchestration(request)
        if hasattr(response, "body_iterator"):
            return [json.loads(chunk) async for chunk in response.body_iterator][-1]
        reply = json.loads(response.body)
        if (reply.get("error") or {}).get("code") == HANDED:
            return await self._post("/api/chat/stream", payload)
        return reply

    def _claw(self, payload):
        with claw_client(self.store, LaneAdapter(self.model).adapter) as client:
            self._state(client.app.state)
            response = client.post("/api/claw/general", json=payload, headers={
                **LIVE_HEADERS, "Origin": "https://chat.example.test"})
        if response.headers["content-type"].startswith("text/event-stream"):
            return last_sse(response.text)[1]
        return response.json()

    async def cut_first(self) -> None:
        """이어서 받을 일부 답을 만들어 둔다. 여기까지는 세지 않는다."""
        self.model.turns.insert(0, (PART, "length"))
        self.reply = await self._post("/api/chat/stream", body())
        self.model.calls = self.gate.calls = 0
        self.model.received.clear()

    async def send(self, text=QUESTION, **extra) -> dict:
        payload = body(text=text, **extra)
        if self.name == "work":
            self.reply = await self._work(payload)
        elif self.name == "continue":
            known = self.db.execute("SELECT id FROM conversations").fetchone()["id"]
            self.reply = await self._post("/api/chat/continue", {"conversation_id": known})
        else:
            path = {"chat": "/api/chat/stream", "completed": "/api/chat"}[self.name]
            self.reply = await self._post(path, payload)
        return self.reply

    def send_claw(self, text=QUESTION, **extra) -> dict:
        payload = {**claw_body(), "messages": [{"role": "user", "content": text}], **extra}
        self.reply = self._claw(payload)
        return self.reply

    async def remember(self, answer: str) -> str:
        """이미 끝난 대화 하나를 만들고 그 번호를 돌려준다."""
        return await self.store.append_exchange(
            OWNER, None, "예전 질문", answer, product_scope="b62-chat")

    def model_saw(self, text: str) -> bool:
        return bool(self.model.received) and text in self.model.received[-1]

    def result(self) -> dict:
        """길마다 견줄 칸."""
        turns = saved_turns(self.db)
        named = self.reply.get("conversation_id")
        known = [row["id"] for row in self.db.execute("SELECT id FROM conversations")]
        return {
            "saved": [f"{role}:{status}" for turn in turns for role, _text, status in turn],
            "conversations": len(turns),
            "footer_saved": any("턴상태" in text for turn in turns for _role, text, _status in turn),
            "counted": self.gate.calls,
            "model_calls": self.model.calls,
            "runs": self.db.execute("SELECT COUNT(*) AS n FROM claw_run_history").fetchone()["n"],
            "answered": "error" not in self.reply and self.reply.get("type") != "error",
            "names_conversation": named in known if named else False,
            "marked_cut": self.reply.get("answer_incomplete") is True,
            "can_continue": self.reply.get("continuable") is True,
            "save_notice": bool(self.reply.get("save_notice")),
        }


__all__ = [
    "ANSWER", "FOOTER", "LANES", "Lane", "PART", "REFUSED", "UNFINISHED", "chat_routes", "prepare",
]

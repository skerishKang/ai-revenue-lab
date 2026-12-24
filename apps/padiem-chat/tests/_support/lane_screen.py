"""화면처럼 작업 길에 먼저 보내고 넘기라는 답이면 채팅 길에 보내는 시험 도구."""
from __future__ import annotations

import json
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from _support.turn_save import (
    ANSWER, OWNER, ScriptedBridge, ScriptedModel, chat_app, last_sse, open_store,
    orchestration_request, post, sign_in,
)
from app import (
    chat_connector_tools, claw_general_run_history, native_calendar_adapter, native_calendar_turn,
    native_calendar_when, orchestration_routes,
)
from app import history_reference as history_reference_module
from app.calendar_store import D1CalendarStore
from app.d1_sqlite import SqliteD1

HANDED = "orchestration_not_applicable"


class CountingGate:
    """이용 한도를 센 횟수만 기억한다."""

    def __init__(self):
        self.calls = 0

    async def authorize(self, **_who):
        self.calls += 1
        return SimpleNamespace(allowed=True)


class Screen:
    """화면처럼 작업 길에 먼저 보내고, 넘기라는 답이면 같은 요청을 채팅 길에 보낸다."""

    def __init__(self):
        self.store, self.db = open_store()
        self.calendar = D1CalendarStore(SqliteD1(self.db))
        self.gate = CountingGate()
        self.model = ScriptedModel(*[(ANSWER, "done")] * 6)
        self.bridge = ScriptedBridge(*[(ANSWER, "done")] * 6)
        self.lanes: list[str] = []

    async def work(self, payload, *, ndjson=True, model=True):
        request = orchestration_request(
            self.store, self.bridge, payload, ndjson=ndjson, model=self.model if model else None)
        state = request.app.state
        state.calendar_store = self.calendar
        state.usage_gate_enforced, state.usage_gate = True, self.gate
        response = await orchestration_routes.api_orchestration(request)
        if not hasattr(response, "body_iterator"):
            return response.status_code, json.loads(response.body)
        frames = [json.loads(chunk) async for chunk in response.body_iterator]
        return response.status_code, frames[-1]

    async def chat(self, payload):
        app = chat_app(self.store, self.model)
        app.state.calendar_store = self.calendar
        app.state.usage_gate_enforced, app.state.usage_gate = True, self.gate
        return await post(app, "/api/chat/stream", payload)

    async def answer(self, lane, payload):
        """한 길로 물어 답 글만 돌려준다. 작업 길이 넘기면 화면처럼 채팅 길에서 받는다."""
        if lane == "completed":
            app = chat_app(self.store, self.model)
            app.state.calendar_store = self.calendar
            _status, text = await post(app, "/api/chat", payload)
            return json.loads(text)["answer"]
        if lane == "work":
            first = {key: value for key, value in payload.items() if key != "timezone"}
            status, reply = await self.work(first, ndjson=False)
            if status != 409:
                return reply["answer"]
        _status, text = await self.chat(payload)
        return "".join(
            json.loads(line[6:]).get("delta", "") for line in text.splitlines() if line.startswith("data: "))

    async def send(self, payload):
        # 화면은 시간대를 채팅 길에만 싣는다(static/chat-transport.js).
        first = {key: value for key, value in payload.items() if key != "timezone"}
        status, reply = await self.work(first)
        if (reply.get("error") or {}).get("code") != HANDED:
            self.lanes.append("work")
            return reply
        assert status == 409
        assert (self.model.calls, self.bridge.calls) == (0, 0) or self.lanes
        self.lanes.append("chat")
        status, text = await self.chat(payload)
        return last_sse(text)[1] if text.startswith("event:") else json.loads(text)

    def appointments(self):
        return [row["title"] for row in self.db.execute("SELECT title FROM padiem_calendar_appointment")]


def open_screen(monkeypatch) -> Screen:
    sign_in(monkeypatch)

    async def workspace(_request, _uid):
        return "ws_261224"

    monkeypatch.setattr(native_calendar_adapter, "_require_owner", lambda request: OWNER)
    monkeypatch.setattr(native_calendar_adapter, "_resolve_memory_workspace", workspace)
    for module in (history_reference_module, claw_general_run_history):
        monkeypatch.setattr(module, "auth_ready", lambda request: True)
        monkeypatch.setattr(module, "current_user_id", lambda request: OWNER)
    return Screen()


def talk(*lines):
    """회원과 답이 번갈아 한 말. 첫 줄은 회원이 한 말이다."""
    return [{"role": ("user", "assistant")[at % 2], "content": line} for at, line in enumerate(lines)]


def freeze(monkeypatch, moment: str) -> None:
    """회원이 어느 시간대에 있든 지구의 같은 순간으로 현재를 고정한다. ``moment``는 서울 시각이다."""
    fixed = datetime.fromisoformat(moment).replace(tzinfo=ZoneInfo("Asia/Seoul"))
    for module in (native_calendar_turn, native_calendar_when):
        monkeypatch.setattr(module, "now_in", lambda zone: fixed.astimezone(ZoneInfo(zone)))


def google_calendar(monkeypatch, *, connected: bool):
    async def decide(_request, *, uid):
        reason = chat_connector_tools.GRANT_REASON_GRANTED if connected else "not_connected"
        return SimpleNamespace(reason=reason, calendar=connected, drive=False, gmail=False, unchecked=()), 0.0, False

    monkeypatch.setattr(chat_connector_tools, "_bounded_grant_decision", decide)

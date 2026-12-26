"""모델 서버만 대역으로 두고 채팅 스트림 한 차례를 끝까지 돌린다. 모델 연결 코드, 저장소, 계수가 실제 것이다."""
from __future__ import annotations

import contextlib
import json
import logging
from unittest.mock import AsyncMock

import httpx

from _support.compare_usage import MeasuredUsage
from _support.pc_transport import _selected_stream_bridge
from _support.turn_save import body, chat_app, open_store, post, saved_turns, sign_in
from app import chat_routes, native_calendar_adapter
from app.b14_client import B14Client
from app.canonical_orchestration_bridge import CanonicalSubjectB62EngineOrchestrationBridge
from app.chat_pc_drive import pc_tools_for_turn
from app.chat_stream_timing import LOG
from app.config import Settings
from app.queue_store_proxy import QueueForwardingHistoryStore

ASK = "붙인 메모의 확인 낱말이 뭐야?"
WHOLE = "대화에서 붙여 넣으신 메모가 보이지 않습니다. 메모를 다시 붙여 주세요."
MORE = "\n[턴상태: 진행중] 다음: 메모를 받으면 확인 낱말을 찾기"
REFUSED, SILENT = "refused", "silent"  # 모델 서버가 거절한 차례, 글 없이 끝난 차례


class ModelServer:
    """차례마다 준비한 신호를 보낸다. 글은 조각, {"tool": 이름}은 도구 부르기, 끝은 None이면 끝 신호 없음."""

    def __init__(self, *rounds):
        self.rounds, self.asked = list(rounds), []

    async def __call__(self, request):
        sent = json.loads(request.content)
        self.asked.append(sent)
        parts = self.rounds.pop(0) if self.rounds else [REFUSED]
        if parts == [REFUSED]:
            return httpx.Response(503, json={"error": {"code": "upstream_unavailable", "message": "x"}})
        frames = b"".join(self._frame(part, bool(sent.get("tools"))) for part in parts)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=frames)

    @staticmethod
    def _frame(part, tools):
        if isinstance(part, dict) and "tool" in part:
            call = {"id": "call_1", "name": part["tool"], "arguments": json.dumps(part.get("arguments", {})), "index": 0}
            return ("event: tool_call\ndata: " + json.dumps(call) + "\n\n").encode()
        if isinstance(part, dict):
            reason = part["end"]
            return ("event: done\ndata: " + json.dumps({"finish_reason": reason}) + "\n\n").encode() if tools else b"data: [DONE]\n\n"
        chunk = {"id": "r", "object": "chat.completion.chunk", "model": "m", "choices": [
            {"index": 0, "delta": {"content": part}, "finish_reason": None}], "business14": {
                "request_id": "r", "route_mode": "auto", "selected_model": "m", "selected_route_id": "platform:m",
                "fallback_used": False, "attempt_count": 1}}
        return ("data: " + json.dumps(chunk, ensure_ascii=False) + "\n\n").encode()


STOP = {"end": "stop"}


class Turn:
    def __init__(self, monkeypatch, *rounds, tools=True):
        sign_in(monkeypatch)
        inner, self.db = open_store()
        self.store = QueueForwardingHistoryStore(inner, AsyncMock())
        self.server = ModelServer(*rounds)
        client = B14Client(Settings(runtime_mode="b14", b14_base_url="https://b14.internal"),
                           stream_transport=httpx.MockTransport(self.server), require_service_binding=True)
        self.app = chat_app(self.store, client)
        bridge = _selected_stream_bridge(monkeypatch, with_resolver=True)[0]
        assert isinstance(bridge, CanonicalSubjectB62EngineOrchestrationBridge)
        self.app.state.orchestration_bridge = bridge
        self.app.state.usage_gate_enforced = True
        self.app.state.usage_gate = self.gate = MeasuredUsage(self.db)
        self.lines: list[str] = []
        self.summaries: list[dict] = []

        async def offered(_request, *, user_text, **_named):
            return pc_tools_for_turn(user_text) if tools else ()

        monkeypatch.setattr(chat_routes, "_chat_pc_tools_for_turn", offered)
        from app import request_telemetry

        real = request_telemetry.emit_turn_summary
        monkeypatch.setattr(request_telemetry, "emit_turn_summary", lambda **named: (self.summaries.append(named), real(**named)))
        handler = logging.Handler()
        handler.emit = lambda record: self.lines.append(record.getMessage())
        monkeypatch.setattr(LOG, "handlers", [*LOG.handlers, handler])

    @property
    def chat(self):
        return self.app

    @contextlib.asynccontextmanager
    async def running(self):
        """화면 시험 도구가 부르는 자리. 이 도구에는 따로 띄울 것이 없다."""
        yield

    async def ask(self, text=ASK, conversation=None, **extra):
        status, raw = await post(self.app, "/api/chat/stream", body(conversation, text, **extra))
        assert status == 200, raw
        frames: list[tuple[str, dict]] = []
        for frame in raw.strip().split("\n\n"):
            rows = frame.split("\n")
            if rows[0].startswith("event: "):
                frames.append((rows[0][7:], json.loads(rows[1][6:])))
        return frames

    def saved(self):
        return saved_turns(self.db)

    def timing(self):
        line = next(line for line in reversed(self.lines) if line.startswith("chat_stream_ttfb"))
        return dict(item.split("=", 1) for item in line.split()[1:])


def shown(frames):
    return "".join(value["delta"] for name, value in frames if name == "delta")


__all__ = ["ASK", "MORE", "REFUSED", "STOP", "Turn", "WHOLE", "shown"]

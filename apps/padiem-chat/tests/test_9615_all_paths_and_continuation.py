"""#9615 3차: turn-status fields on every completion path.

Connector/PC lanes carry done-frame fields, PC-drive stored bodies drop the
footer. Route wiring is pinned by source assertions (the route body is a
large generator); the round consumer is exercised directly with fake streams.
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.b14_client import ChatRuntimeError
from app.harness_stream_round import consume_first_visible

ROOT = Path(__file__).resolve().parents[1]


def _evt(content="", thought=None, tool_call=None, done=False):
    return SimpleNamespace(
        delta_content=content,
        delta_thought=thought,
        tool_call=tool_call,
        done=done,
    )


class _FakeTiming:
    def __init__(self):
        self.marks: list[str] = []
        self.outcome = None

    def mark(self, name):
        self.marks.append(name)

    def set_outcome(self, name):
        self.outcome = name


class _FakeStream:
    def __init__(self, items):
        self._items = list(items)

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self._items:
            raise StopAsyncIteration
        item = self._items.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


async def _collect(stream, timing, held, marks):
    frames = []
    async for frame in consume_first_visible(stream, timing, held, marks):
        frames.append(frame)
    return frames


def _run(stream, timing=None, marks=None):
    timing = timing or _FakeTiming()
    held: dict = {}
    marks = marks if marks is not None else {"first_byte_marked": False}
    frames = asyncio.run(_collect(stream, timing, held, marks))
    return frames, held, timing, marks


def test_first_delta_after_thought_marks_first_token_once():
    stream = _FakeStream([_evt(thought="생각"), _evt(content="답변 시작")])
    frames, held, timing, marks = _run(stream)
    assert frames == [("thought", {"text": "생각"})]
    assert held["first_delta"] == "답변 시작"
    assert set(timing.marks) == {"first_token"}
    assert marks["first_byte_marked"] is True


def test_tool_call_after_thought_is_held_not_consumed_as_answer():
    tool = SimpleNamespace(name="pc_read")
    stream = _FakeStream([_evt(thought="도구 필요"), _evt(tool_call=tool)])
    frames, held, timing, _marks = _run(stream)
    assert frames == [("thought", {"text": "도구 필요"})]
    assert held["tool_call"] is tool
    assert "first_delta" not in held


def test_empty_stream_and_immediate_done_are_empty_outcomes():
    _f, held, timing, _m = _run(_FakeStream([]))
    assert held.get("empty") is True
    assert timing.outcome == "error"
    _f2, held2, _t2, _m2 = _run(_FakeStream([_evt(done=True)]))
    assert held2.get("empty") is True


def test_runtime_error_is_held_for_the_caller_failure_frame():
    exc = ChatRuntimeError(code="upstream_busy", user_message="지금은 바쁩니다", status_code=503)
    _f, held, timing, _m = _run(_FakeStream([exc]))
    assert held["error"] is exc
    assert timing.outcome == "error"


def test_generic_error_is_held_distinctly():
    _f, held, timing, _m = _run(_FakeStream([RuntimeError("boom")]))
    assert held.get("generic_error") is True
    assert timing.outcome == "error"


def test_route_pins_all_paths_fields_and_strip():
    routes = (ROOT / "app" / "chat_routes.py").read_text(encoding="utf-8")
    drive = (ROOT / "app" / "chat_pc_drive.py").read_text(encoding="utf-8")

    # 커넥터 스트림: done 필드 + 저장·투영 본문 벗기기
    assert 'done_payload: dict[str, Any] = {"done": True, **turn_status_fields(answer)}' in routes
    assert "stored_answer = strip_turn_status_footer(answer)" in routes
    # 벗긴 답을 공용 저장 규칙(다시 보낸 질문은 한 번만, 저장은 끝까지)으로 남긴다.
    assert "guard = guard or TurnSaveGuard(store, uid, conversation_id, latest_user)" in routes
    assert "await guard.success(stored_answer, retry=True)" in routes
    # PC 작업 구간: 벗긴 delta + done 필드
    tool_turn = (ROOT / "app" / "chat_pc_tool_turn.py").read_text(encoding="utf-8")
    assert 'yield "delta", {"delta": strip_turn_status_footer(value)}' in tool_turn
    assert "footer = turn_status_fields(value)" in tool_turn
    # PC 드라이브 저장 본문: _save_pair와 레인 답변이 같은 규칙으로 벗긴다
    assert "uid, conversation_id, user_text, strip_turn_status_footer(answer)," in drive
    assert "content = strip_turn_status_footer(content)" in drive

"""채팅 길에서 답이 끊기거나 실패해도 질문, 받은 글, 출처가 남는다.

보통 답의 출처와, 메일·드라이브·캘린더 도구로 만드는 답의 저장을 본다.
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from _support.turn_save import ANSWER, OWNER, PART, QUESTION, body, chat_app, last_sse, open_store, post, sign_in
from app import chat_continue_routes
from app.b14_client import ChatRuntimeError, ChatStreamEvent, ChatToolCall
from app.connector_tool_engine_client import ConnectorToolEngineError
from app.connector_turn_save import turn_sources
from app.evidence import Evidence

FOUND = Evidence(
    id="ev_1", title="대기질", url="https://air.example/seoul", snippet="요약",
    retrieved_at="2026-12-25T00:00:00Z", provider="test", source_type="search")
SOURCES = [{"url": FOUND.url, "title": FOUND.title, "retrieved_at": FOUND.retrieved_at}]
LEAVE = "leave"
SLOW = ChatRuntimeError(504, "upstream_timeout", "늦음")


def said(text):
    return ChatStreamEvent(delta_content=text)


def ended(reason="stop"):
    return ChatStreamEvent(done=True, finish_reason=reason)


class Model:
    """차례마다 준비한 사건을 흘린다. LEAVE에서 받는 쪽이 떠난다."""

    def __init__(self, *turns):
        self.turns, self.calls, self.reached = list(turns), 0, asyncio.Event()

    async def stream_text_auto(self, _messages, **_options):
        self.calls += 1
        for item in self.turns.pop(0):
            if item == LEAVE:
                self.reached.set()
                await asyncio.Event().wait()
            if isinstance(item, BaseException):
                raise item
            yield item


class Grounding:
    async def prepare(self, *_args, **_options):
        return SimpleNamespace(prepared=SimpleNamespace(context="웹 근거", evidence=[FOUND]), error=None)

    def decide(self, messages, *, skill, explicit_search=False, util_scope=None):
        from _support.grounding_decision import decide
        return decide(messages, explicit_search=explicit_search, util_scope=util_scope)

    def can_search(self, messages):
        return True


class Turn:
    """한 회원의 채팅 길 차례."""

    def __init__(self, monkeypatch, *turns, tool=None):
        sign_in(monkeypatch)
        monkeypatch.setattr(chat_continue_routes, "auth_ready", lambda _request: True)
        monkeypatch.setattr(chat_continue_routes, "current_user_id", lambda _request: OWNER)
        self.store, self.db = open_store()
        self.model = Model(*turns)
        self.app = chat_app(self.store, self.model)
        self.app.state.connector_tool_engine_client = SimpleNamespace(execute=tool)

    async def send(self, *, leaves=False, path="/api/chat/stream", payload=None):
        task = asyncio.ensure_future(post(self.app, path, payload or body()))
        if not leaves:
            return last_sse((await task)[1])
        await asyncio.wait_for(self.model.reached.wait(), timeout=10)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return None

    def rows(self):
        return [(row["role"], row["content"], row["status"]) for row in self._read()]

    def sources(self):
        """질문마다 답에 남은 출처."""
        return [json.loads(row["sources"]) if row["sources"] else None
                for row in self._read() if row["role"] == "assistant"]

    def _read(self):
        return self.db.execute("SELECT * FROM messages ORDER BY conversation_id, sequence_number").fetchall()


# ── 출처 ──────────────────────────────────────────────────────────────────


STOPS = {
    "finished": [ended()], "cut": [ended("length")], "left": [LEAVE], "stalled": [SLOW],
    "broke": [RuntimeError("raw text")], "no-end-mark": [],
}


@pytest.mark.parametrize("stop", STOPS)
def test_a_grounded_answer_keeps_its_sources_however_it_stops(monkeypatch, stop):
    turn = Turn(monkeypatch, [said(PART), *STOPS[stop]])
    turn.app.state.auto_grounding = Grounding()
    asyncio.run(turn.send(leaves=stop == "left"))
    assert turn.rows() == [
        ("user", QUESTION, "complete"), ("assistant", PART, "complete" if stop == "finished" else "partial")]
    assert turn.sources() == [SOURCES]


@pytest.mark.parametrize("stop", ["cut", "stalled"])
def test_finishing_a_stopped_answer_still_shows_its_sources(monkeypatch, stop):
    turn = Turn(monkeypatch, [said(PART), *STOPS[stop]], [said(" 나머지"), ended()])
    turn.app.state.auto_grounding = Grounding()

    async def scenario():
        _name, first = await turn.send()
        return await turn.send(path="/api/chat/continue", payload={"conversation_id": first["conversation_id"]})

    assert asyncio.run(scenario())[0] == "done"
    assert turn.rows()[-1] == ("assistant", PART + " 나머지", "complete")
    assert turn.sources() == [SOURCES]


def test_drive_material_takes_the_place_of_web_sources():
    drive = [{"title": "견적", "url": "https://drive.example/a", "retrieved_at": "2026-12-25T00:00:00Z"}]
    assert turn_sources((), ["web"]) == ["web"]
    assert turn_sources(drive, ["web"]) == [{**drive[0], "id": "drive-1", "source_type": "google_drive"}]


# ── 연결 앱 도구로 만드는 답 ─────────────────────────────────────────────


ASKED = [ChatStreamEvent(tool_call=ChatToolCall(id="call-1", name="drive_read", arguments={"query": "견적"}))]


async def found(**_asked):
    return {"status": "completed", "output": [{"name": "견적.pdf"}]}


async def refused(**_asked):
    raise ConnectorToolEngineError("connector_tool_unavailable", "연결 앱을 읽지 못했습니다.")


async def broken(**_asked):
    raise RuntimeError("raw text")


@pytest.mark.parametrize(("answer", "tool", "saved", "code"), [
    ([said(ANSWER), ended()], found, ("assistant", ANSWER, "complete"), None),
    ([said(PART), ended("length")], found, ("assistant", PART, "partial"), None),
    ([said(PART), LEAVE], found, ("assistant", PART, "partial"), None),
    ([said(PART), SLOW], found, ("assistant", PART, "partial"), "upstream_timeout"),
    ([said(PART)], found, ("assistant", PART, "partial"), "malformed_upstream"),
    ([ended()], found, ("assistant", None, "failed"), "empty_upstream_answer"),
    ([SLOW], found, ("assistant", None, "failed"), "upstream_timeout"),
    ([], refused, ("assistant", None, "failed"), "connector_tool_unavailable"),
    ([], broken, ("assistant", None, "failed"), "connector_tool_unavailable"),
], ids=["done", "cut", "left", "stalled", "no-end-mark", "empty", "late", "refused", "tool-broke"])
def test_a_connector_turn_is_kept_however_it_stops(monkeypatch, answer, tool, saved, code):
    turn = Turn(monkeypatch, ASKED, answer, tool=tool)
    turn.app.state.auto_grounding = Grounding()
    reply = asyncio.run(turn.send(leaves=LEAVE in answer))
    question, kept = turn.rows()
    assert question == ("user", QUESTION, "complete")
    assert (kept[0], kept[2]) == (saved[0], saved[2])
    if saved[1] is not None:
        assert kept[1] == saved[1]
    assert turn.sources() == [None]  # 도구로 만든 답에 웹 출처를 붙이지 않는다
    if reply is None:
        return
    name, value = reply
    assert name == ("error" if code else "done")
    assert value["conversation_id"] == turn.db.execute("SELECT id FROM conversations").fetchone()["id"]
    assert (value.get("error") or {}).get("code") == code
    assert (value.get("answer_incomplete") is True) is (saved[2] == "partial" and code != "upstream_timeout")
    assert "raw text" not in json.dumps(value)


def test_leaving_while_the_tool_reads_keeps_the_question(monkeypatch):
    async def stuck(**_asked):
        turn.model.reached.set()
        await asyncio.Event().wait()

    turn = Turn(monkeypatch, ASKED, tool=stuck)
    asyncio.run(turn.send(leaves=True))
    assert [(role, status) for role, _text, status in turn.rows()] == [("user", "complete"), ("assistant", "failed")]


def test_text_sent_before_the_tool_is_not_added_to_the_saved_answer(monkeypatch):
    turn = Turn(monkeypatch, [said("찾아볼게요. "), *ASKED], [said(ANSWER), ended()], tool=found)
    asyncio.run(turn.send())
    assert turn.rows()[-1] == ("assistant", ANSWER, "complete")


def test_asking_again_after_a_failed_tool_keeps_the_question_once(monkeypatch):
    turn = Turn(monkeypatch, ASKED, ASKED, [said(ANSWER), ended()], tool=refused)

    async def scenario():
        _name, first = await turn.send()
        turn.app.state.connector_tool_engine_client = SimpleNamespace(execute=found)
        await turn.send(payload=body(first["conversation_id"]))

    asyncio.run(scenario())
    assert turn.rows() == [("user", QUESTION, "complete"), ("assistant", ANSWER, "complete")]


def test_a_turn_waiting_for_approval_is_not_kept_as_a_failure(monkeypatch):
    from app import connector_tool_continuation

    async def paused(**_asked):
        return {"status": "paused"}

    async def persist(*_args, **_options):
        return {"approval_pause": {"continuation_id": "pause_1"}}

    monkeypatch.setattr(connector_tool_continuation, "pause_connector_tool_turn", persist)
    turn = Turn(monkeypatch, ASKED, tool=paused)
    assert asyncio.run(turn.send())[0] == "orchestration_pause"
    assert turn.rows() == []

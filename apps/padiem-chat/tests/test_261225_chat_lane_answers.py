"""채팅 길의 답에 대한 약속: 출처, 생각 요약, 오류, 한 모델, 시간 한도.

작업 길 시험에만 있던 약속이다. 모두 ``/api/chat/stream``에 물어 본다. 시간 한도는 대역이 아니라
실제 모델 연결 코드와 짧은 한도로 본다.
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from _support.pc_tool_lanes import ASK, LISTED, PcLanes, RUN, event as pc_event, tool_call
from _support.turn_save import ANSWER, OWNER, PART, QUESTION, body, chat_app, open_store, post, saved_turns, sign_in
from app import chat_continue_routes, chat_pc_drive, chat_routes
from app.app_factory import create_app
from app.b14_client import ChatRuntimeError, ChatStreamEvent
from app.central_model_final_dispatch_guard import FinalDispatchDenied
from app.chat_failed_turn import COPY_LATE, COPY_STALLED
from app.chat_pc_drive import ChatPCDriveError
from app.config import Settings
from app.d1_sqlite import SqliteD1
from app.evidence import Evidence
from app.history import D1HistoryStore
from app.model_policy import current_request_route_model

FOUND = Evidence(
    id="ev_1", title="대기질", url="https://air.example/seoul", snippet="요약",
    retrieved_at="2026-12-25T00:00:00Z", provider="private-provider", source_type="search")
SOURCES = [{"url": FOUND.url, "title": FOUND.title, "retrieved_at": FOUND.retrieved_at}]
RAW = "raw provider text"


def said(text):
    return ChatStreamEvent(delta_content=text)


def thought(text):
    return ChatStreamEvent(delta_thought=text)


def ended(reason="stop"):
    return ChatStreamEvent(done=True, finish_reason=reason)


class Model:
    """차례마다 준비한 사건을 흘리고, 어느 모델로 불렸는지 기억한다."""

    def __init__(self, *turns):
        self.turns, self.models = list(turns), []

    async def stream_text_auto(self, _messages, **_options):
        self.models.append(current_request_route_model())
        for item in self.turns.pop(0):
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


def frames(text):
    """[(신호 이름, 값)]"""
    return [(rows[0].removeprefix("event: "), json.loads(rows[1].removeprefix("data: ")))
            for rows in (frame.split("\n") for frame in text.strip().split("\n\n")) if rows[0].startswith("event: ")]


def shown(found):
    return "".join(value["delta"] for name, value in found if name == "delta")


@pytest.fixture
def ask(monkeypatch):
    """채팅 길에 한 번 묻고 (신호들, DB, 모델)을 돌려준다."""
    sign_in(monkeypatch)
    store, db = open_store()

    def send(*turns, grounded=False, **extra):
        model = Model(*turns)
        app = chat_app(store, model)
        if grounded:
            app.state.auto_grounding = Grounding()
        _status, text = asyncio.run(post(app, "/api/chat/stream", body(**extra)))
        return frames(text), db, model

    return send


# ── 출처 ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("reason", ["stop", "length"])
def test_the_sources_on_the_screen_are_the_ones_that_stay(ask, reason):
    found, db, _model = ask([said(ANSWER), ended(reason)], grounded=True)
    name, done = found[-1]
    assert (name, done["answer_status"], done["tool"]["id"]) == ("done", "answered_with_evidence", "web_search")
    assert [{key: item[key] for key in SOURCES[0]} for item in done["evidence"]] == SOURCES
    assert FOUND.provider not in json.dumps(done)
    row = db.execute("SELECT sources, status FROM messages WHERE role='assistant'").fetchone()
    assert (json.loads(row["sources"]), row["status"]) == (SOURCES, "complete" if reason == "stop" else "partial")


def test_an_answer_without_sources_stores_none(ask):
    found, db, _model = ask([said(ANSWER), ended()])
    assert "evidence" not in found[-1][1]
    assert db.execute("SELECT sources FROM messages WHERE role='assistant'").fetchone()["sources"] is None


def test_continuing_a_cut_answer_keeps_its_sources(ask, monkeypatch):
    found, db, _model = ask([said(PART), ended("length")], grounded=True)
    monkeypatch.setattr(chat_continue_routes, "auth_ready", lambda _request: True)
    monkeypatch.setattr(chat_continue_routes, "current_user_id", lambda _request: OWNER)
    store = D1HistoryStore(SqliteD1(db))
    asyncio.run(post(chat_app(store, Model([said(" 나머지"), ended()])), "/api/chat/continue",
                     {"conversation_id": found[-1][1]["conversation_id"]}))
    row = db.execute("SELECT content, sources, status FROM messages WHERE role='assistant'").fetchone()
    assert (row["content"], json.loads(row["sources"]), row["status"]) == (PART + " 나머지", SOURCES, "complete")


# ── 생각 요약 ─────────────────────────────────────────────────────────────


def test_thoughts_are_shown_apart_and_never_kept(ask):
    found, db, _model = ask([thought("먼저 "), thought("살펴보자"), said(ANSWER), ended()])
    assert [value["text"] for name, value in found if name == "thought"] == ["먼저 ", "살펴보자"]
    assert shown(found) == ANSWER
    assert "살펴보자" not in json.dumps(found[-1], ensure_ascii=False)
    assert saved_turns(db) == [[("user", QUESTION, "complete"), ("assistant", ANSWER, "complete")]]
    assert not [line for line in db.iterdump() if "살펴보자" in line]


@pytest.mark.parametrize("stop", [ended(), ChatRuntimeError(504, "upstream_timeout", "늦음")], ids=["empty", "late"])
def test_thoughts_alone_are_not_an_answer(ask, stop):
    found, db, model = ask([thought("생각만 함"), stop])
    assert [name for name, _value in found] == ["meta", "thought", "error"]
    ((question, answer),) = saved_turns(db)
    assert (question[1], answer[2], "생각만" in answer[1], len(model.models)) == (QUESTION, "failed", False, 1)


@pytest.mark.parametrize("together", [False, True], ids=["before", "same-event"])
def test_thoughts_before_a_pc_tool_are_shown_and_not_kept(monkeypatch, together):
    call = tool_call()
    if together:
        call.delta_thought = "PC를 보자"
    events = (call,) if together else (pc_event(delta_thought="PC를 보자"), call)
    lanes = PcLanes(monkeypatch, events=events)
    _status, found = asyncio.run(lanes.frames("chat", pc_run_id=RUN))
    names = [name for name, _value in found]
    assert names.index("thought") < names.index("progress") and shown(found) == LISTED
    assert lanes.saved() == [[("user", ASK, "complete"), ("assistant", LISTED, "complete")]]


# ── 오류 모양 ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize(("turn", "code", "message"), [
    ([ChatRuntimeError(503, "b14_stream_failed", "모델 응답을 받지 못했습니다.")],
     "b14_stream_failed", "모델 응답을 받지 못했습니다."),
    ([RuntimeError(RAW)], "upstream_route_error", "답변을 불러오지 못했습니다. 다시 시도해 주세요."),
    ([said(PART), RuntimeError(RAW)], "stream_error", "스트리밍 답변을 계속하지 못했습니다. 다시 시도해 주세요."),
], ids=["known", "unknown", "unknown-after-text"])
def test_an_error_tells_only_what_was_decided(ask, turn, code, message):
    found, db, _model = ask(turn)
    name, value = found[-1]
    assert (name, value["error"]) == ("error", {"code": code, "message": message})
    assert RAW not in json.dumps(found) and not [line for line in db.iterdump() if RAW in line]
    assert "done" not in [name for name, _value in found]


@pytest.mark.parametrize(("error", "code", "message"), [
    (ChatPCDriveError("pc_step_failed", "PC 작업을 이어 가지 못했습니다.", 503),
     "pc_step_failed", "PC 작업을 이어 가지 못했습니다."),
    (RuntimeError(RAW), "stream_error", "스트리밍 답변을 계속하지 못했습니다. 다시 시도해 주세요."),
], ids=["known", "unknown"])
def test_a_pc_tool_error_tells_only_what_was_decided(monkeypatch, error, code, message):
    lanes = PcLanes(monkeypatch)

    async def fails(*_args, **_options):
        raise error

    monkeypatch.setattr(chat_pc_drive, "execute_chat_pc_drive_lane", fails)
    _status, found = asyncio.run(lanes.frames("chat", pc_run_id=RUN))
    assert (found[-1][0], found[-1][1]["error"]["code"], found[-1][1]["error"]["message"]) == ("error", code, message)
    assert RAW not in json.dumps(found) and not [line for line in lanes.db.iterdump() if RAW in line]


# ── 한 모델 ───────────────────────────────────────────────────────────────


NEVER = [said("부르면 안 되는 두 번째 모델"), ended()]


@pytest.mark.parametrize("turn", [
    [ChatRuntimeError(502, "provider_server_error", "중단")],
    [thought("생각"), ChatRuntimeError(502, "provider_server_error", "중단")],
    [thought("생각"), ended()],
    [said(PART), ChatRuntimeError(502, "provider_server_error", "중단")],
    [FinalDispatchDenied("policy_revision_changed")],
], ids=["at-once", "after-thought", "empty", "after-text", "denied"])
def test_a_failed_answer_is_not_asked_of_another_model(ask, monkeypatch, turn):
    checked = []

    async def guard(_request, model_id, _store, _catalog):
        checked.append(model_id)

    monkeypatch.setattr(chat_routes, "create_guard_from_request", guard)
    found, _db, model = ask(turn, NEVER)
    assert found[-1][0] == "error" and NEVER[0].delta_content not in shown(found)
    assert (len(model.models), len(checked)) == (1, 1)


# ── 시간 한도 ─────────────────────────────────────────────────────────────


LIMIT = 1.0


def wire(text, finish=None):
    return b"data: " + json.dumps({
        "id": "s", "object": "chat.completion.chunk", "model": "test/model",
        "choices": [{"index": 0, "delta": {"content": text} if text else {}, "finish_reason": finish}],
        "business14": {"request_id": "b14_1", "route_mode": "manual", "selected_provider": "p",
                       "selected_model": "test/model", "fallback_used": False},
    }).encode() + b"\n\n"


class Slow(httpx.AsyncByteStream):
    """(기다릴 초, 보낼 조각)을 차례로 보낸다."""

    def __init__(self, *steps):
        self.steps = steps

    async def __aiter__(self):
        for wait, chunk in self.steps:
            await asyncio.sleep(wait)
            yield chunk


@pytest.mark.parametrize(("steps", "last", "answer"), [
    # 모두 더하면 한도를 넘지만 글이 계속 온다. 끊지 않는다.
    ([(0.45, wire("가")), (0.45, wire("나")), (0.45, wire("다", "stop")), (0, b"data: [DONE]\n\n")],
     "done", ("가나다", "complete")),
    ([(0, wire(PART)), (30, wire("늦은 글"))], "upstream_timeout", (PART, "partial")),
    ([(30, wire("늦은 글"))], "upstream_timeout", (COPY_LATE, "failed")),
], ids=["keeps-coming", "stops-coming", "never-comes"])
def test_only_silence_ends_an_answer(monkeypatch, steps, last, answer):
    sign_in(monkeypatch)
    store, db = open_store()
    app = create_app(
        Settings(runtime_mode="b14", b14_base_url="https://b14.example", timeout_seconds=LIMIT),
        transport=httpx.MockTransport(lambda _request: httpx.Response(
            200, headers={"content-type": "text/event-stream"}, stream=Slow(*steps))))
    app.state.history_store, app.state.usage_gate_enforced = store, False
    _status, text = asyncio.run(asyncio.wait_for(post(app, "/api/chat/stream", body()), timeout=15))
    name, value = frames(text)[-1]
    assert (name if name == "done" else value["error"]["code"]) == last
    if answer[1] == "partial":
        assert value["error"]["message"] == COPY_STALLED
    assert saved_turns(db) == [[("user", QUESTION, "complete"), ("assistant", *answer)]]

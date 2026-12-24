"""끝이 잘린 답을 완성된 답으로 남기지 않고, 저장하지 못한 답은 그렇다고 알린다.

계약:

- 길이 한도로 잘렸거나 끝 신호 없이 멈춘 답은 일부 답으로 저장되고, 화면에는 이어서 받을 수
  있다는 표시가 간다. 저장하지 못했으면 이어서 받기를 권하지 않는다.
- 이어서 받은 답이 또 잘리면 늘어난 일부 답으로 남는다.
- 끝까지 온 답을 저장하지 못하면 답은 그대로 보이고 저장되지 않았다는 안내가 붙는다.
- 로그인 전이나 저장이 된 답에는 아무 표시도 붙지 않는다.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from _support.claw_general_routing import _make_adapter, _make_outcome
from _support.live_sse_relay import HEADERS as LIVE_HEADERS, _streaming_adapter
from _support.turn_save import (
    ANSWER, BrokenStore, PART, QUESTION, ScriptedBridge, ScriptedModel, body, chat_app,
    claw_body, claw_client, last_sse, open_store, orchestrate, post, saved_turns, sign_in,
)
from app import chat_continue_routes, chat_routes
from app.b14_client import ChatRuntimeError, ChatStreamEvent
from app.chat_failed_turn import SAVE_FAILED_NOTICE_TEXTS
from app.history import D1HistoryStore

NOT_SAVED = {
    "ko": "이 답은 저장되지 않았습니다. 복사해 두세요.",
    "en": "This answer was not saved. Please copy it.",
}
PARTIAL = [[("user", QUESTION, "complete"), ("assistant", PART, "partial")]]


class CutModel(ScriptedModel):
    """앞부분만 보내고 정한 모양으로 끝난다."""

    def __init__(self, *endings):
        super().__init__()
        self.endings = list(endings)

    async def stream_text_auto(self, messages, **_kwargs):
        self.calls += 1
        ending = self.endings.pop(0)
        yield ChatStreamEvent(delta_content=PART)
        if isinstance(ending, BaseException):
            raise ending
        if ending != "silent":
            yield ChatStreamEvent(done=True, finish_reason=ending)


class NoPartialStore(D1HistoryStore):
    """새 교환을 하나도 넣지 못하는 저장소."""

    async def append_exchange(self, *args, assistant_partial=False, **kwargs):
        raise RuntimeError("store is down")


def _no_end():
    return ChatRuntimeError(502, "malformed_upstream", "끝 표시가 없습니다.")


CUTS = {
    "length": lambda: "length", "max-tokens": lambda: "max_tokens",
    "silent": lambda: "silent", "no-end-mark": _no_end,
}


@pytest.fixture(autouse=True)
def _owner(monkeypatch):
    sign_in(monkeypatch)
    monkeypatch.setattr(chat_continue_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(
        chat_continue_routes, "current_user_id", lambda request: chat_routes.current_user_id(request))


async def _model_first(store, model, **options):
    return await orchestrate(store, ScriptedBridge(), body(), model=model, **options)


async def _model_first_json(store, model, **options):
    return await _model_first(store, model, ndjson=False, **options)


async def _chat_stream(store, model, headers=()):
    _status, text = await post(chat_app(store, model), "/api/chat/stream", body(), headers=headers)
    name, payload = last_sse(text)
    return {**payload, "frame": name}


STREAMS = {"model-first": _model_first, "model-first-json": _model_first_json, "chat": _chat_stream}


@pytest.mark.parametrize("cut", CUTS)
@pytest.mark.parametrize("lane", STREAMS)
def test_a_cut_answer_is_kept_as_partial_and_can_be_continued(lane, cut):
    store, db = open_store()
    model = CutModel(CUTS[cut]())
    reply = asyncio.run(STREAMS[lane](store, model))
    assert saved_turns(db) == PARTIAL
    assert reply["answer_incomplete"] is True
    assert reply["continuable"] is True
    assert reply["conversation_id"] == db.execute("SELECT id FROM conversations").fetchone()["id"]
    assert reply["turn_status"] == "incomplete"
    # 끝 신호가 없었으면 완료 신호를 보내지 않는다.
    if lane != "model-first-json":
        ended = cut in ("length", "max-tokens")
        assert reply.get("frame", reply.get("type")) == ("done" if ended else "error")
        assert reply.get("done", False) is ended
    assert model.calls == 1


@pytest.mark.parametrize("reason", [None, "stop"])
@pytest.mark.parametrize("lane", STREAMS)
def test_a_finished_answer_is_still_complete(lane, reason):
    store, db = open_store()
    reply = asyncio.run(STREAMS[lane](store, CutModel(reason)))
    assert saved_turns(db) == [[("user", QUESTION, "complete"), ("assistant", PART, "complete")]]
    assert "answer_incomplete" not in reply
    assert "save_notice" not in reply


@pytest.mark.parametrize("lane", STREAMS)
def test_a_cut_answer_that_was_not_saved_does_not_offer_to_continue(lane):
    store, db = open_store(NoPartialStore)
    reply = asyncio.run(STREAMS[lane](store, CutModel("length")))
    assert saved_turns(db) == []
    assert reply["answer_incomplete"] is True
    assert reply["continuable"] is False
    assert reply["save_notice"] == NOT_SAVED["ko"]


def test_a_guest_sees_the_cut_but_no_save_notice(monkeypatch):
    monkeypatch.setattr(chat_routes, "current_user_id", lambda request: None)
    store, db = open_store()
    reply = asyncio.run(_chat_stream(store, CutModel("length")))
    assert saved_turns(db) == []
    assert reply["answer_incomplete"] is True
    assert reply["continuable"] is False
    assert "save_notice" not in reply


@pytest.mark.parametrize(("ending", "status", "cut"), [("length", "partial", True), ("stop", "complete", False)])
def test_continuing_keeps_the_grown_text_and_tells_whether_it_ended(ending, status, cut):
    store, db = open_store()

    async def scenario():
        first = await _chat_stream(store, CutModel("length"))
        _status, text = await post(
            chat_app(store, CutModel(ending)), "/api/chat/continue",
            {"conversation_id": first["conversation_id"]})
        return last_sse(text)

    name, payload = asyncio.run(scenario())
    assert name == "done"
    assert saved_turns(db) == [[("user", QUESTION, "complete"), ("assistant", PART + PART, status)]]
    assert payload.get("answer_incomplete", False) is cut


# ── 저장하지 못한 답 ───────────────────────────────────────────────────────


async def _chat_completed(store, model, headers=()):
    _status, text = await post(chat_app(store, model), "/api/chat", body(), headers=headers)
    return json.loads(text)


@pytest.mark.parametrize("language", ["ko", "en"])
@pytest.mark.parametrize("send", [_chat_stream, _chat_completed, _model_first])
def test_an_answer_that_was_not_saved_says_so(send, language):
    store, db = open_store(BrokenStore)
    model = ScriptedModel((ANSWER, "done"))
    reply = asyncio.run(send(store, model, headers=[(b"accept-language", language.encode())]))
    assert reply["save_notice"] == NOT_SAVED[language] == SAVE_FAILED_NOTICE_TEXTS[language]
    assert "answer_incomplete" not in reply
    assert model.calls == 1
    assert saved_turns(db) == []


@pytest.mark.parametrize("send", [_chat_stream, _chat_completed])
def test_a_guest_answer_has_no_save_notice(send, monkeypatch):
    monkeypatch.setattr(chat_routes, "current_user_id", lambda request: None)
    store, _db = open_store(BrokenStore)
    assert "save_notice" not in asyncio.run(send(store, ScriptedModel((ANSWER, "done"))))


@pytest.mark.parametrize("language", ["ko", "en"])
@pytest.mark.parametrize("live", [True, False], ids=["live", "completed"])
def test_a_claw_answer_that_was_not_saved_says_so(live, language):
    store, _db = open_store(BrokenStore)
    adapter = _streaming_adapter() if live else _make_adapter(
        subject_lane=True, outcome=_make_outcome(answer="검증된 답변"))
    with claw_client(store, adapter) as client:
        response = client.post("/api/claw/general", json=claw_body(), headers={
            "Accept-Language": language, **(LIVE_HEADERS if live else {})})
    assert "검증된 답변" in response.text
    name, payload = last_sse(response.text)
    assert name == "done"
    assert payload["save_notice"] == NOT_SAVED[language]


@pytest.mark.parametrize("live", [True, False], ids=["live", "completed"])
def test_a_saved_claw_answer_has_no_notice(live):
    store, _db = open_store()
    adapter = _streaming_adapter() if live else _make_adapter(
        subject_lane=True, outcome=_make_outcome(answer="검증된 답변"))
    with claw_client(store, adapter) as client:
        response = client.post(
            "/api/claw/general", json=claw_body(), headers=LIVE_HEADERS if live else {})
    assert "save_notice" not in last_sse(response.text)[1]

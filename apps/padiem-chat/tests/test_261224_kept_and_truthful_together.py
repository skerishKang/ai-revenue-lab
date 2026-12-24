"""질문 남기기와 잘린 답·저장 실패 알리기가 한 턴에서 함께 일어나도 셋 다 지킨다.

- 다시 보낸 질문의 답이 잘리면 질문은 한 번만 남고, 실패한 자리가 일부 답이 되어 이어서 받을 수 있다.
- 잘린 답을 저장하지 못하면 저장 실패를 알리고 이어서 받기를 권하지 않는다.
- 잘린 답을 저장하는 순간 끊겨도 질문과 일부 답이 한 번 남는다.
- 공용 저장 규칙을 쓰는 모든 길에서, 저장하지 못한 답에는 안내가 붙는다.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from _support.claw_general_modules import patch_bound
from _support.claw_general_routing import _make_adapter, _make_outcome
from _support.live_sse_relay import HEADERS as LIVE_HEADERS, _streaming_adapter
from _support.turn_save import (
    ANSWER, BrokenStore, HeldStore, PART, QUESTION, ScriptedBridge, ScriptedModel, body, chat_app,
    claw_body, claw_client, last_sse, open_store, orchestrate, post, questions, saved_turns, sign_in,
)
from app import chat_continue_routes, chat_routes
from app.b14_client import ChatRuntimeError, ChatStreamEvent
from app.chat_failed_turn import COPY_GENERIC, SAVE_FAILED_NOTICE_TEXTS
from app.history import D1HistoryStore

REST = " 나머지입니다"
NOTICE = SAVE_FAILED_NOTICE_TEXTS["ko"]
PARTIAL = [[("user", QUESTION, "complete"), ("assistant", PART, "partial")]]
CUSTOM = {"custom": {"provider": "fake-provider", "model": "fake-model"}}
CUT = (PART, "length")
DONE = (ANSWER, "stop")


class EndingModel(ScriptedModel):
    """(글, 끝 이유) 또는 예외를 차례로 답한다. 끝 이유 silent 는 끝 신호 없이 멈춘다."""

    async def stream_text_auto(self, messages, **_kwargs):
        self.calls += 1
        turn = self.turns.pop(0)
        if isinstance(turn, BaseException):
            raise turn
        yield ChatStreamEvent(delta_content=turn[0])
        if turn[1] != "silent":
            yield ChatStreamEvent(done=True, finish_reason=turn[1])


class StuckRowStore(D1HistoryStore):
    """켜면 답 줄을 더는 고치지도 넣지도 못하는 저장소."""

    stuck = False

    async def _run(self, sql, *values):
        if self.stuck and "messages" in sql:
            raise RuntimeError("row is stuck")
        return await super()._run(sql, *values)

    async def append_exchange(self, *args, **kwargs):
        if self.stuck:
            raise RuntimeError("store is down")
        return await super().append_exchange(*args, **kwargs)


def _refused():
    return ChatRuntimeError(502, "provider_error", "AI 연결에 실패했습니다.")


@pytest.fixture(autouse=True)
def _owner(monkeypatch):
    sign_in(monkeypatch)
    monkeypatch.setattr(chat_continue_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(
        chat_continue_routes, "current_user_id", lambda request: chat_routes.current_user_id(request))


async def _model_first(store, model, conversation_id=None):
    return await orchestrate(store, ScriptedBridge(), body(conversation_id), model=model)


async def _model_first_json(store, model, conversation_id=None):
    return await orchestrate(
        store, ScriptedBridge(), body(conversation_id), model=model, ndjson=False)


async def _chat_stream(store, model, conversation_id=None):
    _status, text = await post(chat_app(store, model), "/api/chat/stream", body(conversation_id))
    return last_sse(text)[1]


async def _continue(store, model, conversation_id):
    _status, text = await post(
        chat_app(store, model), "/api/chat/continue", {"conversation_id": conversation_id})
    return last_sse(text)[1]


CUT_LANES = {"model-first": _model_first, "model-first-json": _model_first_json, "chat": _chat_stream}


@pytest.mark.parametrize("known", [True, False], ids=["told", "lost-reply"])
@pytest.mark.parametrize("ending", ["length", "silent"])
@pytest.mark.parametrize("lane", CUT_LANES)
def test_a_resent_question_cut_again_is_kept_once_and_can_be_finished(lane, ending, known):
    send = CUT_LANES[lane]
    store, db = open_store()

    async def scenario():
        first = await send(store, EndingModel(_refused()))
        assert saved_turns(db)[0][1] == ("assistant", COPY_GENERIC, "failed")
        cut = await send(
            store, EndingModel((PART, ending)), first["conversation_id"] if known else None)
        assert saved_turns(db) == PARTIAL
        assert (cut["answer_incomplete"], cut["continuable"]) == (True, True)
        assert cut["conversation_id"] == first["conversation_id"]
        return await _continue(store, EndingModel((REST, "stop")), cut["conversation_id"])

    finished = asyncio.run(scenario())
    assert finished["done"] is True and "answer_incomplete" not in finished
    assert saved_turns(db) == [[
        ("user", QUESTION, "complete"), ("assistant", PART + REST, "complete")]]


@pytest.mark.parametrize("lane", CUT_LANES)
def test_a_cut_question_sent_again_and_answered_is_kept_once(lane):
    send = CUT_LANES[lane]
    store, db = open_store()

    async def scenario():
        cut = await send(store, EndingModel(CUT))
        return await send(store, EndingModel(DONE), cut["conversation_id"])

    reply = asyncio.run(scenario())
    assert "answer_incomplete" not in reply
    assert saved_turns(db) == [[("user", QUESTION, "complete"), ("assistant", ANSWER, "complete")]]


@pytest.mark.parametrize("lane", CUT_LANES)
def test_a_cut_answer_that_cannot_replace_the_failed_one_says_so(lane):
    send = CUT_LANES[lane]
    store, db = open_store(StuckRowStore)

    async def scenario():
        first = await send(store, EndingModel(_refused()))
        store.stuck = True
        return await send(store, EndingModel(CUT), first["conversation_id"])

    reply = asyncio.run(scenario())
    assert questions(db) == [QUESTION]
    assert reply["answer_incomplete"] is True
    assert reply["continuable"] is False
    assert reply["save_notice"] == NOTICE


@pytest.mark.parametrize("resent", [False, True], ids=["first", "resent"])
@pytest.mark.parametrize("lane", CUT_LANES)
def test_leaving_while_a_cut_answer_is_being_saved_keeps_it_once(lane, resent):
    send = CUT_LANES[lane]
    store, db = open_store(HeldStore)
    store.held_text = PART

    async def scenario():
        known = None
        if resent:
            known = (await send(store, EndingModel(_refused())))["conversation_id"]
        store.saving, store.release = asyncio.Event(), asyncio.Event()
        task = asyncio.ensure_future(send(store, EndingModel(CUT), known))
        await asyncio.wait_for(store.saving.wait(), timeout=10)
        task.cancel()
        await asyncio.sleep(0.02)
        store.release.set()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert saved_turns(db) == PARTIAL


# ── 저장 실패 안내: 공용 저장 규칙을 쓰는 모든 길 ─────────────────────────


async def _engine_stream(store):
    return await orchestrate(store, ScriptedBridge((ANSWER, "done")), body())


async def _engine_json(store):
    return await orchestrate(store, ScriptedBridge((ANSWER, "done")), body(), ndjson=False)


async def _work_stream(store):
    return await _model_first(store, EndingModel(DONE))


async def _work_json(store):
    return await _model_first_json(store, EndingModel(DONE))


async def _stream(store):
    return await _chat_stream(store, EndingModel(DONE))


async def _completed(store, **extra):
    _status, text = await post(
        chat_app(store, ScriptedModel((ANSWER, "done"))), "/api/chat", body(**extra))
    return json.loads(text)


async def _own_key(store):
    return await _completed(store, **CUSTOM)


async def _own_key_stream(store):
    _status, text = await post(
        chat_app(store, ScriptedModel()), "/api/chat/stream", body(**CUSTOM))
    return last_sse(text)[1]


SAVING_LANES = {
    "engine-stream": _engine_stream, "engine-json": _engine_json,
    "model-first": _work_stream, "model-first-json": _work_json,
    "chat-stream": _stream, "chat-completed": _completed,
    "own-key": _own_key, "own-key-stream": _own_key_stream,
}


@pytest.fixture
def own_key(monkeypatch):
    async def complete(*_args, **_kwargs):
        return {"answer": ANSWER}

    monkeypatch.setattr(chat_routes, "_complete_custom_chat", complete)
    patch_bound(monkeypatch, "complete_request_custom", complete)


@pytest.mark.parametrize("lane", SAVING_LANES)
def test_every_lane_says_when_the_answer_was_not_saved(lane, own_key):
    broken, _db = open_store(BrokenStore)
    assert asyncio.run(SAVING_LANES[lane](broken))["save_notice"] == NOTICE
    store, db = open_store()
    assert "save_notice" not in asyncio.run(SAVING_LANES[lane](store))
    assert saved_turns(db) == [[("user", QUESTION, "complete"), ("assistant", ANSWER, "complete")]]


@pytest.mark.parametrize("kind", ["live", "completed", "own-key"])
def test_every_claw_lane_says_when_the_answer_was_not_saved(kind, own_key):
    for store_cls, expected in ((BrokenStore, NOTICE), (D1HistoryStore, None)):
        store, _db = open_store(store_cls)
        adapter = _streaming_adapter() if kind == "live" else _make_adapter(
            subject_lane=True, outcome=_make_outcome(answer=ANSWER))
        payload = claw_body()
        if kind == "own-key":
            payload = {"messages": payload["messages"], **CUSTOM}
        with claw_client(store, adapter) as client:
            response = client.post(
                "/api/claw/general", json=payload, headers=LIVE_HEADERS if kind == "live" else {})
        name, reply = last_sse(response.text)
        assert name == "done"
        assert reply.get("save_notice") == expected


def test_a_continued_answer_that_was_not_saved_says_so():
    store, db = open_store(StuckRowStore)

    async def scenario():
        cut = await _chat_stream(store, EndingModel(CUT))
        store.stuck = True
        return await _continue(store, EndingModel((REST, "stop")), cut["conversation_id"])

    assert asyncio.run(scenario())["save_notice"] == NOTICE
    assert saved_turns(db) == PARTIAL

"""첫 질문이 실패하거나 저장 순간에 끊겨도 질문과 만든 답이 남는지, 두 길에서 같이 본다.

계약(채팅 길 /api/chat·/api/chat/stream):

- 첫 질문이 실패하면 쓴 질문이 실패 표시와 함께 한 번 저장되고, 응답이 그 대화를 알려 준다.
- 같은 질문을 다시 보내 성공하면 실패한 자리가 답으로 바뀐다. 대화를 알려 받지 못했어도 같다.
- 답을 저장하는 순간 연결이 끊겨도 질문과 답이 한 번만 남는다.
- 이미 끝난 대화와 다른 질문에는 붙지 않는다.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from _support.turn_save import (
    ANSWER,
    HeldStore,
    OWNER,
    PART,
    QUESTION,
    ScriptedModel,
    body,
    chat_app,
    last_sse,
    open_store,
    post,
    questions,
    saved_turns,
    sign_in,
)
from app.b14_client import ChatRuntimeError
from app.chat_failed_turn import COPY_GENERIC
from app.history_constants import PRODUCT_SCOPE_CHAT

DONE = (ANSWER, "done")
KEPT = [[("user", QUESTION, "complete"), ("assistant", ANSWER, "complete")]]


@pytest.fixture(autouse=True)
def _owner(monkeypatch):
    sign_in(monkeypatch)


def _refused():
    return ChatRuntimeError(502, "provider_error", "AI 연결에 실패했습니다.")


async def _chat_stream(store, script, conversation_id=None):
    _status, text = await post(chat_app(store, ScriptedModel(script)), "/api/chat/stream", body(conversation_id))
    return last_sse(text)[1]


async def _chat_completed(store, script, conversation_id=None):
    _status, text = await post(chat_app(store, ScriptedModel(script)), "/api/chat", body(conversation_id))
    return json.loads(text)


LANES = {
    "chat-stream": _chat_stream,
    "chat-completed": _chat_completed,
}


@pytest.mark.parametrize("lane", LANES)
def test_failed_first_question_is_kept_and_the_reply_names_its_conversation(lane):
    send = LANES[lane]
    store, db = open_store()
    reply = asyncio.run(send(store, (_refused(),)))
    assert saved_turns(db) == [[
        ("user", QUESTION, "complete"), ("assistant", COPY_GENERIC, "failed")]]
    saved = db.execute("SELECT id FROM conversations").fetchone()["id"]
    assert reply["conversation_id"] == saved


@pytest.mark.parametrize("lane", LANES)
def test_a_request_refused_before_any_answer_makes_no_conversation(lane):
    send = LANES[lane]
    error = ChatRuntimeError(422, "tier_unavailable", "준비 중입니다.")
    store, db = open_store()
    reply = asyncio.run(send(store, (error,)))
    assert saved_turns(db) == []
    assert "conversation_id" not in reply


@pytest.mark.parametrize("known", [True, False], ids=["told", "lost-reply"])
@pytest.mark.parametrize("lane", LANES)
def test_sending_the_failed_question_again_keeps_it_once(lane, known):
    send = LANES[lane]
    store, db = open_store(queue_host=True)

    async def scenario():
        await send(store, (_refused(),))
        saved = db.execute("SELECT id FROM conversations").fetchone()["id"]
        return saved, await send(store, DONE, saved if known else None)

    saved, reply = asyncio.run(scenario())
    assert saved_turns(db) == KEPT
    assert reply["conversation_id"] == saved


@pytest.mark.parametrize("lane", LANES)
def test_failing_twice_keeps_the_question_once(lane):
    send = LANES[lane]
    store, db = open_store()

    async def scenario():
        await send(store, (_refused(),))
        await send(store, (_refused(),))

    asyncio.run(scenario())
    assert questions(db) == [QUESTION]


@pytest.mark.parametrize("lane", LANES)
def test_leaving_while_the_answer_is_being_saved_keeps_question_and_answer_once(lane):
    send = LANES[lane]
    store, db = open_store(HeldStore)

    async def scenario():
        store.saving, store.release = asyncio.Event(), asyncio.Event()
        task = asyncio.ensure_future(send(store, DONE))
        await asyncio.wait_for(store.saving.wait(), timeout=10)
        task.cancel()
        await asyncio.sleep(0.02)
        task.cancel()
        store.release.set()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert saved_turns(db) == KEPT


@pytest.mark.parametrize("lane", LANES)
def test_leaving_while_the_failure_is_being_saved_still_keeps_the_question(lane):
    send = LANES[lane]
    store, db = open_store(HeldStore)
    store.held_text = COPY_GENERIC

    async def scenario():
        store.saving, store.release = asyncio.Event(), asyncio.Event()
        task = asyncio.ensure_future(send(store, (_refused(),)))
        await asyncio.wait_for(store.saving.wait(), timeout=10)
        task.cancel()
        await asyncio.sleep(0.02)
        store.release.set()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert questions(db) == [QUESTION]


def test_leaving_a_completed_reply_before_the_answer_keeps_the_question():
    store, db = open_store()

    async def scenario():
        model = ScriptedModel(("hold",))
        task = asyncio.ensure_future(post(chat_app(store, model), "/api/chat", body()))
        while not model.calls:
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    (turn,) = saved_turns(db)
    assert turn[0] == ("user", QUESTION, "complete")
    assert turn[1][2] == "failed"


@pytest.mark.parametrize("lane", LANES)
def test_a_finished_or_different_question_is_never_replaced(lane):
    send = LANES[lane]
    store, db = open_store()

    async def scenario():
        await send(store, DONE)
        await send(store, DONE)

    asyncio.run(scenario())
    assert saved_turns(db) == KEPT * 2


def test_another_question_or_another_owner_does_not_take_the_failed_place():
    from app.chat_failed_turn import save_failed_exchange, save_success_exchange

    store, db = open_store()

    async def scenario():
        await save_failed_exchange(store, OWNER, None, QUESTION, COPY_GENERIC)
        await save_success_exchange(store, OWNER, None, "다른 질문", "다른 답")
        await save_failed_exchange(store, OWNER, None, QUESTION, COPY_GENERIC)
        await save_success_exchange(store, "usr_" + "9" * 32, None, QUESTION, "남의 답")

    asyncio.run(scenario())
    assert ("assistant", COPY_GENERIC, "failed") in [row for turn in saved_turns(db) for row in turn]
    owners = db.execute(
        "SELECT c.user_id FROM conversations c JOIN messages m ON m.conversation_id=c.id "
        "WHERE m.content='남의 답'").fetchall()
    assert [row["user_id"] for row in owners] == ["usr_" + "9" * 32]


def test_an_external_tool_record_saved_in_between_does_not_hide_the_failed_question():
    from app.chat_failed_turn import save_failed_exchange, save_success_exchange
    from app.history_conversation_page import TOOL_CONVERSATION_PREFIXES

    store, db = open_store()

    async def scenario():
        await save_failed_exchange(store, OWNER, None, QUESTION, COPY_GENERIC)
        await store.append_exchange(
            OWNER, None, TOOL_CONVERSATION_PREFIXES[0] + " 기록", "결과", product_scope=PRODUCT_SCOPE_CHAT)
        await save_success_exchange(store, OWNER, None, QUESTION, ANSWER)

    asyncio.run(scenario())
    assert questions(db).count(QUESTION) == 1


# ── Claw 길 ────────────────────────────────────────────────────────────────


def test_partial_text_received_before_a_failure_is_replaced_by_the_full_answer():
    store, db = open_store()

    async def scenario():
        first = await _chat_stream(store, (PART, _refused()))
        assert saved_turns(db)[0][1] == ("assistant", PART, "partial")
        await _chat_stream(store, DONE, first["conversation_id"])

    asyncio.run(scenario())
    assert saved_turns(db) == KEPT

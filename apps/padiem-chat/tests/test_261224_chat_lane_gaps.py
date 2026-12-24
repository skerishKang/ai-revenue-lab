"""채팅 길은 저장이 한 번 실패하면 한 번 더 저장하고, 이어서 받기는 결과를 있는 그대로 남긴다."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from _support.answer_lanes import FailingStore, Lane, PART, REFUSED, UNFINISHED, prepare
from _support.turn_save import ANSWER, OWNER, QUESTION, body, chat_app, last_sse, open_store, post, saved_turns
from app.history import HistoryForbidden
from app.history_constants import PRODUCT_SCOPE_CHAT

DONE = (ANSWER, "stop")
KEPT = [("user", QUESTION, "complete"), ("assistant", ANSWER, "complete")]
CREATE = "내일 오전 9시 치과 일정 등록해줘"


@pytest.fixture(autouse=True)
def _owner(monkeypatch):
    prepare(monkeypatch)


def counted(lane: Lane, sql_part: str, *, times: int, after: bool = False):
    """``sql_part``가 든 쓰기를 처음 ``times``번 실패시킨다. ``after``면 쓴 뒤에 오류를 낸다."""
    original, state = lane.store._run, {"left": times, "tried": 0}

    async def run(sql, *values):
        if sql_part not in sql:
            return await original(sql, *values)
        state["tried"] += 1
        if not state["left"]:
            return await original(sql, *values)
        state["left"] -= 1
        if after:
            await original(sql, *values)
        raise RuntimeError("write failed")

    lane.store._run = run
    return state


@pytest.mark.parametrize("known", [False, True], ids=["first-turn", "known-conversation"])
@pytest.mark.parametrize("after", [False, True], ids=["not-written", "written-then-error"])
def test_one_failed_write_keeps_the_answer_once(known, after):
    async def scenario():
        lane = Lane("chat", [DONE])
        cid = await lane.remember("예전 답") if known else None
        state = counted(lane, "INSERT INTO messages", times=1, after=after)
        reply = await lane.send(**({"conversation_id": cid} if known else {}))
        return lane, cid, reply, state

    lane, cid, reply, state = asyncio.run(scenario())
    (turn,) = saved_turns(lane.db)
    assert turn[-2:] == KEPT
    assert len(turn) == (4 if known else 2)
    assert reply["conversation_id"] == (cid or reply["conversation_id"])
    assert "save_notice" not in reply
    assert state["tried"] == (1 if after and known else 2)
    assert lane.db.execute("SELECT COUNT(*) AS n FROM conversations").fetchone()["n"] == 1


@pytest.mark.parametrize("times", [1, 2, 9])
def test_an_error_after_the_answer_landed_does_not_add_it_again(times):
    """답은 들어갔고 그 뒤 대화 시각을 고치다 실패했다. 다시 넣으면 답이 두 번 남는다."""
    lane = Lane("chat", [DONE])
    counted(lane, "UPDATE conversations SET updated_at", times=times)
    reply = asyncio.run(lane.send())
    assert saved_turns(lane.db) == [KEPT]
    assert "save_notice" not in reply and reply["conversation_id"]


def test_the_same_name_stops_a_second_copy_when_the_check_cannot_be_read():
    lane = Lane("chat", [DONE])

    async def scenario():
        cid = await lane.remember("예전 답")
        counted(lane, "INSERT INTO messages", times=1, after=True)
        original, blind = lane.store._first, {"left": 1}

        async def first(sql, *values):
            if "JOIN conversations c" in sql and blind["left"]:
                blind["left"] -= 1
                raise RuntimeError("read failed")
            return await original(sql, *values)

        lane.store._first = first
        return await lane.send(conversation_id=cid)

    reply = asyncio.run(scenario())
    (turn,) = saved_turns(lane.db)
    assert turn[2:] == KEPT
    assert "save_notice" not in reply


def test_a_question_asked_again_after_a_failure_still_keeps_one_turn():
    lane = Lane("chat", [REFUSED, DONE])

    async def scenario():
        first = await lane.send()
        counted(lane, "UPDATE conversations SET updated_at", times=1)
        await lane.send(conversation_id=first["conversation_id"])

    asyncio.run(scenario())
    assert saved_turns(lane.db) == [KEPT]


def test_a_store_that_stays_down_is_tried_twice_and_the_reader_is_told():
    lane = Lane("chat", [DONE])
    state = counted(lane, "INSERT INTO messages", times=99)
    reply = asyncio.run(lane.send())
    assert (state["tried"], saved_turns(lane.db)) == (2, [])
    assert reply["save_notice"]


def test_a_refused_owner_is_not_tried_again():
    calls = []

    class Refusing(FailingStore):
        async def append_exchange(self, *args, **kwargs):
            calls.append(kwargs)
            raise HistoryForbidden("not yours")

    store, db = open_store(Refusing)
    _status, text = asyncio.run(post(chat_app(store, Lane("chat", [DONE]).model), "/api/chat/stream", body()))
    assert last_sse(text)[1]["error"]["code"] == "conversation_not_found"
    assert (len(calls), saved_turns(db)) == (1, [])


def test_a_calendar_answer_is_also_saved_after_one_failure():
    lane = Lane("chat", [])
    lane.store.failures = 1
    reply = asyncio.run(lane.send(text=CREATE, timezone="Asia/Seoul", calendar_turn_id="turn-a"))
    (turn,) = saved_turns(lane.db)
    assert [role for role, _text, _status in turn] == ["user", "assistant"]
    assert "save_notice" not in reply
    assert lane.db.execute("SELECT COUNT(*) AS n FROM padiem_calendar_appointment").fetchone()["n"] == 1


# ── 이어서 받기 ───────────────────────────────────────────────────────────


def continued(*turns):
    lane = Lane("continue", list(turns))
    asyncio.run(lane.cut_first())
    asyncio.run(lane.send())
    return lane


def runs(lane):
    return [(row["title"], row["result_summary"]) for row in lane.db.execute(
        "SELECT title, result_summary FROM claw_run_history")]


def test_a_finished_continuation_is_recorded_once_with_the_whole_answer():
    assert runs(continued(DONE)) == [("Chat: " + QUESTION, PART + ANSWER)]


@pytest.mark.parametrize(("turn", "marked"), [(REFUSED, False), (("더", "silent"), True)])
def test_a_stopped_continuation_says_where_to_continue(turn, marked):
    lane = continued(turn)
    known = lane.db.execute("SELECT id FROM conversations").fetchone()["id"]
    assert lane.reply["error"]["code"]
    assert (lane.reply["conversation_id"], lane.reply["continuable"]) == (known, True)
    assert (lane.reply.get("answer_incomplete") is True) is marked
    assert saved_turns(lane.db)[0][1][2] == "partial"
    assert runs(lane) == []


def test_an_unfinished_continuation_stays_continuable_without_calling_again():
    lane = continued(("조금 더" + UNFINISHED, "stop"), DONE)
    assert lane.model.calls == 1
    assert saved_turns(lane.db) == [[("user", QUESTION, "complete"), ("assistant", PART + "조금 더", "partial")]]
    asyncio.run(lane.send())
    assert saved_turns(lane.db) == [[
        ("user", QUESTION, "complete"), ("assistant", PART + "조금 더" + ANSWER, "complete")]]


def test_a_refusal_before_the_answer_names_the_conversation():
    async def scenario():
        lane = Lane("continue", [])
        await lane.cut_first()

        async def full(**_who):
            return SimpleNamespace(
                allowed=False, code="limit", user_message="한도", status_code=429, retry_after_seconds=7)

        lane.gate.authorize = full
        app = chat_app(lane.store, lane.model)
        app.state.usage_gate_enforced, app.state.usage_gate = True, lane.gate
        known = lane.db.execute("SELECT id FROM conversations").fetchone()["id"]
        status, text = await post(app, "/api/chat/continue", {"conversation_id": known})
        return known, status, json.loads(text)

    known, status, reply = asyncio.run(scenario())
    assert (status, reply["conversation_id"], reply["continuable"]) == (429, known, True)
    assert reply["error"]


def test_a_finished_answer_is_not_continuable_and_a_foreign_one_is_not_named():
    async def scenario():
        lane = Lane("continue", [])
        mine = await lane.remember("끝난 답")
        other = await lane.store.append_exchange(
            "usr_" + "9" * 32, None, "남의 질문", "남의 답", product_scope=PRODUCT_SCOPE_CHAT)
        app = chat_app(lane.store, lane.model)
        return mine, [json.loads((await post(app, "/api/chat/continue", {"conversation_id": cid}))[1])
                      for cid in (mine, other)]

    mine, (finished, foreign) = asyncio.run(scenario())
    assert (finished["conversation_id"], finished["continuable"]) == (mine, False)
    assert "conversation_id" not in foreign and OWNER not in json.dumps(foreign)

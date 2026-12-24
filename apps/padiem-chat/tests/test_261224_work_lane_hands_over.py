"""작업 길이 처리하지 못하는 요청은 채팅 길로 넘어가고, 거기서 한 번만 처리된다.

- 달력에 넣거나 달력을 읽는 요청, 이전 대화 참고, 고른 스킬은 모델을 부르기 전에 넘긴다.
- 넘긴 요청은 이용 한도를 채팅 길에서 한 번만 센다.
- 같은 요청을 다시 보내도 일정은 한 번만 등록된다.
- PC 일, PC 세션 차례, 확인 답, 고르지 않은 스킬은 전처럼 작업 길이 맡는다.
- 답 끝의 상태 꼬리말은 작업 길에서도 떼고 저장한다.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from _support.lane_screen import HANDED, google_calendar, open_screen
from _support.turn_save import ANSWER, OWNER, QUESTION, body, saved_turns

CREATE = "내일 오전 9시 치과 일정 등록해줘"
READ = "내일 일정 보여줘"
ZONE = {"timezone": "Asia/Seoul"}
TURN = {"calendar_turn_id": "turn-261224-1"}
SKILL = {"account_skill": {"mode": "select", "skill_id": "skl_" + "a" * 32}}
FOOTER = "[턴상태: 완료]"
OTHER = "usr_" + "9" * 32


@pytest.fixture
def screen(monkeypatch):
    return open_screen(monkeypatch)


# ── 달력 ──────────────────────────────────────────────────────────────────


def test_a_calendar_request_is_registered_once_and_counted_once(screen):
    reply = asyncio.run(screen.send(body(text=CREATE, **ZONE, **TURN)))
    assert screen.lanes == ["chat"]
    assert screen.appointments() == ["치과"]
    assert screen.model.calls == screen.bridge.calls == 0
    assert screen.gate.calls == 1
    assert reply["done"] is True
    (turn,) = saved_turns(screen.db)
    assert turn[0] == ("user", CREATE, "complete")
    assert turn[1][1].startswith("일정을 등록했습니다: 치과 (")


@pytest.mark.parametrize("known", [False, True], ids=["reply-lost", "conversation-known"])
def test_sending_the_same_calendar_request_again_registers_it_once(screen, known):
    async def scenario():
        payload = body(text=CREATE, **ZONE, **TURN)
        first = await screen.send(payload)
        if known:
            payload = {**payload, "conversation_id": first["conversation_id"]}
        await screen.send(payload)

    asyncio.run(scenario())
    assert screen.lanes == ["chat", "chat"]
    assert screen.appointments() == ["치과"]


def test_a_new_calendar_turn_with_the_same_words_is_its_own_appointment(screen):
    async def scenario():
        await screen.send(body(text=CREATE, **ZONE, **TURN))
        await screen.send(body(text=CREATE, **ZONE, calendar_turn_id="turn-261224-2"))

    asyncio.run(scenario())
    assert len(screen.appointments()) == 2


@pytest.mark.parametrize("ndjson", [True, False], ids=["stream", "json"])
@pytest.mark.parametrize("model", [True, False], ids=["model-first", "engine"])
@pytest.mark.parametrize("text", [CREATE, READ, "이번 주 일정 알려줘"])
def test_every_work_lane_shape_hands_a_calendar_request_over_before_counting(screen, text, model, ndjson):
    status, reply = asyncio.run(screen.work(body(text=text), ndjson=ndjson, model=model))
    assert (status, reply["error"]["code"]) == (409, HANDED)
    assert screen.model.calls == screen.bridge.calls == screen.gate.calls == 0
    assert saved_turns(screen.db) == []


@pytest.mark.parametrize("text", [
    "회의록을 세 줄로 요약해 줘", "내일 서울 날씨 알려줘", "일정 관리 앱을 추천해 줘",
    "여행 일정 짜줘", "오늘 할 일 목록에 우유 추가해줘",
])
def test_ordinary_questions_stay_on_the_work_lane(screen, text):
    asyncio.run(screen.send(body(text=text, **ZONE, **TURN)))
    assert screen.lanes == ["work"]
    assert screen.gate.calls == 1


def test_a_connected_google_calendar_still_answers_its_own_read(screen, monkeypatch):
    google_calendar(monkeypatch, connected=True)
    asyncio.run(screen.send(body(text="내일 일정 뭐야", **ZONE, **TURN)))
    # 전과 같다: 연결 앱 도구가 있는 채팅 길로 가고, 달력 저장소가 대신 답하지 않는다.
    assert screen.lanes == ["chat"]
    assert screen.model.calls == 1


def test_naming_an_unconnected_google_calendar_still_gets_the_connection_guide(screen, monkeypatch):
    google_calendar(monkeypatch, connected=False)
    asyncio.run(screen.send(body(text="구글 캘린더에 내일 오전 9시 치과 일정 등록해줘", **ZONE, **TURN)))
    assert screen.lanes == ["work"]
    assert screen.appointments() == []
    assert screen.model.calls == 0


# ── 이전 대화 참고 ────────────────────────────────────────────────────────


async def _old_conversation(screen, owner=OWNER):
    return await screen.store.append_exchange(
        owner, None, "예전 질문", "예전 답", product_scope="b62-chat")


def test_a_chosen_old_conversation_reaches_the_model_once(screen):
    seen = []
    original = screen.model.stream_text_auto

    def record(messages, **options):
        seen.append(options.get("additional_system_context") or "")
        return original(messages, **options)

    screen.model.stream_text_auto = record

    async def scenario():
        old = await _old_conversation(screen)
        return await screen.send(body(history_reference=old))

    reply = asyncio.run(scenario())
    assert screen.lanes == ["chat"]
    assert reply["done"] is True
    assert "예전 답" in seen[0]
    assert screen.gate.calls == 1


@pytest.mark.parametrize(("kind", "status", "code"), [
    ("someone-else", 404, "history_reference_not_found"),
    ("deleted", 404, "history_reference_not_found"),
    ("current", 400, "history_reference_current_conversation"),
    ("malformed", 404, "history_reference_not_found"),
])
def test_an_old_conversation_that_may_not_be_used_is_refused(screen, kind, status, code):
    async def scenario():
        extra = {}
        if kind == "malformed":
            chosen = "not-a-conversation"
        else:
            chosen = await _old_conversation(screen, OTHER if kind == "someone-else" else OWNER)
        if kind == "deleted":
            screen.db.execute("UPDATE conversations SET deleted_at='2026-12-24T00:00:00Z'")
        if kind == "current":
            extra["conversation_id"] = chosen
        payload = body(history_reference=chosen, **extra)
        handed, _reply = await screen.work(payload)
        answered, text = await screen.chat(payload)
        return handed, answered, json.loads(text)

    handed, answered, reply = asyncio.run(scenario())
    assert handed == 409
    assert (answered, reply["error"]["code"]) == (status, code)
    assert screen.model.calls == screen.gate.calls == 0


# ── 고른 스킬 ─────────────────────────────────────────────────────────────


def test_a_chosen_skill_is_handed_over_before_counting(screen):
    status, reply = asyncio.run(screen.work(body(**SKILL)))
    assert (status, reply["error"]["code"]) == (409, HANDED)
    assert screen.model.calls == screen.gate.calls == 0


@pytest.mark.parametrize("extra", [{}, {"account_skill": {"mode": "off"}}], ids=["absent", "off"])
def test_a_turn_without_a_chosen_skill_stays_on_the_work_lane(screen, extra):
    asyncio.run(screen.send(body(**extra)))
    assert screen.lanes == ["work"]


# ── 작업 길에 남는 차례 ───────────────────────────────────────────────────


@pytest.mark.parametrize("text", ["네", "내 PC에서 `dir` 실행해줘"])
def test_a_confirmation_or_a_pc_command_keeps_its_lane_even_with_a_skill(screen, text):
    _status, reply = asyncio.run(screen.work(body(text=text, **SKILL)))
    assert (reply.get("error") or {}).get("code") != HANDED


@pytest.mark.parametrize("text", [
    "내 PC에 있는 오늘 일정 파일 보여줘", "오늘 일정 파일 찾아줘",
])
def test_pc_work_that_mentions_a_schedule_keeps_its_lane(screen, text):
    _status, reply = asyncio.run(screen.work(body(text=text)))
    assert (reply.get("error") or {}).get("code") != HANDED
    assert screen.appointments() == []


def test_a_reserved_pc_session_turn_is_never_handed_over(screen, monkeypatch):
    from app import chat_pc_session

    handled = []

    async def owner_turn(_request, *, user_text, **_rest):
        from starlette.responses import JSONResponse
        handled.append(user_text)
        return JSONResponse({"answer": "세션"})

    monkeypatch.setattr(chat_pc_session, "enabled", lambda request: True)
    monkeypatch.setattr(chat_pc_session, "reserves_turn", lambda request, text: True)
    monkeypatch.setattr(chat_pc_session, "reserved_turn_error", lambda *args, **kwargs: None)
    monkeypatch.setattr(chat_pc_session, "handle_owner_turn", owner_turn)
    asyncio.run(screen.work(body(text=CREATE, **SKILL)))
    assert handled == [CREATE]


# ── 상태 꼬리말 ───────────────────────────────────────────────────────────


@pytest.mark.parametrize("ndjson", [True, False], ids=["stream", "json"])
@pytest.mark.parametrize("model", [True, False], ids=["model-first", "engine"])
def test_the_status_footer_is_not_saved(screen, model, ndjson):
    answer = (ANSWER + "\n" + FOOTER, "done")
    screen.model.turns, screen.bridge.turns = [answer], [answer]
    _status, reply = asyncio.run(screen.work(body(), ndjson=ndjson, model=model))
    assert saved_turns(screen.db) == [[
        ("user", QUESTION, "complete"), ("assistant", ANSWER, "complete")]]
    if model or ndjson:
        assert reply["turn_status"] == "complete"
    previews = [row["result_summary"] for row in screen.db.execute(
        "SELECT result_summary FROM claw_run_history")]
    assert previews == [ANSWER]

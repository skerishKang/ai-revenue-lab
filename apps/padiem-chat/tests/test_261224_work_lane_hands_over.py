"""이전 화면의 시작 요청은 409로 넘기고, 채팅 길에서 한 번만 처리한다."""
from __future__ import annotations

import asyncio
import json

import pytest

from _support.lane_screen import HANDED, google_calendar, open_screen
from _support.pc_tool_lanes import PcLanes, RUN
from _support.turn_save import ANSWER, OWNER, QUESTION, body, saved_turns
from app.chat_pc_command import CONFIRM_DECISION, PENDING_DECISION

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
    assert screen.model.calls == len(screen.bridge.mock_calls) == 0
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
@pytest.mark.parametrize("text", [CREATE, READ, "이번 주 일정 알려줘"])
def test_every_work_lane_shape_hands_a_calendar_request_over_before_counting(screen, text, ndjson):
    status, reply = asyncio.run(screen.work(body(text=text), ndjson=ndjson))
    assert (status, reply["error"]["code"]) == (409, HANDED)
    assert screen.model.calls == len(screen.bridge.mock_calls) == screen.gate.calls == 0
    assert saved_turns(screen.db) == []


@pytest.mark.parametrize("text", [
    "회의록을 세 줄로 요약해 줘", "내일 서울 날씨 알려줘", "일정 관리 앱을 추천해 줘",
    "여행 일정 짜줘", "오늘 할 일 목록에 우유 추가해줘",
])
def test_ordinary_questions_are_counted_once_in_chat(screen, text):
    asyncio.run(screen.send(body(text=text, **ZONE, **TURN)))
    assert screen.lanes == ["chat"]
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
    assert screen.lanes == ["chat"]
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
    assert len(seen) == 1 and "예전 답" in seen[0]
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
def test_a_turn_without_a_chosen_skill_is_answered_in_chat(screen, extra):
    assert asyncio.run(screen.send(body(**extra)))["done"] is True
    assert screen.model.calls == screen.gate.calls == 1
    assert screen.lanes == ["chat"]


@pytest.mark.parametrize("text", ["내 PC에서 `dir` 실행해줘", "네"])
def test_pc_command_and_confirmation_take_priority_over_a_chosen_skill(monkeypatch, text):
    lanes = PcLanes(monkeypatch)

    async def scenario():
        extra = {}
        if text == "네":
            _, frames = await lanes.frames("chat", "문서 초안입니다.\n내 PC에서 `dir` 실행해줘")
            card = frames[-1][1]
            assert card["decision_status"] == CONFIRM_DECISION and not lanes.commands
            extra["conversation_id"] = card["conversation_id"]
        return await lanes.frames("handover", text, pc_run_id=RUN, **extra, **SKILL)

    status, frames = asyncio.run(scenario())
    assert (status, frames[-1][1]["decision_status"]) == (200, PENDING_DECISION)
    assert lanes.commands == ["dir"] and lanes.model.calls == 0


@pytest.mark.parametrize("text", [
    "내 PC에 있는 오늘 일정 파일 보여줘", "오늘 일정 파일 찾아줘",
])
def test_pc_work_that_mentions_a_schedule_keeps_its_lane(screen, text):
    reply = asyncio.run(screen.send(body(text=text)))
    assert reply["done"] is True
    assert screen.appointments() == []


# ── 상태 꼬리말 ───────────────────────────────────────────────────────────


def test_the_status_footer_is_not_saved(screen):
    screen.model.turns = [(ANSWER + "\n" + FOOTER, "done")]
    reply = asyncio.run(screen.send(body()))
    assert saved_turns(screen.db) == [[
        ("user", QUESTION, "complete"), ("assistant", ANSWER, "complete")]]
    assert reply["turn_status"] == "complete"
    previews = [row["result_summary"] for row in screen.db.execute(
        "SELECT result_summary FROM claw_run_history")]
    assert previews == [ANSWER]

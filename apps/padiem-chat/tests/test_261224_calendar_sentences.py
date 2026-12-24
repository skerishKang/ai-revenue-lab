"""달력이 맡을 말과 모델이 답할 말의 표. 작업·채팅·완성 답 길이 같은 판단을 쓴다.

- 자기 달력을 보자는 말과 일정을 등록하라는 말만 달력이 맡는다.
- 되묻기에 답하면 앞 요청과 합쳐 등록까지 되고, 다른 이야기를 하면 모델이 답한다.
- 같은 요청을 다시 보내도 일정은 한 번만 남는다.
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from _support.lane_screen import Screen, google_calendar, open_screen
from _support.turn_save import ANSWER, body, chat_app, post
from app.native_calendar_intent import ASK_DATE, ASK_RANGE, ASK_START, ASK_TITLE
from app.native_calendar_turn import calendar_turn

ZONE = {"timezone": "Asia/Seoul"}
EMPTY = "그 기간에 저장된 일정이 없습니다."
DENTIST = "내일 치과 일정 등록해줘"

READ = [
    "내일 일정 뭐야", "이번 주 일정 알려줘", "오늘 내 스케줄 보여줘", "다음 주 회의 일정 확인해줘",
    "내일 약속 있어?",
]
MODEL = [
    "다음 주 제주도 여행 일정 짜줘", "내일 서울 당일치기 일정 추천해줘", "다음 주 공부 일정 계획 세워줘",
    "오늘 프로야구 경기 일정 알려줘", "이번 주 국회 일정 알려줘", "내일 비행기 출발 일정 검색해줘",
    "오늘 회의 일정 안내 메일 써줘", "다음 주 월요일 오후 3시 회의 일정 안내문 써줘",
    "내일 오후 2시 회의 일정 변경 문자 써줘",
    "여행 일정 짜줘", "회의 일정 등록 안내 메일 써줘", "회원 등록 일정 알려줘",
]
ASK_BACK = {DENTIST: ASK_START, "일정 등록해줘": ASK_DATE, "금요일에 약속 잡아줘": ASK_START}
TABLE = [
    *((text, EMPTY) for text in READ), *((text, ANSWER) for text in MODEL), *ASK_BACK.items(),
]


@pytest.fixture
def screen(monkeypatch):
    return open_screen(monkeypatch)


def talk(*lines):
    """회원과 답이 번갈아 한 말. 첫 줄은 회원이 한 말이다."""
    return [{"role": ("user", "assistant")[at % 2], "content": line} for at, line in enumerate(lines)]


def judge(*lines):
    return calendar_turn(talk(*lines), timezone_name="Asia/Seoul")


async def answer_on(screen: Screen, lane: str, payload: dict) -> str:
    if lane == "completed":
        app = chat_app(screen.store, screen.model)
        app.state.calendar_store = screen.calendar
        _status, text = await post(app, "/api/chat", payload)
        return json.loads(text)["answer"]
    if lane == "chat":
        _status, text = await screen.chat(payload)
    else:
        first = {key: value for key, value in payload.items() if key != "timezone"}
        status, reply = await screen.work(first, ndjson=False)
        if status != 409:
            return reply["answer"]
        _status, text = await screen.chat(payload)
    return "".join(
        json.loads(line[6:]).get("delta", "") for line in text.splitlines() if line.startswith("data: "))


@pytest.mark.parametrize("lane", ["work", "chat", "completed"])
@pytest.mark.parametrize(("text", "expected"), TABLE)
def test_every_lane_gives_the_same_answer_to_a_sentence(screen, lane, text, expected):
    assert asyncio.run(answer_on(screen, lane, body(text=text, **ZONE))) == expected
    assert (screen.model.calls == 0) is (expected != ANSWER)
    assert screen.appointments() == []


@pytest.mark.parametrize(("text", "op"), [
    ("내일 일정", "read"), ("이번 주 일정이 어떻게 되나요?", "read"), ("오늘 일정 몇 개야?", "read"),
    ("구글 캘린더에서 이번 주 일정 찾아줘", "read"), ("일정 보여줘", "clarify"),
    ("약속이 뭐야?", "none"), ("내일 일정 삭제해줘", "none"), ("오늘 버그 잡아줘", "none"),
    ("회의록에 결론 추가해줘", "none"), ("여행 일정에 내일 맛집 추가해줘", "none"),
    ('"일정 등록해줘"를 영어로 번역해줘', "none"), ("앱에 일정 등록해줘 버튼 만들어줘", "none"),
    ("내일 오전 9시 약속을 잡아 주세요", "create_appointment"),
    ("내 캘린더에 내일 오후 2시 치과 추가해줘", "create_appointment"),
])
def test_sentences_near_the_line(text, op):
    assert judge(text).op == op


@pytest.mark.parametrize(("lines", "clock", "title"), [
    ((DENTIST, ASK_START, "오후 3시"), "15:00", "치과"),
    ((DENTIST, ASK_START, "오후 3시 30분이요"), "15:30", "치과"),
    ((DENTIST, ASK_START, "오후 3시 반에"), "15:30", "치과"),
    ((DENTIST, ASK_START, "오후 3시로 해줘"), "15:00", "치과"),
    (("내일 오후에 치과 일정 등록해줘", ASK_START, "3시"), "15:00", "치과"),
    ((DENTIST, ASK_START, "오후 세 시", ASK_START, "오후 3시"), "15:00", "치과"),
    (("일정 등록해줘", ASK_DATE, "내일", ASK_START, "오후 3시", ASK_TITLE, "치과"), "15:00", "치과"),
    (("일정 등록해줘", ASK_DATE, "내일 오후 3시", ASK_TITLE, "팀 회의로 해줘"), "15:00", "팀 회의"),
    (("일정 등록해줘", ASK_DATE, "내일 오후 3시에 치과"), "15:00", "치과"),
])
def test_an_answer_to_the_question_completes_the_request(lines, clock, title):
    turn = judge(*lines)
    assert turn.op == "create_appointment"
    assert (turn.plan["args"]["start_at"][11:16], turn.plan["args"]["title"]) == (clock, title)


def test_a_new_date_in_the_answer_replaces_the_first_one():
    day_after = (datetime.now(ZoneInfo("Asia/Seoul")) + timedelta(days=2)).date().isoformat()
    assert judge(DENTIST, ASK_START, "모레 오후 3시").plan["args"]["date"] == day_after


@pytest.mark.parametrize(("lines", "question"), [
    (("일정 등록해줘", ASK_DATE, "내일"), ASK_START),
    (("일정 등록해줘", ASK_DATE, "내일 오후 3시"), ASK_TITLE),
    ((DENTIST, ASK_START, "내일"), ASK_START), ((DENTIST, ASK_START, "오후 세 시"), ASK_START),
])
def test_only_what_is_still_missing_is_asked(lines, question):
    turn = judge(*lines)
    assert (turn.op, turn.plan["question"]) == ("clarify", question)


@pytest.mark.parametrize("lines", [
    (DENTIST, ASK_START, "오늘 날씨 어때?"), (DENTIST, ASK_START, "내일 오후 3시에 비 와?"),
    (DENTIST, ASK_START, "취소"), (DENTIST, ASK_START, "내일", ASK_START, "모레"),
    ("일정 등록해줘", ASK_DATE, "내일 오후 3시", ASK_TITLE, "고마워"),
    (DENTIST, ASK_START, "오늘 날씨 어때?", "맑습니다.", "오후 3시"),
    (DENTIST, "몇 시에 가시나요?", "오후 3시"), ("여행 일정 짜줘", ASK_RANGE, "이번 주"),
])
def test_the_calendar_lets_go_of_another_subject(lines):
    assert judge(*lines).op == "none"


def test_a_range_answer_reads_the_calendar():
    assert judge("일정 보여줘", ASK_RANGE, "이번 주").op == "read"


def tomorrow_text(clock: str) -> str:
    day = datetime.now(ZoneInfo("Asia/Seoul")) + timedelta(days=1)
    return f"{day.month}월 {day.day}일 {clock}"


@pytest.mark.parametrize("saved", [True, False], ids=["saved-conversation", "screen-history"])
@pytest.mark.parametrize("lane", ["work", "chat", "completed"])
def test_answering_and_sending_again_registers_one_appointment(screen, lane, saved):
    async def scenario():
        first = body(text=DENTIST, **ZONE, calendar_turn_id="turn-a")
        assert await answer_on(screen, lane, first) == ASK_START
        reply = {"messages": talk(DENTIST, ASK_START, "오후 3시"), **ZONE, "calendar_turn_id": "turn-b"}
        if saved:
            reply["conversation_id"] = screen.db.execute("SELECT id FROM conversations").fetchone()["id"]
        answer = await answer_on(screen, lane, reply)
        await answer_on(screen, lane, reply)
        return answer

    assert asyncio.run(scenario()) == f"일정을 등록했습니다: 치과 ({tomorrow_text('오후 3시')})"
    assert screen.appointments() == ["치과"]


def test_the_reply_lists_appointments_without_internal_words(screen):
    async def scenario():
        await answer_on(screen, "chat", body(
            text="내일 오전 9시 30분 회의 일정 등록해줘", **ZONE, calendar_turn_id="turn-a"))
        return await answer_on(screen, "chat", body(text="내일 일정 뭐야", **ZONE))

    assert asyncio.run(scenario()) == f"일정 1건입니다:\n- 회의 ({tomorrow_text('오전 9시 30분')})"


def test_a_connected_google_calendar_also_answers_after_the_range_question(screen, monkeypatch):
    google_calendar(monkeypatch, connected=True)
    payload = {"messages": talk("일정 보여줘", ASK_RANGE, "이번 주"), **ZONE}
    assert asyncio.run(answer_on(screen, "work", payload)) == ANSWER
    assert screen.model.calls == 1

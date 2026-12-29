"""달력이 맡을 말과 모델이 답할 말의 표. 채팅·완성 답 길이 같은 판단을 쓴다.

- 자기 달력을 보자는 말과 일정을 등록하라는 말만 달력이 맡는다.
- 되묻기에 답하면 앞 요청과 합쳐 등록까지 되고, 다른 이야기를 하면 모델이 답한다.
- 같은 요청을 다시 보내도 일정은 한 번만 남는다.
"""
from __future__ import annotations

import asyncio

import pytest

from _support.lane_screen import freeze, google_calendar, open_screen, talk
from _support.turn_save import ANSWER, body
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


@pytest.fixture(autouse=True)
def _thursday(monkeypatch):
    freeze(monkeypatch, "2026-12-24T14:00")


@pytest.fixture
def screen(monkeypatch):
    return open_screen(monkeypatch)


def judge(*lines):
    return calendar_turn(talk(*lines), timezone_name="Asia/Seoul", util_scope=None)


@pytest.mark.parametrize("lane", ["chat", "completed"])
@pytest.mark.parametrize(("text", "expected"), TABLE)
def test_every_lane_gives_the_same_answer_to_a_sentence(screen, lane, text, expected):
    assert asyncio.run(screen.answer(lane, body(text=text, **ZONE))) == expected
    assert (screen.model.calls == 0) is (expected != ANSWER)
    assert screen.appointments() == []


@pytest.mark.parametrize(("text", "op"), [
    ("내일 일정", "read"), ("이번 주 일정이 어떻게 되나요?", "read"), ("오늘 일정 몇 개야?", "read"),
    ("구글 캘린더에서 이번 주 일정 찾아줘", "read"), ("일정 보여줘", "clarify"),
    ("이번 주 회의 몇 개야", "none"), ("내일", "none"), ("오늘 뭐야?", "none"), ("다음 주 금요일", "none"),
    ("약속이 뭐야?", "none"), ("내일 일정 삭제해줘", "guide"), ("오늘 버그 잡아줘", "none"),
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
    ((DENTIST, ASK_START, "오후 세 시"), "15:00", "치과"),
    (("일정 등록해줘", ASK_DATE, "내일", ASK_START, "오후 3시", ASK_TITLE, "치과"), "15:00", "치과"),
    (("일정 등록해줘", ASK_DATE, "내일 오후 3시", ASK_TITLE, "팀 회의로 해줘"), "15:00", "팀 회의"),
    (("일정 등록해줘", ASK_DATE, "내일 오후 3시에 치과"), "15:00", "치과"),
])
def test_an_answer_to_the_question_completes_the_request(lines, clock, title):
    turn = judge(*lines)
    assert turn.op == "create_appointment"
    assert (turn.plan["args"]["start_at"][11:16], turn.plan["args"]["title"]) == (clock, title)


def test_a_new_date_in_the_answer_replaces_the_first_one():
    assert judge(DENTIST, ASK_START, "모레 오후 3시").plan["args"]["date"] == "2026-12-26"


@pytest.mark.parametrize(("lines", "question"), [
    (("일정 등록해줘", ASK_DATE, "내일"), ASK_START),
    (("일정 등록해줘", ASK_DATE, "내일 오후 3시"), ASK_TITLE),
    ((DENTIST, ASK_START, "내일"), ASK_START),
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


@pytest.mark.parametrize("saved", [True, False], ids=["saved-conversation", "screen-history"])
@pytest.mark.parametrize("lane", ["chat", "completed"])
def test_answering_and_sending_again_registers_one_appointment(screen, lane, saved):
    async def scenario():
        first = body(text=DENTIST, **ZONE, calendar_turn_id="turn-a")
        assert await screen.answer(lane, first) == ASK_START
        reply = {"messages": talk(DENTIST, ASK_START, "오후 3시"), **ZONE, "calendar_turn_id": "turn-b"}
        if saved:
            reply["conversation_id"] = screen.db.execute("SELECT id FROM conversations").fetchone()["id"]
        answer = await screen.answer(lane, reply)
        await screen.answer(lane, reply)
        return answer

    assert asyncio.run(scenario()) == "일정을 등록했습니다: 치과 (12월 25일 금요일 오후 3시)"
    assert screen.appointments() == ["치과"]


def test_the_reply_lists_appointments_without_internal_words(screen):
    async def scenario():
        await screen.answer("chat", body(
            text="내일 오전 9시 30분 회의 일정 등록해줘", **ZONE, calendar_turn_id="turn-a"))
        return await screen.answer("chat", body(text="내일 일정 뭐야", **ZONE))

    assert asyncio.run(scenario()) == "일정 1건입니다:\n- 회의 (12월 25일 금요일 오전 9시 30분)"


@pytest.mark.parametrize(("text", "start_at", "title"), [
    ("2027년 1월 12일 오전 10시에 답변서 마감이라고 내 캘린더에 넣어 줘", "2027-01-12T10:00", "답변서 마감"),
    ("내일 오후 3시 치과라고 캘린더에 등록해줘", "2026-12-25T15:00", "치과"),
    ("내일 오후 3시에 치과 내 캘린더에 넣어줘", "2026-12-25T15:00", "치과"),
    ("내일 오후 3시에 캘린더에 치과 넣어줘", "2026-12-25T15:00", "치과"),
    ("내일 오후 3시에 내 캘린더에 치과 넣어줘", "2026-12-25T15:00", "치과"),
])
def test_calendar_words_are_kept_out_of_the_title(text, start_at, title):
    turn = judge(text)
    assert (turn.op, turn.plan["args"]["title"], turn.plan["args"]["start_at"][:16]) == (
        "create_appointment", title, start_at)


@pytest.mark.parametrize("words", [
    "그날 오전 10시로 캘린더에 답변서 마감 넣어 줘",
    "오전 10시로 캘린더에 답변서 마감 넣어 줘",
])
def test_a_missing_date_is_asked_then_filled_with_the_earlier_clock_and_title(words):
    first = judge(words)
    assert (first.op, first.plan["question"]) == ("clarify", ASK_DATE)
    done = judge(words, ASK_DATE, "2027년 1월 12일")
    args = done.plan["args"]
    assert done.op == "create_appointment"
    assert (args["title"], args["date"], args["start_at"][11:16]) == ("답변서 마감", "2027-01-12", "10:00")


@pytest.mark.parametrize("text", [
    "이 표에 답변서 마감 넣어 줘",
    "캘린더에 일정 넣는 방법 알려줘",
    "캘린더에 넣을 만한 일정 추천해줘",
])
def test_calendar_leaves_these_to_the_model(text):
    assert judge(text).op == "none"


@pytest.mark.parametrize("lane", ["chat", "completed"])
def test_the_date_answer_registers_the_saved_clock_and_title(screen, lane):
    words = "그날 오전 10시로 캘린더에 답변서 마감 넣어 줘"

    async def scenario():
        assert await screen.answer(lane, body(text=words, **ZONE, calendar_turn_id="turn-a")) == ASK_DATE
        reply = {"messages": talk(words, ASK_DATE, "2027년 1월 12일"), **ZONE, "calendar_turn_id": "turn-b"}
        return await screen.answer(lane, reply)

    assert asyncio.run(scenario()) == "일정을 등록했습니다: 답변서 마감 (2027년 1월 12일 화요일 오전 10시)"
    assert screen.appointments() == ["답변서 마감"]


def test_a_connected_google_calendar_also_answers_after_the_range_question(screen, monkeypatch):
    google_calendar(monkeypatch, connected=True)
    payload = {"messages": talk("일정 보여줘", ASK_RANGE, "이번 주"), **ZONE}
    assert asyncio.run(screen.answer("chat", payload)) == ANSWER
    assert screen.model.calls == 1

"""말한 날짜와 시각이 회원의 시간대에서 어느 때로 풀리는지의 표. 현재 시각은 고정한다."""
from __future__ import annotations

import asyncio
from datetime import date, timedelta

import pytest

from _support.lane_screen import freeze, open_screen, talk
from _support.turn_save import ANSWER, body
from app import chat_routes
from app.native_calendar_intent import (
    ASK_DATE, ASK_HALF, ASK_MIDNIGHT, ASK_PAST, ASK_RANGE, ASK_START, ASK_TITLE, CHANGE_GUIDE, REGISTERED,
)
from app.native_calendar_turn import calendar_turn

THURSDAY = "2026-12-24T14:00"
LANES = ["work", "chat", "completed"]


@pytest.fixture
def screen(monkeypatch):
    return open_screen(monkeypatch)


def ask(*lines, zone="Asia/Seoul"):
    return calendar_turn(talk(*lines), timezone_name=zone, util_scope=None)


def start(words, zone="Asia/Seoul"):
    """"치과 일정 등록해줘"에 때를 붙여 물은 결과. 등록이면 시작 시각, 아니면 되물은 말."""
    turn = ask(f"{words} 치과 일정 등록해줘", zone=zone)
    if turn.op == "clarify":
        return turn.plan["question"]
    assert (turn.op, turn.plan["args"]["title"]) == ("create_appointment", "치과")
    assert turn.plan["args"]["date"] == turn.plan["args"]["start_at"][:10]
    return turn.plan["args"]["start_at"][:16]


# ── 날짜 ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(("now", "words", "expected"), [
    (THURSDAY, "다음 주 금요일 3시", "2027-01-01T15:00"),
    (THURSDAY, "이번 주 금요일 3시", "2026-12-25T15:00"),
    (THURSDAY, "이번 주 월요일 3시", ASK_PAST),
    (THURSDAY, "월요일 3시", "2026-12-28T15:00"),
    (THURSDAY, "목요일 3시", "2026-12-24T15:00"),
    (THURSDAY, "목요일 9시", "2026-12-31T09:00"),
    (THURSDAY, "12월 25일 3시", "2026-12-25T15:00"),
    (THURSDAY, "12월 20일 3시", "2027-12-20T15:00"),
    (THURSDAY, "12월 24일 9시", ASK_PAST),
    (THURSDAY, "2026년 12월 20일 3시", ASK_PAST),
    (THURSDAY, "12월 25일 금요일 3시", "2026-12-25T15:00"),
    (THURSDAY, "12월 25일 월요일 3시", ASK_DATE),
    (THURSDAY, "25일 3시", "2026-12-25T15:00"),
    (THURSDAY, "20일 3시", "2027-01-20T15:00"),
    (THURSDAY, "2월 30일 3시", ASK_DATE),
    (THURSDAY, "32일 3시", ASK_DATE),
    (THURSDAY, "글피 3시", "2026-12-27T15:00"),
    (THURSDAY, "내일모레 3시", "2026-12-26T15:00"),
    (THURSDAY, "이번 주말 3시", "2026-12-26T15:00"),
    (THURSDAY, "주말 3시", "2026-12-26T15:00"),
    ("2026-12-27T14:00", "주말 3시", "2027-01-02T15:00"),
    ("2026-12-27T14:00", "이번 주말 3시", ASK_PAST),
    (THURSDAY, "다음 달 3일 3시", "2027-01-03T15:00"),
    (THURSDAY, "다음 달 3시", ASK_DATE),
    (THURSDAY, "이번 주 3시", ASK_DATE),
    (THURSDAY, "다음 주 3시", ASK_DATE),
    (THURSDAY, "오늘 9시", ASK_PAST),
    (THURSDAY, "오늘 3시", "2026-12-24T15:00"),
    (THURSDAY, "매주 금요일 3시", ASK_DATE),
    (THURSDAY, "2주 뒤 금요일 3시", ASK_DATE),
    # 월말과 연말
    ("2026-12-31T14:00", "내일 3시", "2027-01-01T15:00"),
    ("2026-12-31T14:00", "다음 주 월요일 3시", "2027-01-04T15:00"),
    ("2026-12-31T14:00", "1일 3시", "2027-01-01T15:00"),
    ("2026-12-31T14:00", "다음 달 31일 3시", "2027-01-31T15:00"),
    ("2027-01-31T14:00", "내일 3시", "2027-02-01T15:00"),
    ("2027-01-31T20:00", "31일 9시", ASK_PAST),
    ("2027-01-31T14:00", "다음 달 31일 3시", ASK_DATE),
    ("2027-04-10T14:00", "31일 3시", "2027-05-31T15:00"),
    # 윤년
    ("2028-02-28T14:00", "내일 3시", "2028-02-29T15:00"),
    ("2028-02-10T14:00", "2월 29일 3시", "2028-02-29T15:00"),
    ("2027-02-10T14:00", "2월 29일 3시", ASK_DATE),
    ("2027-02-28T14:00", "내일 3시", "2027-03-01T15:00"),
    # 자정 앞뒤
    ("2026-12-24T23:59", "내일 9시", "2026-12-25T09:00"),
    ("2026-12-25T00:01", "내일 9시", "2026-12-26T09:00"),
    ("2026-12-25T00:01", "오늘 9시", "2026-12-25T09:00"),
])
def test_dates(monkeypatch, now, words, expected):
    freeze(monkeypatch, now)
    assert start(words) == expected


@pytest.mark.parametrize("today", range(7))
@pytest.mark.parametrize("named", range(7))
def test_every_weekday_from_every_day_of_the_week(monkeypatch, today, named):
    monday = date(2026, 12, 21)
    now = monday + timedelta(days=today)
    freeze(monkeypatch, f"{now}T12:30")
    name = "월화수목금토일"[named] + "요일"
    this_week, next_week = monday + timedelta(days=named), monday + timedelta(days=named + 7)
    # 말한 시각은 오후 3시라 오늘이 그 요일이면 아직 지나지 않았다.
    assert start(f"{name} 3시") == f"{this_week if named >= today else next_week}T15:00"
    assert start(f"{name} 9시") == f"{this_week if named > today else next_week}T09:00"
    assert start(f"다음 주 {name} 3시") == f"{next_week}T15:00"
    assert start(f"이번 주 {name} 3시") == (f"{this_week}T15:00" if named >= today else ASK_PAST)


@pytest.mark.parametrize(("zone", "tomorrow", "friday"), [
    # 서울 12월 25일 금요일 오전 8시는 뉴욕에서 아직 24일 목요일 오후 6시다.
    ("Asia/Seoul", "2026-12-26T09:00", "2026-12-25T09:00"),
    ("America/New_York", "2026-12-25T09:00", "2026-12-25T09:00"),
    ("Pacific/Kiritimati", "2026-12-26T09:00", "2027-01-01T09:00"),
])
def test_the_member_timezone_decides_what_today_is(monkeypatch, zone, tomorrow, friday):
    freeze(monkeypatch, "2026-12-25T08:00")
    assert start("내일 9시", zone) == tomorrow
    assert start("금요일 9시", zone) == friday
    turn = ask("내일 9시 치과 일정 등록해줘", zone=zone)
    assert turn.plan["args"]["timezone"] == zone
    assert turn.plan["args"]["start_at"].endswith({"Asia/Seoul": "+09:00", "America/New_York": "-05:00",
                                                    "Pacific/Kiritimati": "+14:00"}[zone])


# ── 시각 ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(("words", "expected"), [
    *((f"{hour}시", f"{hour % 12 + 12:02d}:00") for hour in (1, 2, 3, 4, 5, 6, 12)),
    *((f"{hour}시", f"{hour:02d}:00") for hour in (0, 9, 10, 11, 13, 18, 23)),
    ("7시", ASK_HALF), ("8시", ASK_HALF), ("오전 3시", "03:00"), ("오후 9시", "21:00"),
    ("새벽 5시", "05:00"), ("아침 8시", "08:00"), ("점심 12시", "12:00"), ("점심 1시", "13:00"),
    ("점심 11시 반", "11:30"), ("저녁 7시", "19:00"), ("밤 9시", "21:00"),
    ("밤 12시", ASK_MIDNIGHT), ("밤 1시", ASK_MIDNIGHT), ("자정", ASK_MIDNIGHT), ("24시", ASK_MIDNIGHT),
    ("정오", "12:00"), ("낮 12시", "12:00"), ("오후 세 시", "15:00"), ("세 시 반", "15:30"),
    ("오후세시", "15:00"), ("열 시", "10:00"), ("열한 시", "11:00"), ("열두 시", "12:00"),
    ("일곱 시", ASK_HALF), ("3시 30분", "15:30"), ("3:30", "15:30"), ("07:30", "07:30"),
    ("오후 15시", "15:00"), ("오전 15시", ASK_START), ("25시", ASK_START), ("3시 75분", ASK_START),
])
def test_clocks(monkeypatch, words, expected):
    freeze(monkeypatch, THURSDAY)
    found = start(f"내일 {words}")
    assert found == (expected if expected in {ASK_HALF, ASK_MIDNIGHT, ASK_START} else f"2026-12-25T{expected}")


@pytest.mark.parametrize(("lines", "moment", "title"), [
    (("내일 7시 치과 일정 등록해줘", ASK_HALF, "오후요"), "2026-12-25T19:00", "치과"),
    (("내일 7시 치과 일정 등록해줘", ASK_HALF, "아침"), "2026-12-25T07:00", "치과"),
    (("내일 저녁 약속 잡아줘", ASK_START, "7시"), "2026-12-25T19:00", "저녁 약속"),
    (("다음 주에 치과 일정 등록해줘", ASK_DATE, "금요일 3시"), "2027-01-01T15:00", "치과"),
    (("다음 달에 치과 일정 등록해줘", ASK_DATE, "3일 오후 2시"), "2027-01-03T14:00", "치과"),
    (("오늘 9시 치과 일정 등록해줘", ASK_PAST, "내일"), "2026-12-25T09:00", "치과"),
    (("오늘 오전 9시 치과 일정 등록해줘", ASK_PAST, "4시"), "2026-12-24T16:00", "치과"),
    (("내일 밤 12시 치과 일정 등록해줘", ASK_MIDNIGHT, "12월 26일 오전 0시"), "2026-12-26T00:00", "치과"),
    (("일정 등록해줘", ASK_DATE, "12월 25일", ASK_START, "오후 3시", ASK_TITLE, "저녁 식사"),
     "2026-12-25T15:00", "저녁 식사"),
    (("내일 오후 2시에 에어컨 수리 일정 등록해줘",), "2026-12-25T14:00", "에어컨 수리"),
    (("내일 3시 아침 회의 잡아줘",), "2026-12-25T15:00", "아침 회의"),
])
def test_answers_fill_only_what_was_missing(monkeypatch, lines, moment, title):
    freeze(monkeypatch, THURSDAY)
    args = ask(*lines).plan["args"]
    assert (args["start_at"][:16], args["title"]) == (moment, title)


# ── 조회 ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(("text", "days"), [
    ("이번 주 일정 알려줘", ("2026-12-21", "2026-12-27")), ("다음 주 일정 알려줘", ("2026-12-28", "2027-01-03")),
    ("다음 주 금요일 일정 뭐야", ("2027-01-01", "2027-01-01")), ("금요일 일정 뭐야", ("2026-12-25", "2026-12-25")),
    ("이번 주말 약속 있어?", ("2026-12-26", "2026-12-27")), ("글피 일정 알려줘", ("2026-12-27", "2026-12-27")),
    ("25일 일정 보여줘", ("2026-12-25", "2026-12-25")), ("다음 달 3일 일정 보여줘", ("2027-01-03", "2027-01-03")),
    ("어제 일정 보여줘", ("2026-12-23", "2026-12-23")), ("다음 달 일정 보여줘", None), ("2월 30일 일정 보여줘", None),
])
def test_reading_uses_the_same_dates(monkeypatch, text, days):
    freeze(monkeypatch, THURSDAY)
    turn = ask(text)
    if days is None:
        assert turn.plan["question"] == ASK_RANGE
    else:
        assert (turn.op, turn.plan["args"]["start_date"], turn.plan["args"]["end_date"]) == ("read", *days)


# ── 세 길 ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("lane", LANES)
@pytest.mark.parametrize(("now", "text", "answer"), [
    (THURSDAY, "내일 오후 세 시 치과 일정 등록해줘", REGISTERED + "치과 (12월 25일 금요일 오후 3시)"),
    (THURSDAY, "다음 주 금요일 3시 치과 일정 등록해줘", REGISTERED + "치과 (2027년 1월 1일 금요일 오후 3시)"),
    ("2026-12-31T14:00", "내일 낮 12시 치과 일정 등록해줘", REGISTERED + "치과 (2027년 1월 1일 금요일 오후 12시)"),
    (THURSDAY, "내일 0시 치과 일정 등록해줘", REGISTERED + "치과 (12월 25일 금요일 오전 0시)"),
    (THURSDAY, "오늘 9시 치과 일정 등록해줘", ASK_PAST),
    (THURSDAY, "내일 7시 치과 일정 등록해줘", ASK_HALF),
    (THURSDAY, "다음 주 치과 일정 등록해줘", ASK_DATE),
    (THURSDAY, "내일 일정 삭제해줘", CHANGE_GUIDE),
    (THURSDAY, "치과 일정 4시로 바꿔줘", CHANGE_GUIDE),
    (THURSDAY, "회의 일정 변경 문자 써줘", ANSWER),
])
def test_every_lane_says_the_same(screen, monkeypatch, lane, now, text, answer):
    freeze(monkeypatch, now)
    payload = body(text=text, timezone="Asia/Seoul", calendar_turn_id="turn-a")
    assert asyncio.run(screen.answer(lane, payload)) == answer
    assert screen.appointments() == (["치과"] if answer.startswith(REGISTERED) else [])
    assert (screen.model.calls == 1) is (answer == ANSWER)


def test_the_answer_uses_the_member_timezone(screen, monkeypatch):
    freeze(monkeypatch, "2026-12-25T08:00")
    payload = body(text="내일 오후 3시 치과 일정 등록해줘", timezone="America/New_York", calendar_turn_id="turn-a")
    assert asyncio.run(screen.answer("chat", payload)) == REGISTERED + "치과 (12월 25일 금요일 오후 3시)"


# ── 지우기와 바꾸기 ───────────────────────────────────────────────────────


@pytest.mark.parametrize("lines", [
    ("내일 일정 삭제해줘",), ("일정 삭제해줘",), ("내일 회의 취소해줘",), ("내일 일정 모두 지워줘",),
    ("치과 일정 4시로 바꿔줘",), ("내일 회의 일정을 모레로 옮겨줘",), ("금요일 약속 취소",),
    ("치과 등록해줘", REGISTERED + "치과 (12월 25일 금요일 오후 3시)", "4시로 바꿔줘"),
    ("치과 등록해줘", REGISTERED + "치과 (12월 25일 금요일 오후 3시)", "취소해줘"),
])
def test_changing_the_calendar_gets_the_fixed_guide(lines):
    assert (ask(*lines).op, ask(*lines).plan.get("answer")) == ("guide", CHANGE_GUIDE)


@pytest.mark.parametrize("lines", [
    ("내일 오후 2시 회의 일정 변경 문자 써줘",), ("여행 일정 수정해줘",), ("일정 더 여유롭게 바꿔줘",),
    ("표에서 일정 삭제해줘",), ("약속 취소 문자 써줘",), ("일정 삭제 기능 만들어줘",),
    ("일정 변경 안내문을 영어로 바꿔줘",), ("오늘 일정 파일 삭제해줘",), ("취소해줘",),
    ("치과 등록해줘", REGISTERED + "치과 (12월 25일 금요일 오후 3시)", "이 문장 바꿔줘"),
])
def test_other_edits_stay_with_the_model(lines):
    assert ask(*lines).op == "none"


# ── 유틸과 의원 앱 ────────────────────────────────────────────────────────


@pytest.mark.parametrize("lane", LANES)
@pytest.mark.parametrize("util", ["speech", "sns", "meeting"])
@pytest.mark.parametrize("lines", [
    ("내일 오후 3시 치과 일정 등록해줘",), ("내일 일정 뭐야",), ("내일 일정 삭제해줘",),
    ("내일 치과 일정 등록해줘", ASK_START, "오후 3시"),
], ids=["create", "read", "delete", "answer"])
def test_a_declared_util_request_never_enters_the_calendar(screen, monkeypatch, lane, util, lines):
    entered = []

    async def calendar(*args, **_kwargs):
        entered.append(args)

    monkeypatch.setattr(chat_routes, "try_native_calendar_chat", calendar)
    payload = {"messages": talk(*lines), "timezone": "Asia/Seoul", "util": util}
    assert asyncio.run(screen.answer(lane, payload)) == ANSWER
    assert (entered, screen.appointments(), screen.model.calls) == ([], [], 1)

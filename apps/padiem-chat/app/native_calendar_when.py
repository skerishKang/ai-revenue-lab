"""회원이 말한 날짜와 시각을 회원의 시간대로 푼다.

추측이 틀리면 엉뚱한 날에 등록되므로, 분명하지 않은 말은 풀지 않고 무엇을 되물을지 돌려준다.
주는 월요일에 시작한다.
"""
from __future__ import annotations

import re
from calendar import monthrange
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from .native_calendar_intent import ASK_DATE, ASK_HALF, ASK_MIDNIGHT, ASK_PAST, ASK_START

WEEKDAYS = "월화수목금토일"
_SPOKEN = ("한", "두", "세", "네", "다섯", "여섯", "일곱", "여덟", "아홉", "열", "열한", "열두")
_SPOKEN_HOUR = "|".join(sorted(_SPOKEN, key=len, reverse=True))
#: 날짜 말 뒤에 올 수 있는 것. "주말농장", "내일배움카드"는 날짜가 아니다.
_EDGE = (
    r"(?=에|은|는|의|부터|까지|로|이요|요|이에요|예요|이야|야|일정|스케줄|약속|회의|미팅"
    r"|오전|오후|새벽|아침|점심|저녁|밤|낮|[^가-힣]|$)")

DATE = re.compile(
    r"(?P<iso>\d{4}-\d{2}-\d{2})"
    + r"|(?P<thatday>그날)" + _EDGE
    + r"|(?P<unclear>(?:매주|격주|매달|매월)(?:\s*[월화수목금토일]요일)?|매일" + _EDGE
    + r"|(?:일주일|보름|(?:\d+|[한두세네])\s*(?:주일?|달|개월))\s*(?:뒤|후)(?:\s*[월화수목금토일]요일)?|[월화수목금토일]요일마다)"
    r"|(?P<days_later>\d+)일\s*(?:뒤|후)"
    r"|(?:(?P<year>\d{4})년\s*|(?P<near_year>올해|내년)\s*)?(?P<month>\d{1,2})월(?:\s*(?P<month_day>\d{1,2})일)?"
    r"|(?P<near_month>지난|이번|다음)\s*달(?:에?\s*(?P<near_day>\d{1,2})일|" + _EDGE + r")"
    r"|(?P<week>지난|이번|다다음|다음)\s*(?:주말|주(?:에|의)?(?:\s*(?P<week_day>[월화수목금토일])요일)?)" + _EDGE
    + r"|(?P<word>내일\s*모레|오늘|내일|모레|글피|어제|그저께|주말|today|tomorrow)" + _EDGE
    + r"|(?P<english>this|next)\s+week"
    r"|(?P<weekday>[월화수목금토일])요일"
    r"|(?<!\d)(?P<day>\d{1,2})일(?!\s*(?:동안|간|차|째|치|전))(?:날)?" + _EDGE, re.I)
_WORDS = {
    "오늘": 0, "today": 0, "내일": 1, "tomorrow": 1, "모레": 2, "글피": 3, "어제": -1, "그저께": -2,
}
_WEEKS = {"지난": -1, "이번": 0, "this": 0, "다음": 1, "next": 1, "다다음": 2}

_HALF_WORDS = "오전|오후|새벽|아침|점심|저녁|밤|낮"
HALF_DAY = re.compile(rf"(?<![가-힣])(?:{_HALF_WORDS})(?=에|은|는|이요|요|이에요|예요|이야|야|[^가-힣]|$)")
CLOCK = re.compile(
    rf"(?:(?P<half>{_HALF_WORDS})(?:에)?\s*)?"
    rf"(?:(?P<h>\d{{1,2}}):(?P<m>\d{{2}})"
    r"|(?:(?P<hour>\d{1,2})\s*시(?!간)"
    rf"|(?:(?<![가-힣])|(?<=오전)|(?<=오후)|(?<=새벽)|(?<=아침)|(?<=점심)|(?<=저녁)|(?<=밤)|(?<=낮))"
    rf"(?P<spoken>{_SPOKEN_HOUR})\s*시(?=에|쯤|부터|까지|로|이?요|이에요|예요|이야|야|반|[^가-힣]|$))"
    r"(?:\s*(?:(?P<minute>\d{1,2})\s*분|(?P<thirty>반)(?=에|쯤|부터|까지|으로|이?요|이에요|[^가-힣]|$)))?)"
    r"|(?P<noon>정오)|(?P<midnight>자정)")


@dataclass(frozen=True)
class Day:
    """푼 날짜. ``rolls``는 요일만 말해서 다가오는 날로 정했다는 뜻이다."""

    start: date
    end: date
    rolls: bool = False


def now_in(timezone_name: str) -> datetime:
    return datetime.now(ZoneInfo(timezone_name))


def _on(year: int, month: int, day: int) -> date | None:
    if not 1 <= month <= 12 or not 1 <= day <= monthrange(year, month)[1]:
        return None
    return date(year, month, day)


def _month_after(year: int, month: int, step: int) -> tuple[int, int]:
    months = year * 12 + month - 1 + step
    return months // 12, months % 12 + 1


def _coming_day(today: date, day: int) -> date | None:
    """달을 말하지 않은 "25일". 그 날이 없는 달은 건너뛴다."""
    for step in range(12):
        found = _on(*_month_after(today.year, today.month, step), day)
        if found is not None and found >= today:
            return found
    return None


def _one_day(found: re.Match, today: date) -> Day | None:
    """날짜 말 하나. 분명하지 않거나 없는 날짜면 None."""
    part = found.groupdict()
    monday = today - timedelta(days=today.weekday())
    single: date | None = None
    if part["iso"]:
        single = _on(*map(int, part["iso"].split("-")))
    elif part["days_later"]:
        single = today + timedelta(days=int(part["days_later"]))
    elif part["month"]:
        if part["month_day"]:
            month, day = int(part["month"]), int(part["month_day"])
            if part["year"] or part["near_year"]:
                year = int(part["year"] or today.year + (part["near_year"] == "내년"))
            else:
                year = today.year + ((month, day) < (today.month, today.day))
            single = _on(year, month, day)
    elif part["near_month"]:
        if part["near_day"]:
            step = _WEEKS[part["near_month"]]
            single = _on(*_month_after(today.year, today.month, step), int(part["near_day"]))
    elif part["week"] or part["english"]:
        first = monday + timedelta(weeks=_WEEKS[(part["week"] or part["english"]).lower()])
        if part["week_day"]:
            single = first + timedelta(days=WEEKDAYS.index(part["week_day"]))
        elif "주말" in found[0]:
            return Day(first + timedelta(days=5), first + timedelta(days=6))
        else:
            return Day(first, first + timedelta(days=6))
    elif part["word"]:
        word = re.sub(r"\s", "", part["word"]).lower()
        if word == "주말":
            return Day(monday + timedelta(days=5), monday + timedelta(days=6), rolls=True)
        single = today + timedelta(days=2 if word == "내일모레" else _WORDS[word])
    elif part["weekday"]:
        ahead = (WEEKDAYS.index(part["weekday"]) - today.weekday()) % 7
        single = today + timedelta(days=ahead)
        return Day(single, single, rolls=True)
    elif part["day"]:
        single = _coming_day(today, int(part["day"]))
    return None if single is None else Day(single, single)


def days_in(text: str, today: date) -> tuple[bool, list[Day]]:
    """(날짜를 말했는가, 푼 날짜들). 하나라도 못 풀면 목록은 비어 있다."""
    mentions = list(DATE.finditer(text))
    days = [_one_day(found, today) for found in mentions]
    if None in days:
        return True, []
    names = [found["weekday"] for found in mentions]
    rest = [day for day, name in zip(days, names) if not name]
    if rest and any(names):
        # "다음 주에 … 금요일"은 그 주의 금요일이고, "12월 25일 금요일"은 요일이 맞아야 한다.
        wanted = {WEEKDAYS.index(name) for name in names if name}
        dates = {day.start + timedelta(days=step) for day in rest for step in range((day.end - day.start).days + 1)}
        return True, [Day(day, day) for day in sorted(dates) if day.weekday() in wanted]
    return bool(mentions), days


def completed_date(request: str, reply: str) -> str | None:
    """"다음 주"에 "금요일", "다음 달"에 "3일"이라고 이어 답했으면 앞 말의 날짜를 채운 글."""
    answers = list(DATE.finditer(reply))
    if len(answers) != 1:
        return None
    answer = answers[0]
    for said in DATE.finditer(request):
        week = (said["week"] or said["english"]) and not said["week_day"] and "주말" not in said[0]
        month = (said["month"] and not said["month_day"]) or (said["near_month"] and not said["near_day"])
        if (week and answer["weekday"]) or (month and answer["day"]):
            rest = re.sub(r"^(?:에는|에)(?=\s)", "", request[said.end():])
            return f"{request[:said.start()]}{said[0].strip()} {answer[0]} {rest}"
    return None


def read_range(text: str, today: date) -> tuple[date, date] | None:
    """조회할 첫날과 끝날. 날짜가 없거나 분명하지 않으면 None."""
    _said, days = days_in(text, today)
    if not days:
        return None
    return min(day.start for day in days), max(day.end for day in days)


def clock_in(text: str) -> time | str | None:
    """시작 시각, 되물을 말, 또는 시각을 말하지 않았으면 None."""
    found = CLOCK.search(text)
    if found is None:
        return None
    if found["noon"]:
        return time(12)
    if found["midnight"]:
        return ASK_MIDNIGHT
    written = found["h"] or found["hour"]
    hour = int(written) if written else _SPOKEN.index(found["spoken"]) + 1
    minute = 30 if found["thirty"] else int(found["m"] or found["minute"] or 0)
    if hour == 24:
        return ASK_MIDNIGHT
    if hour > 23 or minute > 59:
        return ASK_START
    half = found["half"] or _half_elsewhere(text, hour)
    if hour > 12 or hour == 0:
        clashes = half in ({"오전", "새벽", "아침"} if hour else {"오후", "점심", "낮", "저녁"})
        return ASK_START if clashes else time(hour, minute)
    if half is None:
        if found["h"] and written.startswith("0"):
            return time(hour, minute)
        if hour in {7, 8}:
            return ASK_HALF
        return time(hour if 9 <= hour <= 11 else hour % 12 + 12, minute)
    if (half == "밤" and (hour == 12 or hour < 6)) or (half in {"새벽", "아침", "저녁"} and hour == 12):
        return ASK_MIDNIGHT
    if half in {"오전", "새벽", "아침"} or (half in {"점심", "낮"} and hour in {10, 11}):
        return time(hour % 12, minute)
    return time(hour % 12 + 12, minute)


def _half_elsewhere(text: str, hour: int) -> str | None:
    """시각과 떨어져 있는 오전·오후 말. "아침 회의 3시"처럼 시각과 안 맞으면 쓰지 않는다."""
    words = [found[0] for found in HALF_DAY.finditer(CLOCK.sub(" ", text))]
    for word in reversed(words):
        if word in {"오전", "오후"}:
            return word
    fits = {
        "새벽": hour < 7, "아침": 5 <= hour <= 11, "점심": hour in {11, 12, 1, 2, 3},
        "낮": hour in {10, 11, 12, 1, 2, 3, 4, 5}, "저녁": 4 <= hour <= 11, "밤": True,
    }
    return next((word for word in reversed(words) if fits[word]), None)


def start_of(text: str, now: datetime) -> datetime | str:
    """등록할 시작 시각, 또는 되물을 말."""
    today = now.date()
    _said, days = days_in(text, today)
    if len({day.start for day in days}) != 1:
        return ASK_DATE
    day, rolls = days[0].start, days[0].rolls
    if (days[0].end - day).days > 1:  # 주만 말했다. 주말은 토요일로 본다.
        return ASK_DATE
    if rolls and day < today:
        day += timedelta(days=7)
    if day < today:
        return ASK_PAST
    clock = clock_in(text)
    if clock is None:
        return ASK_START
    if isinstance(clock, str):
        return clock
    start = datetime.combine(day, clock, tzinfo=now.tzinfo)
    if start < now:
        if not rolls:
            return ASK_PAST
        start = datetime.combine(day + timedelta(days=7), clock, tzinfo=now.tzinfo)
    return start


def when_text(item: Mapping[str, Any], timezone_name: str) -> str:
    """회원에게 보이는 날짜와 시각. "12월 25일 금요일 오후 3시". 올해가 아니면 해도 적는다."""
    day, clock = date.fromisoformat(str(item["date"])), ""
    if item.get("start_at"):
        moment = datetime.fromisoformat(str(item["start_at"])).astimezone(ZoneInfo(timezone_name))
        day = moment.date()
        hour = moment.hour if moment.hour in {0, 12} else moment.hour % 12
        clock = f" {'오전' if moment.hour < 12 else '오후'} {hour}시"
        clock += f" {moment.minute}분" if moment.minute else ""
    year = "" if day.year == now_in(timezone_name).year else f"{day.year}년 "
    return f"{year}{day.month}월 {day.day}일 {WEEKDAYS[day.weekday()]}요일{clock}"


__all__ = [
    "CLOCK", "DATE", "HALF_DAY", "WEEKDAYS", "clock_in", "completed_date", "days_in", "now_in", "read_range", "start_of", "when_text",
]

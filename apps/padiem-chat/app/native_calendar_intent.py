from __future__ import annotations

import logging

import re
from datetime import date, timedelta, timezone, datetime
from typing import Any

from .calendar_contracts import validate_timezone

try:
    from zoneinfo import ZoneInfo
except ImportError:
    ZoneInfo = None

READ_WORDS = ("일정", "스케줄", "약속")
CREATE_WORDS = ("등록", "추가", "잡아", "잡아줘", "생성", )

# 되묻는 말. 답을 받아 앞 요청과 합치는 쪽(native_calendar_turn)도 이 값과 견준다.
ASK_DATE = "일정 날짜를 더 구체적으로 알려주세요."
ASK_START = "시작 시간을 알려주세요."
ASK_TITLE = "일정 제목을 알려주세요."
ASK_RANGE = "조회할 일정 범위(예: 오늘/이번 주/다음 주)를 알려주세요."
ASK_HALF = "오전인가요, 오후인가요?"
ASK_PAST = "이미 지난 때라 등록하지 않았습니다. 언제로 할까요?"
ASK_MIDNIGHT = (
    "밤 12시 무렵은 어느 날인지 헷갈릴 수 있습니다. 날짜와 시각을 \"12월 25일 오전 0시\"처럼 알려주세요.")
ASK_ZONE = "시간대(예: Asia/Seoul)를 먼저 알려주세요."
ASK_VALID_ZONE = "유효한 시간대를 알려주세요."
# 등록했다는 말의 앞부분. 바로 뒤에 온 "4시로 바꿔줘"가 이 일정을 가리키는지 볼 때도 쓴다.
REGISTERED = "일정을 등록했습니다: "
CHANGE_GUIDE = (
    "대화에서는 일정을 지우거나 바꿀 수 없어 그대로 두었습니다. "
    "왼쪽 메뉴의 \"캘린더\"를 열고 일정을 누르면 수정하거나 삭제할 수 있습니다.")

def _today_tz(tz_name: str) -> date:
    return datetime.now(ZoneInfo(tz_name)).date() if ZoneInfo else date.today()

def _parse_date(text: str, tz_name: str) -> tuple[date | None, str]:
    text_low = text.lower()
    today = _today_tz(tz_name)
    if "오늘" in text or "today" in text_low:
        return today, text
    if "내일" in text or "tomorrow" in text_low:
        return today + timedelta(days=1), text
    if "모레" in text:
        return today + timedelta(days=2), text
    if "이번 주" in text or "this week" in text_low:
        monday = today - timedelta(days=today.weekday())
        return monday, text
    if "다음 주" in text or "next week" in text_low:
        monday = today - timedelta(days=today.weekday()) + timedelta(days=7)
        return monday, text
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", text)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3))), text
        except ValueError:
            pass
    m = re.search(r"(\d{1,2})월\s*(\d{1,2})일", text)
    if m:
        try:
            # Safe on current year only after confirmation is absent; therefore
            # return None instead of inventing a year for ambiguous month/day.
            return None, text
        except ValueError:
            pass
    weekdays = {"월": 0, "화": 1, "수": 2, "목": 3, "금": 4, "토": 5, "일": 6}
    for word, idx in weekdays.items():
        if word + "요일" in text or re.search(r"\b" + word + r"\b", text):
            base = today - timedelta(days=today.weekday())
            return base + timedelta(days=idx), text
    return None, text

_WEEKDAYS = ("월", "화", "수", "목", "금", "토", "일")


def _has_date_expression(text: str) -> bool:
    """True when the text carries a date expression (counted as a calendar object)."""
    if any(p in text for p in ("오늘", "내일", "모레", "이번 주", "다음 주", "this week", "next week", "today", "tomorrow")):
        return True
    if re.search(r"\d{4}-\d{2}-\d{2}", text) or re.search(r"\d{1,2}월\s*\d{1,2}일", text):
        return True
    return any(w + "요일" in text for w in _WEEKDAYS)


def _time_bounds(text: str) -> tuple[str | None, str | None]:
    hour = None
    minute = "00"
    m = re.search(r"(\d{1,2}):(\d{2})", text)
    if m:
        hour, minute = m.group(1), m.group(2)
    else:
        m = re.search(r"(\d{1,2})\s*시", text)
        if m:
            hour = m.group(1)
    if hour is None:
        return None, None
    hour_int = int(hour)
    if "오후" in text and hour_int < 12:
        hour_int += 12
    if "오전" in text:
        hour_int = hour_int % 12
    iso_time = f"{hour_int:02d}:{minute}:00"
    return iso_time, None

def parse_native_calendar_intent(text: str, *, timezone_name: str | None = None) -> dict:
    answer = {"version": "native-calendar-tool.v1", "op": "none", "args": {}}
    text = text.strip()
    if not text:
        return answer
    is_writing = any(m in text for m in (
        "정리", "요약", "회의록", "회의 내용", "활동 기록", "활동집",
        "원고", "초안", "bullet", "항목으로", "작성", "만들어 주",
        "만들어줘", "생성해 주", "생성해줘", "생성해 주세요",
    ))
    # #9613: an action word alone ("검색·삭제·추가·수정") never routes a turn
    # to the calendar flow. A calendar object (일정·약속·회의·캘린더·날짜/시각
    # 표현) must be present alongside it, otherwise the turn stays general.
    has_calendar_noun = any(w in text for w in ("일정", "스케줄", "약속", "캘린더"))
    has_calendar_object = has_calendar_noun or _has_date_expression(text) or _time_bounds(text)[0] is not None or "회의" in text
    has_create_verb = any(w in text for w in ("등록", "추가", "잡아"))
    has_read_verb = any(w in text for w in ("보여", "조회", "알려", "확인"))
    # Writing/summarization intent overrides incidental calendar vocabulary
    # unless an explicit calendar scheduling verb is present.
    if is_writing and not has_create_verb:
        if not (has_calendar_noun and has_read_verb):
            return answer
    if is_writing and not has_calendar_noun:
        return answer
    # #9613: ambiguous action-only text stays general; only a calendar object
    # alongside the action word opens the calendar flow.
    if not has_calendar_object:
        return answer
    if not (has_calendar_noun or has_create_verb or "생성" in text):
        return answer
    is_create = has_create_verb or ("생성" in text and has_calendar_noun)
    if timezone_name is None:
        # Explicit timezone only; no server-local inference.
        return {"version": "native-calendar-tool.v1", "op": "clarify",
                "args": {}, "question": ASK_ZONE}

    try:
        validate_timezone(timezone_name)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="native_calendar_intent",
            stage="parse_native_calendar_intent", exc=exc)
        return {"version": "native-calendar-tool.v1", "op": "clarify",
                "args": {}, "question": ASK_VALID_ZONE}

    today = _today_tz(timezone_name)
    if "이벤트" in text and "이번 주" in text:
        pass

    if is_create:
        parsed_date, _ = _parse_date(text, timezone_name)
        start_time, _ = _time_bounds(text)
        if parsed_date is None:
            return {"version": "native-calendar-tool.v1", "op": "clarify",
                    "args": {}, "question": ASK_DATE}
        if start_time is None:
            return {"version": "native-calendar-tool.v1", "op": "clarify",
                    "args": {}, "question": ASK_START}
        # title: strip scheduling and date phrases crudely
        title = text
        for phrase in ("일정 등록해줘.", "일정 등록해줘", "등록해줘.", "등록해줘", "추가해줘", "잡아줘"):
            title = title.replace(phrase, "")
        # Date/time words go together with the particle that hangs off them
        # ("3시에", "내일에" must not leave a bare "에" in the title, #9629).
        title = re.sub(r"(다음 주 월요일|다음 주|이번 주|내일|모레|오늘)(?:에는|에|부터|까지|에서)?(?=\s|$)", " ", title)
        title = re.sub(r"\d{1,2}:\d{2}(?:\s*(?:에는|에|부터|까지|에서))?", " ", title)
        title = re.sub(r"\d{1,2}시(?:\s*\d{1,2}분)?\s*(?:에는|에|부터|까지|에서)?", " ", title)
        title = re.sub(r"오전|오후", "", title)
        title = re.sub(r"\s*(?:에는|에|부터|까지|에서)\s*(?=[가-힣])", " ", title)
        title = re.sub(r"\s+", " ", title).strip(" .")
        if not title:
            return {"version": "native-calendar-tool.v1", "op": "clarify",
                    "args": {}, "question": ASK_TITLE}
        # preserve supplied timezone offset via zoneinfo identifier in context? adapter needs aware datetime.
        # provide at local no offset concrete using UTC offsets impossible without zone; store offset unknown. Use offset now.
        start_iso = _local_iso(parsed_date, start_time, timezone_name)
        if start_iso is None:
            return {"version": "native-calendar-tool.v1", "op": "clarify",
                    "args": {}, "question": "시간대 또는 시간 형식을 확인해 주세요."}
        return {
            "version": "native-calendar-tool.v1",
            "op": "create_appointment",
            "args": {
                "appointment_type": "timed",
                "title": title,
                "date": parsed_date.isoformat(),
                "timezone": timezone_name,
                "start_at": start_iso,
            },
        }
    else:
        if not has_calendar_noun:
            return answer
        if "이번 주" in text or "this week" in text.lower():
            start = today - timedelta(days=today.weekday())
            end = start + timedelta(days=6)
        elif "다음 주" in text or "next week" in text.lower():
            start = today - timedelta(days=today.weekday()) + timedelta(days=7)
            end = start + timedelta(days=6)
        else:
            parsed_date, _ = _parse_date(text, timezone_name)
            if parsed_date is None:
                return {"version": "native-calendar-tool.v1", "op": "clarify",
                        "args": {}, "question": ASK_RANGE}
            start = parsed_date
            end = parsed_date
        return {
            "version": "native-calendar-tool.v1",
            "op": "read",
            "args": {
                "start_date": start.isoformat(),
                "end_date": end.isoformat(),
                "timezone": timezone_name,
            },
        }


def _local_iso(d: date, time_str: str, tz_name: str) -> str | None:
    try:
        from zoneinfo import ZoneInfo
        dt = datetime.combine(d, datetime.strptime(time_str, "%H:%M:%S").time(), tzinfo=ZoneInfo(tz_name))
        return dt.isoformat()
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="native_calendar_intent",
            stage="_local_iso", exc=exc)
        return None


def latest_user_text(messages):
    for item in reversed(messages or []):
        if item.get("role") == "user" and isinstance(item.get("content"), str):
            return item["content"].strip()
    return ""


from .native_calendar_adapter import NativeCalendarAdapterError
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

async def try_native_calendar_chat(request, store, uid, messages, timezone_name=None, turn_key=None):
    """Best-effort native Calendar execution for a clearly local calendar request."""
    from .native_calendar_turn import calendar_turn
    from .native_calendar_when import when_text

    # 유틸 요청은 부르는 쪽이 calendar_turn 으로 먼저 걸러 여기에 오지 않는다.
    turn = calendar_turn(messages, timezone_name=timezone_name, util_scope=None)
    text, plan = turn.text, turn.plan or {"op": "none"}
    if plan.get("op") == "none":
        return None
    if plan.get("op") == "clarify":
        return {"answer": plan.get("question", ""), "answer_status": "needs_clarification", "tool": "native_calendar"}

    if plan.get("op") == "guide":
        return {"answer": plan["answer"], "answer_status": "answered_with_native_calendar", "tool": "native_calendar"}

    from .native_calendar_adapter import execute_native_calendar_plan
    import hashlib
    if turn_key is None:
        turn_seed = "|".join(str(v) for v in (uid, text))
        turn_key = "chat-" + hashlib.sha256(turn_seed.encode("utf-8")).hexdigest()[:16]
    if store is None:
        raise NativeCalendarAdapterError("calendar_store_unavailable", "Calendar storage is unavailable", 503)
    result = await execute_native_calendar_plan(request, store, uid, plan, turn_key=turn_key)
    if result.get("operation") == "read":
        items = result.get("items", [])
        if not items:
            answer = "그 기간에 저장된 일정이 없습니다."
        else:
            lines = [f"- {item.get('title')} ({when_text(item, timezone_name)})" for item in items]
            answer = "일정 " + str(len(items)) + "건입니다:\n" + "\n".join(lines)
    elif result.get("operation") == "create_appointment":
        apt = result.get("appointment", {})
        answer = f"{REGISTERED}{apt.get('title')} ({when_text(apt, timezone_name)})"
    else:
        answer = str(result)
    return {"answer": answer, "answer_status": "answered_with_native_calendar", "native_calendar": result}

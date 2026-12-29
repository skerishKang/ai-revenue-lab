"""한 질문을 달력이 맡는지 정하는 공용 규칙.

채팅 길(/api/chat/stream)·완성 답 길(/api/chat)·작업 길(/api/orchestration)이 같이 쓴다.

- 조회: 날짜·시각, 달력 이름씨, 묻고 보여 달라는 말을 빼고 남는 말이 없을 때만 맡는다.
- 등록: 일정을 등록하라고 시키는 말이 분명할 때 맡는다. 모자란 것은 되묻는다.
- 지우기와 바꾸기: 대화에서는 할 수 없으므로 달력 화면을 알려 주는 정해진 글로 답한다.
- 되묻기의 답: 바로 앞 답이 달력의 되묻기이고 이번 말이 그 답일 때만 앞 요청과 합쳐 판단한다.

날짜와 시각을 푸는 일은 ``native_calendar_when``이 한다.
"""
from __future__ import annotations

import logging
import re
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from .calendar_contracts import validate_timezone
from .native_calendar_intent import (
    ASK_DATE, ASK_HALF, ASK_MIDNIGHT, ASK_PAST, ASK_RANGE, ASK_START, ASK_TITLE, ASK_VALID_ZONE,
    ASK_ZONE, CHANGE_GUIDE, REGISTERED,
)
from .native_calendar_when import (
    CLOCK, DATE, HALF_DAY, completed_date, now_in, read_range, start_of,
)
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

#: 답을 받으면 앞 요청과 합치는 되묻기.
_QUESTIONS = frozenset({
    ASK_DATE, ASK_START, ASK_TITLE, ASK_RANGE, ASK_HALF, ASK_PAST, ASK_MIDNIGHT})
_VERSION = "native-calendar-tool.v1"

_WHEN_PARTICLE = r"(?:에는|에|은|는|의|부터|까지|쯤|로|으로)?(?=[\s.,!?~]|$)"
_TIME = CLOCK.pattern + r"|오전|오후|새벽|아침|점심|저녁|밤|낮"
_WHEN = re.compile(rf"(?:{DATE.pattern}|{_TIME})(?:{_WHEN_PARTICLE})?", re.I)
#: 제목에서 뺄 때. "저녁 식사"의 "저녁"처럼 시각에 붙지 않은 말은 제목으로 남긴다.
_WHEN_IN_TITLE = re.compile(
    rf"(?:{DATE.pattern}|{CLOCK.pattern}|오전|오후)(?:{_WHEN_PARTICLE})?"
    r"|(?<![가-힣])(?:새벽|아침|점심|저녁|밤|낮)에(?:는)?(?=\s)", re.I)

_NOUN = r"(?:일정|스케줄|약속|캘린더)"
_PARTICLE = r"(?:에서는|에서|에는|이랑|하고|이|가|은|는|을|를|의|에|도|만|좀|들)?"
_GIVE = r"(?:줘요?|줘라|주라|줄래요?|주세요|주십시오|주실래요|주시겠어요|봐요?|볼래|봐줘)"
_VIEW = rf"(?:(?:보여|알려|찾아|말해)(?:\s*{_GIVE})?|(?:확인|조회|검색)(?:좀)?(?:해(?:{_GIVE}|요)?|하기)?)"
_ASK = r"(?:뭐|뭔|무엇|무슨|어떤|어떻게|어때|언제|몇|있|없|개|건|돼|되)(?:[야지니나냐요까어는가데습입인이게개건들돼되있없여예죠]*)"
_READ_WORD = re.compile(
    rf"(?:(?:내|제|나의|저의|회의)*{_NOUN}?{_PARTICLE}(?:{_VIEW}|{_ASK}|야|이야|{_GIVE})?)", re.I)
_CLEAR_READ = re.compile(rf"보여|알려|찾아|확인|조회|검색|있|없|(?<![가-힣])(?:내|제|나의|저의)\s*{_NOUN}", re.I)
_SPACES = re.compile(r"[\s.,!?~]+")

_CREATE = re.compile(
    r"(?P<verb>등록|추가|잡아|넣어)(?:\s*좀)?\s*(?:"
    r"(?:해\s*)?(?:놔\s*|둬\s*)?(?:줘요?|줘라|주라|줄래요?|주세요|주십시오|주실래요|주시겠어요)"
    r"|(?:해|하자|해라|해요|부탁해요?|부탁드려요|부탁드립니다)|(?P<bare>)\s*[.!]?\s*$)(?![가-힣])")
_OBJECT = re.compile(
    rf"(?P<noun>{_NOUN}|회의|미팅)\s*(?P<particle>을|를|으로|에다|에도|에|도|좀)?\s*(?:하나만?\s*|좀\s*)?$", re.I)
_INTO_CALENDAR = re.compile(rf"^\s*(?:내\s|제\s|나의\s)?\s*{_NOUN}에\s", re.I)
_CALENDAR_WORD = re.compile(r"(?:(?<![가-힣])(?:내|제|나의)\s+)?캘린더에(?!서)\s*")
_REQUEST = re.compile(r"(?:줘|주세요|줄래|주십시오|주실|까요?|나요|어때|뭐야)|[?？]")

_CHANGE = re.compile(
    r"(?P<verb>삭제|취소|지워|없애|변경|수정|연기|바꿔|옮겨|미뤄|당겨)(?:\s*좀)?\s*(?:"
    r"(?:해\s*)?(?:줘요?|줘라|주라|줄래요?|주세요|주십시오|주실래요|주시겠어요)"
    r"|(?<=삭제|취소|변경|수정|연기)\s*(?:해|하자|해라|해요|부탁해요?|부탁드려요|부탁드립니다)"
    r"|(?P<bare>)\s*[.!]?\s*$)(?![가-힣])")
_REMOVALS = frozenset({"삭제", "취소", "지워", "없애"})
_MINE = re.compile(rf"(?<![가-힣])(?:내|제|나의|저의)\s|캘린더")
_ALL = re.compile(r"(?:다|모두|전부)\s*$")
_THAT_ONE = re.compile(r"\s*(?:그거|그것|이거|방금\s*(?:거|것|그거)?|그\s*일정)?\s*(?:을|를|좀)?\s*")

#: 제목이 아니라 다른 이야기로 보는 말끝. 제목을 되물은 뒤에만 쓴다.
_NOT_A_TITLE = re.compile(
    r"[?？\n]|(?:줘|주세요|까|요|니다|어때|뭐야|있어|했어|싶어|고마워|할래|하자|됐어|아니야|아니|않아"
    r"|대|취소|그만|몰라|나중에|네|응|그래)[.!~\s]*$")
_TITLE_TAIL = re.compile(r"(?:\s*(?:이에요|예요|입니다|이야|이요))?(?:으로|로)?(?:\s*(?:등록|추가)?\s*해\s*(?:줘|주세요))?[.!~\s]*$")


@dataclass(frozen=True)
class CalendarTurn:
    """달력이 이 차례에 할 일. ``text``는 판단에 쓴 말이고, 되묻기의 답이면 앞 요청과 합친 말이다."""

    op: str
    text: str
    plan: Mapping[str, Any] = field(default_factory=dict)


def _is_read(text: str) -> bool:
    dated = DATE.search(text) is not None
    if re.search(_NOUN, text) is None or (not dated and _CLEAR_READ.search(text) is None):
        return False
    words = _SPACES.split(_WHEN.sub(" ", re.sub(r"(?:구글|google|padiem|파디엠)\s*(?=캘린더)", "", text, flags=re.I)))
    return all(_READ_WORD.fullmatch(word) for word in words if word)


def _create_request(text: str) -> str | None:
    """등록하라는 말이면 시키는 말과 때를 뺀 제목(없으면 빈 글), 아니면 None."""
    dated, timed = DATE.search(text) is not None, CLOCK.search(text) is not None
    for found in _CREATE.finditer(text):
        before, after = text[:found.start()], text[found.end():]
        if not re.match(r"\s*[.!,\n]", after) and _REQUEST.search(after):
            continue
        if found["bare"] is not None and not dated:
            continue
        verb, target = found["verb"], _OBJECT.search(before)
        if target is None:
            plain = _WHEN.sub(" ", before)
            into_calendar = _INTO_CALENDAR.search(plain) and (dated or _CALENDAR_WORD.search(plain))
            if not into_calendar and not (verb == "잡아" and dated and timed):
                continue
            if into_calendar:
                before = re.sub(rf"(?:(?<![가-힣])(?:내|제|나의)\s+)?{_NOUN}에\s", " ", before, count=1)
        else:
            meeting = target["noun"] in {"회의", "미팅"}
            listed = str(target["particle"] or "").startswith("에") and not target["noun"].endswith("캘린더")
            if (listed or (meeting and verb != "잡아")) and not dated:
                continue
            if target["particle"] in {"을", "를"}:
                before = before[:target.start("particle")] + " "
        if verb == "등록":
            before = re.sub(r"(?:일정|스케줄)\s*$", " ", before)
        title = _WHEN_IN_TITLE.sub(" ", before) + " " + _WHEN_IN_TITLE.sub(" ", after)
        title = re.sub(r"(?:이)?라고(?=\s|$)", " ", _CALENDAR_WORD.sub(" ", title))
        title = re.sub(r"\s+", " ", title).strip(" .,!~")
        return "" if title in {"일정", "스케줄", "캘린더", "캘린더에"} else title
    return None


def _change_request(text: str, *, just_registered: bool) -> bool:
    """자기 달력의 일정을 지우거나 바꾸라는 말인가. 글을 고쳐 달라는 말은 아니다."""
    timed = DATE.search(text) is not None or CLOCK.search(text) is not None
    for found in _CHANGE.finditer(text):
        after = text[found.end():]
        if not re.match(r"\s*[.!,\n]", after) and _REQUEST.search(after):
            continue
        if found["bare"] is not None and not timed:
            continue
        before = _ALL.sub("", _WHEN.sub(" ", text[:found.start()]).rstrip())
        if just_registered and _THAT_ONE.fullmatch(before):
            return True
        target = _OBJECT.search(before)
        if target is None or target["particle"] in {"으로", "에다", "에도", "에"}:
            continue
        if re.search(r"에서\s", before) and "캘린더에서" not in before:
            continue
        meeting = target["noun"] in {"회의", "미팅"}
        if timed or (not meeting and (found["verb"] in _REMOVALS or _MINE.search(before))):
            return True
    return False


def _has_title(request: str) -> bool:
    """등록 요청에 날짜와 "일정 등록해줘"를 빼고도 남는 말이 있는가."""
    return bool(_SPACES.sub("", re.sub(_NOUN, " ", _CREATE.sub(" ", _WHEN.sub(" ", request)))))


def _joined(request: str, reply: str, question: str) -> str | None:
    """되묻기의 답이면 앞 요청과 합친 말. 다른 이야기면 None."""
    if question == ASK_TITLE:
        title = _TITLE_TAIL.sub("", reply).strip()
        if title and _NOT_A_TITLE.search(title) is None and _create_request(title) is None:
            return f"{request} {title}"
        return None
    whens = [found[0].strip() for found in re.finditer(f"{DATE.pattern}|{_TIME}", reply, re.I)]
    rest = _CREATE.sub(" ", _WHEN.sub(" ", re.sub(r"(?:이에요|예요|입니다|이야|이요|요|야)(?=[\s.,!?~]|$)", " ", reply)))
    if not whens:
        return None
    title = " ".join(
        word for word in _SPACES.split(rest)
        if not re.fullmatch(rf"{_NOUN}?(?:에|로|으로|은|는|을|를|좀)?|해줘|해주세요", word))
    if title and (CLOCK.search(reply) is None or _NOT_A_TITLE.search(reply) or _has_title(request)):
        return None
    if CLOCK.search(reply) is None:
        # 오전·오후만 답했다. 제목에 섞이지 않게 두 말로 맞춘다.
        whens = [
            ("오전" if when in {"오전", "새벽", "아침"} else "오후") if HALF_DAY.fullmatch(when) else when
            for when in whens]
    filled = completed_date(request, reply)
    if filled is not None:
        request, whens = filled, [when for when in whens if DATE.fullmatch(when) is None]
    # 새로 말한 날짜와 시각이 앞 요청의 것을 대신한다.
    for spoken in (DATE, CLOCK, re.compile("오전|오후")):
        if spoken.search(" ".join(whens)):
            request = re.sub(rf"(?:{spoken.pattern})(?:{_WHEN_PARTICLE})?", " ", request, flags=re.I)
    return " ".join((request, *whens, title)).strip()


def _standing_request(messages: Any) -> tuple[str, str, Counter, bool]:
    """(마지막 말, 판단할 말, 이 요청에서 이미 되물은 횟수, 바로 앞에서 등록했는가)."""
    latest = request = ""
    registered = just_registered = False
    question, asked = None, Counter()
    for item in messages or ():
        content = item.get("content") if isinstance(item, Mapping) else None
        if not isinstance(content, str) or item.get("role") not in ("user", "assistant"):
            continue
        content = content.strip()
        if item["role"] == "assistant":
            question = content if content in _QUESTIONS else None
            registered = content.startswith(REGISTERED)
            continue
        joined = _joined(request, content, question) if question is not None else None
        if joined is None:
            asked = Counter()
        else:
            asked[question] += 1
        latest, request, question = content, joined or content, None
        just_registered, registered = registered, False
    return latest, request, asked, just_registered


def _clarify(question: str) -> dict[str, Any]:
    return {"version": _VERSION, "op": "clarify", "args": {}, "question": question}


def _plan(request: str, timezone_name: str | None, *, just_registered: bool) -> dict[str, Any] | None:
    title = _create_request(request)
    if title is None:
        if _change_request(request, just_registered=just_registered):
            return {"version": _VERSION, "op": "guide", "args": {}, "answer": CHANGE_GUIDE}
        if not _is_read(request):
            return None
    if timezone_name is None:
        return _clarify(ASK_ZONE)
    try:
        validate_timezone(timezone_name)
        now = now_in(timezone_name)
    except Exception as exc:
        log_swallowed_failure(_LOG, event="native_calendar_turn", stage="timezone", exc=exc)
        return _clarify(ASK_VALID_ZONE)
    if title is None:
        days = read_range(request, now.date())
        if days is None:
            return _clarify(ASK_RANGE)
        return {"version": _VERSION, "op": "read", "args": {
            "start_date": days[0].isoformat(), "end_date": days[1].isoformat(), "timezone": timezone_name}}
    start = start_of(request, now)
    if isinstance(start, str):
        return _clarify(start)
    if not title:
        return _clarify(ASK_TITLE)
    return {"version": _VERSION, "op": "create_appointment", "args": {
        "appointment_type": "timed", "title": title, "date": start.date().isoformat(),
        "timezone": timezone_name, "start_at": start.isoformat()}}


def calendar_turn(messages: Any, *, timezone_name: str | None, util_scope: Any) -> CalendarTurn:
    """이 차례를 달력이 맡는지와 할 일(none·clarify·read·create_appointment·guide). 유틸 요청은 맡지 않는다."""
    latest, request, asked, just_registered = _standing_request(messages)
    left_to_the_model = CalendarTurn("none", latest)
    if util_scope is not None:
        return left_to_the_model
    try:
        plan = _plan(request, timezone_name, just_registered=just_registered)
    except Exception as exc:
        log_swallowed_failure(_LOG, event="native_calendar_turn", stage="calendar_turn", exc=exc)
        return left_to_the_model
    # 같은 것을 두 번 물어도 답을 못 얻었으면 더 붙잡지 않는다.
    if plan is None or asked[plan.get("question")] > 1:
        return left_to_the_model
    return CalendarTurn(plan["op"], request, plan)


def external_calendar_answers(
    user_text: Any, op: str, *, connector_turn: bool, project_turn: bool = False,
) -> bool:
    """구글 달력이 맡을 질문인가. 이름을 부른 질문과, 연결된 회원의 읽기가 그렇다."""
    from .chat_connector_tools import google_calendar_named

    named = not project_turn and google_calendar_named(user_text)
    return bool(named or (connector_turn and op == "read"))


__all__ = ["CalendarTurn", "calendar_turn", "external_calendar_answers"]

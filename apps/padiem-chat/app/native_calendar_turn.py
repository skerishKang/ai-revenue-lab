"""한 질문을 달력이 맡는지 정하는 공용 규칙.

채팅 길(/api/chat/stream)·완성 답 길(/api/chat)·작업 길(/api/orchestration)이 같이 쓴다.

- 조회: 날짜·시각, 달력 이름씨, 묻고 보여 달라는 말을 빼고 남는 말이 없을 때만 맡는다.
- 등록: 일정을 등록하라고 시키는 말이 분명할 때 맡는다. 모자란 것은 되묻는다.
- 되묻기의 답: 바로 앞 답이 달력의 되묻기이고 이번 말이 그 답일 때만 앞 요청과 합쳐 판단한다.

맡기로 한 말을 날짜와 제목으로 푸는 일은 ``parse_native_calendar_intent``가 한다.
"""
from __future__ import annotations

import logging
import re
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from .native_calendar_intent import (
    ASK_DATE, ASK_RANGE, ASK_START, ASK_TITLE, parse_native_calendar_intent,
)
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

#: 답을 받으면 앞 요청과 합치는 되묻기.
_QUESTIONS = frozenset({ASK_DATE, ASK_START, ASK_TITLE, ASK_RANGE})

_DATE = re.compile(
    r"\d{4}-\d{2}-\d{2}|(?:\d{4}년\s*)?\d{1,2}월(?:\s*\d{1,2}일)?|\d{1,2}일(?![가-힣])"
    r"|(?:지난|이번|다음)\s*(?:주말|주|달)(?:\s*[월화수목금토일]요일)?|[월화수목금토일]요일"
    r"|오늘|내일|모레|글피|어제|그저께|주말|today|tomorrow|(?:this|next)\s+week", re.I)
#: 말로 한 시각("세 시")은 숫자로 바꾸지 않는다. 시각 말로 알아보고 한 번 더 묻는다.
_SPOKEN_HOUR = r"(?<![가-힣])(?:열한|열두|한|두|세|네|다섯|여섯|일곱|여덟|아홉|열)\s*시(?!간)(?:\s*반)?"
_CLOCK = re.compile(r"\d{1,2}:\d{2}|\d{1,2}\s*시(?!간)(?:\s*(?:\d{1,2}\s*분|반))?|" + _SPOKEN_HOUR)
_HALF_DAY = re.compile(r"오전|오후")
_TIME = re.compile(_CLOCK.pattern + r"|오전|오후|정오|자정|새벽|아침|점심|저녁|밤")
_WHEN_PARTICLE = r"(?:에는|에|은|는|의|부터|까지|쯤|로|으로)?(?=[\s.,!?~]|$)"
_WHEN = re.compile(rf"(?:{_DATE.pattern}|{_TIME.pattern})(?:{_WHEN_PARTICLE})?", re.I)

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
_CREATE_WORDS = {"등록": "등록해줘", "추가": "추가해줘", "넣어": "추가해줘", "잡아": "잡아줘"}
_OBJECT = re.compile(
    rf"(?P<noun>{_NOUN}|회의|미팅)\s*(?P<particle>을|를|으로|에다|에도|에|도|좀)?\s*(?:하나만?\s*|좀\s*)?$", re.I)
_INTO_CALENDAR = re.compile(rf"^\s*(?:내\s|제\s|나의\s)?\s*{_NOUN}에\s", re.I)
_REQUEST = re.compile(r"(?:줘|주세요|줄래|주십시오|주실|까요?|나요|어때|뭐야)|[?？]")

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
    dated = _DATE.search(text) is not None
    if not dated and _CLEAR_READ.search(text) is None:
        return False
    words = _SPACES.split(_WHEN.sub(" ", re.sub(r"(?:구글|google|padiem|파디엠)\s*(?=캘린더)", "", text, flags=re.I)))
    return all(_READ_WORD.fullmatch(word) for word in words if word)


def _create_request(text: str) -> str | None:
    """등록하라는 말이면 말끝을 한 가지로 맞춘 글, 아니면 None."""
    dated, timed = _DATE.search(text) is not None, _CLOCK.search(text) is not None
    for found in _CREATE.finditer(text):
        before, after = text[:found.start()], text[found.end():]
        if not re.match(r"\s*[.!,\n]", after) and _REQUEST.search(after):
            continue
        if found["bare"] is not None and not dated:
            continue
        verb, target = found["verb"], _OBJECT.search(before)
        if target is None:
            into_calendar = dated and _INTO_CALENDAR.search(_WHEN.sub(" ", before))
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
        return before + _CREATE_WORDS[verb] + after
    return None


def _clock_words(text: str) -> str:
    """시각을 푸는 쪽이 읽는 모양으로 맞춘다. "3시 반" → "3:30"."""
    text = re.sub(r"(\d{1,2})\s*시\s*반(?=에|쯤|부터|까지|으로|이?요|이에요|[^가-힣]|$)", r"\1:30", text)
    text = re.sub(r"(\d{1,2})\s*시\s*(\d{1,2})\s*분", lambda found: f"{found[1]}:{int(found[2]):02d}", text)
    return re.sub(r"(\d{1,2})\s+시(?!간)", r"\1시", text)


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
    reply = _clock_words(reply)
    whens = [found[0] for found in re.finditer(f"{_DATE.pattern}|{_TIME.pattern}", reply, re.I)]
    rest = _CREATE.sub(" ", _WHEN.sub(" ", re.sub(r"(?:이에요|예요|입니다|이야|이요|요|야)(?=[\s.,!?~]|$)", " ", reply)))
    if not whens:
        return None
    title = " ".join(
        word for word in _SPACES.split(rest)
        if not re.fullmatch(rf"{_NOUN}?(?:에|로|으로|은|는|을|를|좀)?|해줘|해주세요", word))
    if title and (_CLOCK.search(reply) is None or _NOT_A_TITLE.search(reply) or _has_title(request)):
        return None
    # 새로 말한 날짜와 시각이 앞 요청의 것을 대신한다.
    for spoken in (_DATE, _CLOCK, _HALF_DAY):
        if spoken.search(reply):
            request = re.sub(rf"(?:{spoken.pattern})(?:{_WHEN_PARTICLE})?", " ", request, flags=re.I)
    return " ".join((request, *whens, title)).strip()


def _standing_request(messages: Any) -> tuple[str, str, Counter]:
    """(마지막 말, 판단할 말, 이 요청에서 이미 되물은 횟수)."""
    latest = request = ""
    question, asked = None, Counter()
    for item in messages or ():
        content = item.get("content") if isinstance(item, Mapping) else None
        if not isinstance(content, str) or item.get("role") not in ("user", "assistant"):
            continue
        content = content.strip()
        if item["role"] == "assistant":
            question = content if content in _QUESTIONS else None
            continue
        joined = _joined(request, content, question) if question is not None else None
        if joined is None:
            asked = Counter()
        else:
            asked[question] += 1
        latest, request, question = content, joined or content, None
    return latest, request, asked


def calendar_turn(messages: Any, *, timezone_name: str | None, util_scope: Any = None) -> CalendarTurn:
    """이 차례를 달력이 맡는지와 할 일(none·clarify·read·create_appointment). 유틸 요청은 맡지 않는다."""
    latest, request, asked = _standing_request(messages)
    left_to_the_model = CalendarTurn("none", latest)
    if util_scope is not None:
        return left_to_the_model
    try:
        text = _create_request(_clock_words(request))
        if text is None:
            if not _is_read(request):
                return left_to_the_model
            text = request
        plan = parse_native_calendar_intent(text, timezone_name=timezone_name)
    except Exception as exc:
        log_swallowed_failure(_LOG, event="native_calendar_turn", stage="calendar_turn", exc=exc)
        return left_to_the_model
    # 같은 것을 두 번 물어도 답을 못 얻었으면 더 붙잡지 않는다.
    if plan["op"] == "none" or asked[plan.get("question")] > 1:
        return left_to_the_model
    return CalendarTurn(plan["op"], text, plan)


def external_calendar_answers(
    user_text: Any, op: str, *, connector_turn: bool, project_turn: bool = False,
) -> bool:
    """구글 달력이 맡을 질문인가. 이름을 부른 질문과, 연결된 회원의 읽기가 그렇다."""
    from .chat_connector_tools import google_calendar_named

    named = not project_turn and google_calendar_named(user_text)
    return bool(named or (connector_turn and op == "read"))


__all__ = ["CalendarTurn", "calendar_turn", "external_calendar_answers"]

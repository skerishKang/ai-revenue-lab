"""#9655 which card guides a turn carries.

Every turn whose screen declared card support carries ``MAIL_CARD_GUIDE`` (mail,
table, schedule, ...). Only a turn that asks for a chart also carries
``CHART_CARD_GUIDE``; mail, table and ordinary questions keep the exact context
they had before. ``declared_a2ui_cards`` stays the one switch for all of them.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from padiem_ai_core.dispatch_preinstruction import CHART_CARD_GUIDE, MAIL_CARD_GUIDE

from .request_contract import declared_a2ui_cards

# "그래프 말고 표로", "without a chart": the named chart is what the user does not want.
_DECLINED = re.compile(
    r"(?:그래프|차트)\s*(?:는|은|를|을|로|로는)?\s*(?:말고|빼고|빼\s*줘|없이|대신|아니라|필요\s*없|쓰지|그리지|넣지|만들지)"
    r"|\b(?:no|without|instead\s+of|not)\s+(?:an?\s+|any\s+|the\s+)?(?:\w+\s+)?(?:charts?|graphs?)\b",
    re.I,
)
# A chart named as the wanted form of the answer.
_NAMED = re.compile(
    r"(?:그래프|차트|도표)\s*(?:로|형식|형태)"
    r"|(?:그래프|차트|도표)\s*(?:를|을|도|좀|하나|하나만|한\s*장)?\s*(?:같이|함께|다시|바로)?\s*(?:그려|그리|보여|만들|뽑아|표시|넣어|추가|부탁|주세요|줘)"
    r"|(?:막대|꺾은선|선|원|파이|원형)\s*(?:그래프|차트)\s*(?:[.!~]*\s*$|요|좀)"
    r"|시각화\s*(?:해|하|로|좀|부탁)"
    r"|\b(?:as|into|in|with)\s+(?:an?\s+|the\s+)?(?:\w+\s+)?(?:chart|graph)\b"
    r"|\b(?:draw|make|show|create|plot|give|build|generate)\b.*\b(?:charts?|graphs?)\b"
    r"|\b(?:chart|graph|plot|visuali[sz]e)\s+(?:the|this|these|my|our|it|monthly|weekly|daily|yearly|sales)\b",
    re.I,
)
# Asking to see numbers over time, without naming a table or a chart.
_PERIOD = re.compile(
    r"(?:월별|연도별|년도별|분기별|주별|주간별|일별|요일별|시간대별|추이|추세|증감|변화)[^\n]*(?:보여|나타내|한눈에)"
    r"|\b(?:trend|by\s+month|per\s+month|month\s+by\s+month|monthly|quarterly)\b.*\b(?:show|see|look)\b"
    r"|\b(?:show|see)\b.*\b(?:trends?|by\s+month|per\s+month|month\s+by\s+month|by\s+quarter|by\s+year)\b",
    re.I,
)
_NUMBERS = re.compile(
    r"매출|매입|비용|지출|수입|수익|이익|손익|금액|실적|판매|주문|건수|개수|횟수|인원|수량|재고|가입|방문|조회|사용량|점수|비율|가격|환율|예산|통계|수치|숫자|온도|체중|몸무게"
    r"|\b(?:sales|revenue|costs?|expenses?|profits?|orders?|visits?|users?|numbers?|prices?|budget|usage|scores?)\b",
    re.I,
)
# The follow-up that only names the period: "이걸 월별로 보여 줘".
_BARE_PERIOD = re.compile(
    r"\s*(?:이걸|그걸|이거|그거|이것|자료|데이터|이\s*자료|이\s*파일|그럼|그러면)?(?:를|을)?\s*"
    r"(?:월별|연도별|년도별|분기별|주별|일별|요일별)(?:로|으로)?\s*(?:도|좀|다시|한번)?\s*보여\s*(?:줘|주세요|줄래|줘요)?\s*[.?!~]*\s*"
)
_TABLE = re.compile(r"(?<![가-힣])표\s*(?:로|를|만|형식|형태)|\b(?:as|in)\s+(?:an?\s+)?table\b", re.I)
_SCHEDULE = re.compile(r"일정|할\s*일|약속|스케줄|캘린더|\b(?:schedule|calendar|to-?do)\b", re.I)
_MAIL_DRAFT = re.compile(
    r"(?:메일|답장|편지)[^\n]*(?:초안|써|쓰|작성|다듬|보내)|\b(?:draft|write|reply)\b.*\b(?:e-?mail|mail|letter|reply)\b", re.I
)
# Questions about charts as a skill, a program or a word, not a request for one.
_ABOUT_CHARTS = re.compile(
    r"코드|파이썬|자바스크립트|라이브러리|함수|방법|(?:그리는|만드는|보는|읽는)\s*법|어떻게|이론|데이터베이스|뜻|무엇|뭐야|뭔가요"
    r"|\b(?:code|python|javascript|matplotlib|library|how\s+(?:to|do|can)|what\s+is|database|theory|flow\s*charts?|org\s+charts?)\b",
    re.I,
)


def wants_chart(text: Any, *, attached: bool = False) -> bool:
    """Whether the user's own request asks for an answer drawn as a chart.

    The request is the first or the last line of the message; the lines between
    are usually pasted material, whose words are not what the user is asking for.
    """
    lines = [line for line in text.splitlines() if line.strip()] if isinstance(text, str) else []
    return any(_line_wants_chart(line, attached=attached) for line in dict.fromkeys(lines[:1] + lines[-1:]))  # tier-limit-keep: 3 질문의 첫 줄과 끝 줄만 골라 그래프 요청인지 본다, 사용량 상한 아님


def _line_wants_chart(line: str, *, attached: bool) -> bool:
    asked = _DECLINED.sub(" ", line)
    if _MAIL_DRAFT.search(asked) or _ABOUT_CHARTS.search(asked):
        return False
    if _NAMED.search(asked):
        return True
    if asked != line or _TABLE.search(asked) or _SCHEDULE.search(asked):
        return False
    if _BARE_PERIOD.fullmatch(asked):
        return True
    return bool(_PERIOD.search(asked)) and (attached or bool(_NUMBERS.search(asked)))


def keep_cards_for_this_screen(request: Any, raw: dict[str, Any]) -> None:
    """Drop the card declaration of a page that cannot draw the short card form.

    The guides ask the model for a card's content only, and the screen adds the rest. A page
    opened before that shipped sends no form header; it gets a plain text answer, not a card
    it cannot draw.
    """
    if request.headers.get("x-padiem-card-form") != "content":
        raw.pop("a2ui_cards", None)


def _latest_user_text(raw: Mapping[str, Any]) -> Any:
    messages = raw.get("messages")
    if not isinstance(messages, list):
        return None
    return next(
        (item.get("content") for item in reversed(messages)
         if isinstance(item, Mapping) and item.get("role") == "user"),
        None,
    )


def declared_card_guide(raw: Any, user_text: str | None = None) -> str:
    """The card guides for this turn, or "" when the screen or the server has cards off."""
    if not declared_a2ui_cards(raw):
        return ""
    text = _latest_user_text(raw) if user_text is None else user_text
    if not wants_chart(text, attached=bool(raw.get("attachments"))):
        return MAIL_CARD_GUIDE
    return MAIL_CARD_GUIDE + "\n" + CHART_CARD_GUIDE


__all__ = ["declared_card_guide", "keep_cards_for_this_screen", "wants_chart"]

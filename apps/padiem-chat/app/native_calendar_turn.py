"""한 질문을 달력 저장소가 맡는지와 등록 열쇠를 정하는 공용 규칙.

채팅 길(/api/chat/stream)·완성 답 길(/api/chat)·작업 길(/api/orchestration)이 같이 쓴다.
낱말 판단은 ``parse_native_calendar_intent`` 하나가 맡는다.
"""
from __future__ import annotations

import hashlib
import logging
from typing import Any

from .native_calendar_intent import parse_native_calendar_intent
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

#: 되묻기가 아니라 달력 저장소를 실제로 읽거나 쓰는 일.
STORE_OPS = frozenset({"create_appointment", "read"})


def native_calendar_op(user_text: Any, *, timezone_name: str | None, util_scope: Any) -> str:
    """이 질문의 달력 일(none·clarify·read·create_appointment). 유틸 요청은 언제나 none이다."""
    if util_scope is not None:
        return "none"
    try:
        return parse_native_calendar_intent(user_text, timezone_name=timezone_name)["op"]
    except Exception as exc:
        log_swallowed_failure(_LOG, event="native_calendar_turn", stage="native_calendar_op", exc=exc)
        return "none"


def external_calendar_answers(
    user_text: Any, op: str, *, connector_turn: bool, project_turn: bool = False,
) -> bool:
    """구글 달력이 맡을 질문인가. 이름을 부른 질문과, 연결된 회원의 읽기가 그렇다."""
    from .chat_connector_tools import google_calendar_named

    named = not project_turn and google_calendar_named(user_text)
    return bool(named or (connector_turn and op == "read"))


def calendar_turn_key(
    raw: Any, headers: Any, *, uid: Any, conversation_id: Any, message_count: int,
    user_text: Any, timezone_name: str | None,
) -> str:
    """일정 등록 열쇠. 같은 열쇠의 등록은 한 번만 남는다.

    화면이 요청마다 정한 번호가 있으면 그 번호로 정한다. 다시 보낼 때는 대화 번호와 앞선
    글의 수가 달라질 수 있어 열쇠에 넣지 않는다. 번호가 없는 옛 화면은 전과 같다.
    """
    turn_id = raw.get("calendar_turn_id") if isinstance(raw, dict) else None
    if not isinstance(turn_id, str):
        turn_id = headers.get("X-Padiem-Calendar-Turn-Id")
    if not isinstance(turn_id, str) or not turn_id or len(turn_id) > 128:
        turn_id = None
    place = "turn" if turn_id else f"{conversation_id or 'anon'}-{message_count}"
    material = "|".join((str(user_text), str(timezone_name or ""), "|" + turn_id if turn_id else ""))
    return f"chat-{uid}-{place}-" + hashlib.sha256(material.encode("utf-8")).hexdigest()[:16]


__all__ = ["STORE_OPS", "calendar_turn_key", "external_calendar_answers", "native_calendar_op"]

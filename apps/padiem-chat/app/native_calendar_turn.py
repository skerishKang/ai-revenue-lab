"""한 질문을 달력 저장소가 맡는지 정하는 공용 규칙.

채팅 길(/api/chat/stream)·완성 답 길(/api/chat)·작업 길(/api/orchestration)이 같이 쓴다.
낱말 판단은 ``parse_native_calendar_intent`` 하나가 맡는다.
"""
from __future__ import annotations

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


__all__ = ["STORE_OPS", "external_calendar_answers", "native_calendar_op"]

"""작업 길(/api/orchestration)이 처리하지 못해 채팅 길로 넘길 요청을 가린다.

화면은 ``orchestration_not_applicable``을 받으면 같은 요청을 /api/chat/stream 에 보낸다. 이용
한도를 세고 모델을 부르기 전에 판단하므로, 넘긴 요청은 채팅 길에서 한 번만 센다.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .native_calendar_turn import STORE_OPS, external_calendar_answers, native_calendar_op
from .request_contract import declared_util_scope

#: 달력 일의 종류는 시간대 이름에 따라 바뀌지 않는다. 화면이 시간대를 싣지 않은 요청을
#: 가릴 때만 쓰고, 등록과 조회는 채팅 길이 화면의 시간대로 한다.
_PROBE_TIMEZONE = "Asia/Seoul"


def turn_needs_the_chat_lane(raw: Any, user_text: Any) -> bool:
    """이전 대화 참고나 고른 스킬이 붙은 요청인가. 두 값은 채팅 길만 답에 쓴다."""
    if not isinstance(raw, Mapping):
        return False
    if "history_reference" in raw:
        return True
    skill = raw.get("account_skill")
    if not (isinstance(skill, Mapping) and skill.get("mode") == "select"):
        return False
    # 화면은 이름이 맞는 스킬을 스스로 붙인다. PC 명령과 그 확인 답은 작업 길만 이어 간다.
    from .chat_pc_command import chat_pc_command_for_turn
    from .pc_command_confirmation import is_affirmative_reply

    return not is_affirmative_reply(user_text) and chat_pc_command_for_turn(user_text) is None


def calendar_store_answers(
    request: Any, raw: Any, user_text: Any, *, connector_named: bool,
) -> bool:
    """채팅 길이라면 달력 저장소를 읽거나 쓸 질문인가. PC 일을 시키는 말은 작업 길에 둔다."""
    if getattr(request.app.state, "calendar_store", None) is None or not isinstance(raw, Mapping):
        return False
    zone = raw.get("timezone")
    op = native_calendar_op(
        user_text, timezone_name=zone if isinstance(zone, str) and zone else _PROBE_TIMEZONE,
        util_scope=declared_util_scope(raw))
    if op not in STORE_OPS or external_calendar_answers(user_text, op, connector_turn=connector_named):
        return False
    from .chat_pc_drive import pc_task_intent
    from .chat_pc_note import pc_request_requires_pc

    return not (pc_task_intent(user_text) or pc_request_requires_pc(user_text))


__all__ = ["calendar_store_answers", "turn_needs_the_chat_lane"]

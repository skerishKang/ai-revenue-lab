"""작업 길(/api/orchestration)이 처리하지 못해 채팅 길로 넘길 요청을 가린다.

화면은 ``orchestration_not_applicable``을 받으면 같은 요청을 /api/chat/stream 에 보낸다. 이용
한도를 세고 모델을 부르기 전에 판단하므로, 넘긴 요청은 채팅 길에서 한 번만 센다.

지금은 시작 주소 앞에 문(``hand_over_every_start``)이 있어 모든 질문을 넘긴다. 아래의 가리는
함수들은 문 뒤에 남겨 둔 몸통(``api_orchestration``)이 쓴다.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse

from .auth_routes import auth_ready, current_user_id
from .native_calendar_turn import calendar_turn, external_calendar_answers
from .request_contract import declared_util_scope

#: 달력 일의 종류는 시간대 이름에 따라 바뀌지 않는다. 화면이 시간대를 싣지 않은 요청을
#: 가릴 때만 쓰고, 등록과 조회는 채팅 길이 화면의 시간대로 한다.
_PROBE_TIMEZONE = "Asia/Seoul"


async def hand_over_every_start(request: Request) -> JSONResponse:
    """작업 길의 시작 주소. 로그인만 보고, 본문을 읽지 않고 채팅 길로 넘긴다.

    읽지 않으므로 이용 횟수, 실행 번호, 대화 기록이 여기서는 생기지 않는다. 멈춘 승인을 이어
    가는 주소와 취소, 상태 주소는 이 문을 지나지 않는다.
    """
    if not auth_ready(request) or current_user_id(request) is None:
        code, message, status = "unauthorized", "이 기능을 사용하려면 로그인이 필요합니다.", 401
    else:
        code, message, status = "orchestration_not_applicable", "이 요청은 기존 채팅 경로에서 처리합니다.", 409
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status)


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
    request: Any, raw: Any, messages: Any, *, connector_named: bool,
) -> bool:
    """채팅 길이라면 달력이 맡을(읽기·등록·되묻기) 질문인가. PC 일을 시키는 말은 작업 길에 둔다."""
    if getattr(request.app.state, "calendar_store", None) is None or not isinstance(raw, Mapping):
        return False
    zone = raw.get("timezone")
    turn = calendar_turn(
        messages, timezone_name=zone if isinstance(zone, str) and zone else _PROBE_TIMEZONE,
        util_scope=declared_util_scope(raw))
    if turn.op == "none" or external_calendar_answers(turn.text, turn.op, connector_turn=connector_named):
        return False
    from .chat_pc_drive import pc_task_intent
    from .chat_pc_note import pc_request_requires_pc

    return not (pc_task_intent(turn.text) or pc_request_requires_pc(turn.text))


__all__ = ["calendar_store_answers", "hand_over_every_start", "turn_needs_the_chat_lane"]

"""첨부 승인과 사용량 확인이 끝난 뒤 PC 세션과 회원이 적은 명령을 처리한다."""
from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any

from starlette.responses import JSONResponse


async def answer_pc_session_or_attachment(
    request: Any, *, uid: str, raw: Mapping[str, Any], messages: Any, stored_messages: Any,
    user_text: str, conversation_id: str | None, selected_device: Any,
) -> Any | None:
    """PC 세션 차례이면 그 응답, 아니면 None. 첨부 카드는 이곳에서 다시 고르지 않는다.

    "네"가 답한 PC 질문은 ``request.state.pc_confirmation_text``에, 카드인지 가릴 바로 앞 답은
    ``request.state.pc_answered_texts``에 남긴다.
    """
    from .chat_pc_drive import answered_text, confirmation_card, confirmation_followup
    from .chat_pc_session import handle_owner_turn

    session_response = await handle_owner_turn(
        request, user_text=user_text, conversation_id=conversation_id,
        selected_device=selected_device, owner_turn=messages[-1].get("role") == "user",
        client_run_id=raw.get("pc_run_id"))
    if session_response is not None:
        return session_response
    request.state.pc_confirmation_is_card = (
        (confirmation_card(messages, user_text) or confirmation_card(stored_messages, user_text)) is not None
    )
    request.state.pc_confirmation_text = (
        confirmation_followup(messages, user_text)
        or confirmation_followup(stored_messages, user_text)
    )
    request.state.pc_answered_texts = (
        answered_text(messages, user_text), answered_text(stored_messages, user_text))
    if request.state.pc_confirmation_text is not None:
        request.state.pc_answered_texts = (request.state.pc_confirmation_text,)
    return None


async def answer_pc_command(
    request: Any, *, uid: str, raw: Mapping[str, Any], user_text: str,
    conversation_id: str | None, store: Any, pc_context: Mapping[str, Any],
) -> Any | None:
    """회원이 적은 PC 명령이나 확인 카드의 "네"이면 그 응답, 아니면 None.

    #7165: only the owner's own explicit command on a verified PC runs, through Claw's
    composer rule and dispatch. Nothing model-written can authorize one.
    """
    from .chat_pc_command import (
        _error,
        chat_pc_command_for_turn,
        dispatch_chat_pc_command,
        resolve_confirmed_pc_command,
        stage_pc_command_confirmation,
    )
    from .pc_command_confirmation import direct_command_eligible

    if store is None:
        return _error("history_unavailable", "대화 기록을 현재 사용할 수 없습니다.", 503)
    # 2026-11-11: a bare affirmative turn confirms the staged PC command
    # card; the command is re-derived from the server-staged turn.
    command = await resolve_confirmed_pc_command(store, uid, user_text, conversation_id)
    if command is None:
        command = chat_pc_command_for_turn(user_text)
        if command is None:
            return None
        if not direct_command_eligible(user_text, command):
            return await stage_pc_command_confirmation(
                request, uid=uid, user_text=user_text, command=command,
                pc_context=pc_context, conversation_id=conversation_id, store=store,
            )
    return await dispatch_chat_pc_command(
        request, uid=uid, raw=raw, user_text=user_text, command=command,
        pc_context=pc_context, conversation_id=conversation_id, store=store,
    )


def reserved_session_denial(request: Any, raw: Any, messages: Any, *, plain_turn: bool) -> Any | None:
    """채팅 길에서 받을 수 없는 PC 세션 말이면 거절. 모델에게 넘기지 않는다."""
    from .chat_pc_session import reserved_turn_error
    from .chat_routes import _last_user_text
    from .request_contract import declared_util_scope

    return reserved_turn_error(
        request, user_text=_last_user_text(messages), owner_turn=messages[-1].get("role") == "user",
        has_attachments=not plain_turn or declared_util_scope(raw) is not None)


async def chat_pc_front(
    request: Any, *, uid: str | None, raw: Mapping[str, Any], messages: Any, stored_messages: Any,
    user_text: str, conversation_id: str | None, store: Any, project_turn: bool, timing: Any,
) -> Any | None:
    """채팅 길의 PC 앞문. 맡은 차례면 채팅 길 모양의 응답, 아니면 None.

    유틸 요청의 글은 회원이 붙여 넣은 자료이고 프로젝트 차례에는 PC 도구를 주지 않으므로 맡지
    않는다. 채팅 길에는 화면이 기억하는 기기 번호가 늘 붙어 오므로, 그것을 PC 일을 시켰다는
    뜻으로 보지 않는다. 어느 PC인지는 작업 길처럼 저장된 선택과 회원의 말로 정한다.
    """
    from .chat_pc_command import chat_pc_command_for_turn
    from .chat_pc_drive import resolve_chat_pc_stream_context
    from .chat_pc_session import legacy_turn_error
    from .pc_command_confirmation import is_affirmative_reply
    from .request_contract import declared_util_scope

    request.state.pc_confirmation_text = None
    request.state.pc_confirmation_is_card = False
    if uid is None or store is None or project_turn or declared_util_scope(raw) is not None:
        return legacy_turn_error(request, raw)
    response = await answer_pc_session_or_attachment(
        request, uid=uid, raw=raw, messages=messages, stored_messages=stored_messages,
        user_text=user_text, conversation_id=conversation_id, selected_device=None)
    if response is None and (
            is_affirmative_reply(user_text) or chat_pc_command_for_turn(user_text) is not None):
        pc_context = await resolve_chat_pc_stream_context(
            request, uid=uid, requested_device_id=None, user_text=user_text)
        if pc_context is not None:
            response = await answer_pc_command(
                request, uid=uid, raw=raw, user_text=user_text,
                conversation_id=conversation_id, store=store, pc_context=pc_context)
    if response is None:
        used_card_answered(request)
    return None if response is None else _as_chat_stream(response, timing)


def used_card_answered(request: Any) -> bool:
    """앞문이 맡지 않은 "네"가 카드(명령, 세션, 첨부 저장)의 답이면 True.

    그 카드는 이미 답했거나 시간이 지났다. PC 일을 하라는 뜻으로 모델에게 넘기면 명령은 한 번만
    나가도 모델이 다른 PC 일을 시작하므로, 이 차례에는 PC 도구를 건네지 않는다. 보통 PC 질문의
    "네"는 그대로 일을 시킨다.
    """
    from .chat_attachment_pc_confirm import ASK_SAVE_SUFFIX
    from .chat_pc_command import CONFIRM_ANSWER_PREFIX
    from .chat_pc_session import CONFIRM_PREFIX

    used = any(
        text.startswith((CONFIRM_ANSWER_PREFIX, CONFIRM_PREFIX)) or ASK_SAVE_SUFFIX in text
        for text in getattr(request.state, "pc_answered_texts", ()) if text is not None)
    if used:
        request.state.pc_confirmation_text = None
        request.state.pc_confirmation_is_card = False
    request.state.used_pc_card = used
    return used


def _as_chat_stream(response: JSONResponse, timing: Any) -> Any:
    """앞문의 JSON 답을 채팅 길의 신호로 바꾼다. 거절은 상태 코드와 함께 그대로 보낸다."""
    from .chat_routes import _api_chat_stream_response, _public_sse

    if response.status_code != 200:
        return response
    value = json.loads(response.body)
    answer = value.pop("answer", "")
    value.pop("orchestration", None)

    async def frames():
        try:
            yield _public_sse("delta", {"delta": answer})
            yield _public_sse("done", {**value, "done": True})
        finally:
            timing.emit()

    timing.set_outcome("tool_lane")
    return _api_chat_stream_response(frames())


_READ_CONFIRM = re.compile(r"(?:읽을까요|읽어|볼까요|목록|열까요|확인할까요)")


def pressed_pc_tools(request: Any, tools: tuple, user_text: str, *, other_tools: tuple) -> tuple[tuple, str]:
    """(건넬 PC 도구, 도구 고르기). 분명한 PC 일이나 PC 질문의 "네"이면 도구를 꼭 부르게 한다."""
    from .chat_pc_drive import PC_EDIT_TOOL_DEFINITION, PC_WRITE_TOOL_DEFINITION, pc_task_intent, pc_write_intent
    from .pc_command_confirmation import is_affirmative_reply
    from .pc_yes_answer import change_tool

    if not tools or getattr(request.state, "used_pc_card", False):
        return (), "auto"
    from .chat_pc_drive import is_collision_question

    question = getattr(request.state, "pc_confirmation_text", None)
    asked = question if (is_affirmative_reply(user_text) or is_collision_question(question)) else None
    # 서버가 물은 질문의 "네"에는 그 작업의 도구를 건넨다. 실행해도 되는지는 엔진이 질문과 견주어 정한다.
    wanted = change_tool(asked) or ("files_write" if pc_write_intent(asked) else None)
    if getattr(request.state, "pc_confirmation_is_card", False) and asked is not None:
        if wanted in {"files_write", "files_edit"}:
            chosen = PC_EDIT_TOOL_DEFINITION if wanted == "files_edit" else PC_WRITE_TOOL_DEFINITION
            return (chosen,), "required" if not other_tools else "auto"
        if _READ_CONFIRM.search(asked):
            return tuple(tool for tool in tools if tool.name not in {"files_write", "files_edit"}), "auto"
    tools += tuple(tool for tool in (PC_WRITE_TOOL_DEFINITION, PC_EDIT_TOOL_DEFINITION)
                   if tool.name == wanted and tool not in tools)
    pressed = not other_tools and (asked is not None or pc_task_intent(user_text))
    return tools, "required" if pressed else "auto"


__all__ = [
    "answer_pc_command", "answer_pc_session_or_attachment", "chat_pc_front", "pressed_pc_tools",
    "reserved_session_denial", "used_card_answered",
]

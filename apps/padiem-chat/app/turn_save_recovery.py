"""질문과 답이 저장 도중에 사라지지 않게 하는 공용 규칙.

작업 길(orchestration_routes)·채팅 길(chat_routes)·Claw 길(claw_general_routes)이 같은
세 가지를 쓴다.

* ``finish_save`` — 저장을 시작했으면 연결이 끊겨도 그 저장은 끝까지 한다.
* ``unfinished_conversation`` — 대화를 모르고 다시 온 같은 질문은, 방금 답을 못 받고
  멈춘 그 대화로 잇는다. 질문이 두 번 남지 않는다.
* ``KeepQuestion`` — 답을 만들다 실패하거나 끊기면 쓴 질문을 남긴다.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable

from .history_constants import PRODUCT_SCOPE_CHAT, _require_product_scope
from .history_conversation_page import kind_clause
from .history_ids import validate_conversation_id
from .history_text import HISTORY_PREVIEW_SUFFIX, _is_bounded_preview
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

#: 답을 만들기 전에 돌려보낸 요청. 아무것도 보내지 않았으므로 대화를 만들지 않는다.
REFUSAL_CODES = frozenset({"custom_credential_required"})


async def finish_save(save: Awaitable[Any]) -> Any:
    """저장이 끝난 뒤에 취소를 올린다. 취소가 없으면 그냥 기다린 것과 같다.

    취소가 온 뒤의 대기는 부분 답 저장과 같은 상한을 쓰고, 상한을 넘겨도 저장 작업은
    취소하지 않는다.
    """
    from . import chat_failed_turn

    task = asyncio.ensure_future(save)
    loop = asyncio.get_running_loop()
    cancelled: asyncio.CancelledError | None = None
    timeout = None
    while not task.done():
        started = loop.time()
        try:
            done, _waiting = await asyncio.wait({task}, timeout=timeout)
        except asyncio.CancelledError as exc:
            if cancelled is None:
                cancelled = exc
                timeout = chat_failed_turn.SAVE_WAIT_CAP_SECONDS
            else:
                timeout = max(timeout - (loop.time() - started), 0)
            continue
        if not done:
            _LOG.warning("답 저장 대기가 상한을 넘어 돌아갑니다")
            break
    if cancelled is None:
        return task.result()
    if task.done() and not task.cancelled() and task.exception() is not None:
        log_swallowed_failure(
            _LOG, event="turn_save_recovery", stage="finish_save", exc=task.exception())
    raise cancelled


def same_question(stored: object, sent: object) -> bool:
    """저장된 질문이 방금 보낸 질문인가. 긴 질문은 저장된 앞부분으로 본다."""
    kept, asked = str(stored or "").strip(), str(sent or "").strip()
    if kept == asked:
        return bool(kept)
    return _is_bounded_preview(kept) and asked.startswith(kept.removesuffix(HISTORY_PREVIEW_SUFFIX))


async def unfinished_conversation(
    store: Any, uid: Any, user_text: Any, project_id: str | None = None,
) -> str | None:
    """가장 최근 대화가 바로 이 질문 하나에서 답을 못 받고 멈췄으면 그 대화를 돌려준다.

    첫 질문이 실패한 응답을 화면이 받지 못하면 다시 보낸 요청에는 대화가 적혀 있지
    않다. 외부 도구 기록은 대화 목록과 같은 기준으로 건너뛴다. 확인하지 못하면 종전처럼
    새 대화로 저장한다.
    """
    from .chat_failed_turn import _row_is_unfinished

    first = getattr(store, "_first", None)
    if not callable(first) or not isinstance(uid, str) or not uid or not user_text:
        return None
    kind_sql, kind_values = kind_clause("chat")
    try:
        row = await first(
            "SELECT id, project_id FROM conversations WHERE user_id=? AND product_scope=? "
            "AND deleted_at IS NULL" + kind_sql + " ORDER BY updated_at DESC, created_at DESC LIMIT 1",
            uid, _require_product_scope(PRODUCT_SCOPE_CHAT), *kind_values,
        )
        cid = validate_conversation_id(row.get("id")) if row else None
        if cid is None or row.get("project_id") != project_id:
            return None
        rows = await store._all(
            "SELECT * FROM messages WHERE conversation_id=? ORDER BY sequence_number", cid)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="turn_save_recovery", stage="unfinished_conversation", exc=exc)
        return None
    match rows:
        case [question, answer] if (
            question.get("role") == "user" and answer.get("role") == "assistant"
            and _row_is_unfinished(answer) and same_question(question.get("content"), user_text)
        ):
            return cid
    return None


class KeepQuestion:
    """``async with``로 답 만들기를 감싸, 실패하거나 끊기면 질문을 남기고 오류는 그대로 올린다.

    예외 객체를 고쳐 쓰지 않으려고 생성기 대신 클래스로 둔다. ``refusals``와
    ``REFUSAL_CODES``는 답을 만들기 전의 거절이라 남기지 않는다.
    """

    def __init__(self, guard: Any, refusals: tuple[type[BaseException], ...] = ()) -> None:
        self.guard = guard
        self.refusals = refusals

    async def __aenter__(self) -> Any:
        return self.guard

    async def __aexit__(self, error_type: Any, error: Any, _traceback: Any) -> bool:
        from .chat_failed_turn import failure_copy_for

        if isinstance(error, (asyncio.CancelledError, GeneratorExit)):
            await self.guard.interrupt(error)
        elif isinstance(error, Exception) and not isinstance(error, self.refusals):
            code = getattr(error, "code", "")
            if code not in REFUSAL_CODES:
                await self.guard.fail(failure_copy_for(code, started=False)[1])
        return False


__all__ = ["REFUSAL_CODES", "KeepQuestion", "finish_save", "same_question", "unfinished_conversation"]

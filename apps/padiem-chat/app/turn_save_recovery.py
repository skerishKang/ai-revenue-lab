"""질문과 답이 저장 도중에 사라지지 않게 하는 공용 규칙.

작업 길(orchestration_routes)·채팅 길(chat_routes)이 같이 쓴다.

* ``finish_save`` — 저장을 시작했으면 연결이 끊겨도 그 저장은 끝까지 한다.
* ``unfinished_conversation`` — 대화를 모르고 다시 온 같은 질문은, 방금 답을 못 받고
  멈춘 그 대화로 잇는다. 질문이 두 번 남지 않는다.
* ``save_with_one_retry`` — 끝난 답의 저장이 실패하면 한 번 더 한다. 답은 한 번만 남는다.
* ``KeepQuestion`` — 답을 만들다 실패하거나 끊기면 쓴 질문을 남긴다.
"""
from __future__ import annotations

import asyncio
import inspect
import logging
from typing import Any, Awaitable, Callable

from .history_constants import PRODUCT_SCOPE_CHAT, _require_product_scope
from .history_conversation_page import kind_clause
from .history_ids import _message_id, validate_conversation_id
from .history_text import HISTORY_PREVIEW_SUFFIX, _is_bounded_preview
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

#: 답을 만들기 전에 돌려보낸 요청. 아무것도 보내지 않았으므로 대화를 만들지 않는다.
REFUSAL_CODES = frozenset({"custom_credential_required", "tier_unavailable"})


async def finish_save(save: Awaitable[Any]) -> Any:
    """저장이 끝난 뒤에 취소를 올린다. 취소가 없으면 그냥 기다린 것과 같다.

    취소가 온 뒤의 대기는 부분 답 저장과 같은 상한을 쓰고, 상한을 넘겨도 저장 작업은
    취소하지 않는다.
    """
    from . import chat_failed_turn

    task = asyncio.ensure_future(save)
    loop = asyncio.get_running_loop()
    cancelled: asyncio.CancelledError | None = None
    deadline = None
    while not task.done():
        left = None if deadline is None else deadline - loop.time()
        if left is not None and left <= 0:
            _LOG.warning("답 저장 대기가 상한을 넘어 돌아갑니다")
            break
        try:
            await asyncio.wait({task}, timeout=left)
        except asyncio.CancelledError as exc:
            if cancelled is None:
                cancelled = exc
                deadline = loop.time() + chat_failed_turn.SAVE_WAIT_CAP_SECONDS
    if cancelled is None:
        return task.result()
    if task.done() and not task.cancelled() and task.exception() is not None:
        log_swallowed_failure(
            _LOG, event="turn_save_recovery", stage="finish_save", exc=task.exception())
    raise cancelled


def _takes_message_id(store: Any) -> bool:
    try:
        fields = inspect.signature(store.append_exchange).parameters.values()
    except (AttributeError, TypeError, ValueError):
        return False
    return any(item.name == "assistant_message_id" or item.kind is item.VAR_KEYWORD for item in fields)


async def _landed_conversation(store: Any, uid: Any, message_id: str) -> str | None:
    """오류가 났지만 답은 이미 들어갔는가. 들어갔으면 그 대화를 돌려준다."""
    first = getattr(store, "_first", None)
    if not callable(first):
        return None
    try:
        row = await first(
            "SELECT m.conversation_id FROM messages m JOIN conversations c ON c.id=m.conversation_id "
            "WHERE m.id=? AND c.user_id=? AND c.deleted_at IS NULL", message_id, uid)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="turn_save_recovery", stage="landed_conversation", exc=exc)
        return None
    return validate_conversation_id(row.get("conversation_id")) if row else None


async def save_with_one_retry(store: Any, uid: Any, save: Callable[..., Awaitable[Any]]) -> Any:
    """``save``를 하고, 실패하면 한 번 더 한다.

    답 행의 이름을 먼저 정해 두 번 모두 같은 이름으로 넣는다. 첫 저장이 들어간 뒤에 오류가
    났으면 그 이름으로 찾아 끝내고, 찾지 못한 채 다시 넣어도 이름이 겹쳐 두 번 남지 않는다.
    이름을 받지 않는 저장소에는 다시 넣지 않는다. 소유자가 아니라는 거절은 다시 하지 않는다.
    """
    from .history import HistoryForbidden

    if not _takes_message_id(store):
        return await save()
    message_id = _message_id()
    for attempt in range(2):
        try:
            return await save(assistant_message_id=message_id)
        except HistoryForbidden:
            raise
        except Exception as exc:
            landed = await _landed_conversation(store, uid, message_id)
            if landed is not None:
                return landed
            if attempt == 1:
                raise
            log_swallowed_failure(
                _LOG, event="turn_save_recovery", stage="first_save", exc=exc)
    return None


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
        from .chat_failed_turn import fail_turn

        if isinstance(error, (asyncio.CancelledError, GeneratorExit)):
            await self.guard.interrupt(error)
        elif isinstance(error, Exception) and not isinstance(error, self.refusals):
            await fail_turn(self.guard, getattr(error, "code", ""), started=False)
        return False


__all__ = [
    "REFUSAL_CODES", "KeepQuestion", "finish_save", "same_question", "save_with_one_retry",
    "unfinished_conversation",
]

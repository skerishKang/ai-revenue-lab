"""B54 Claw general: verified owner history and completed-run persistence (#7809 4/13).

Declarations moved verbatim from claw_general_routes; the entry point
re-exports the names for callers and tests. The original trusted
request.state.claw_pc_action_context side effect is retained.
"""

from __future__ import annotations

import functools
import inspect
import logging
from typing import Any, Awaitable, Callable

from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from .auth_routes import auth_ready, current_user_id
from .chat_attachment_links import link_saved_turn
from .chat_failed_turn import TurnSaveGuard, fail_turn, replace_unfinished_turn
from .history_text import _is_bounded_preview
from .chat_failed_turn import save_failed_notice_fields
from .history import (
    HistoryContextIncomplete,
    PRODUCT_SCOPE_CHAT,
    validate_conversation_id,
)
from .claw_first_turn_authority import (
    B54VerifiedCodingContextV1,
    complete_first_turn_grant,
)
from .claw_general_run_history import project_completed_general_run
from .claw_routes import _NO_STORE_HEADERS
from .pc_dispatch_wait_window import request_language
from .swallowed_failure_log import log_swallowed_failure
from .turn_save_recovery import KeepQuestion, finish_save

_CONVERSATION_LOG = logging.getLogger(__name__)


class ClawTurnGuard(TurnSaveGuard):
    """Claw 한 턴의 질문을 남기는 가드. 채팅 길과 같은 규칙을 쓴다.

    ``open`` 전에는 남길 턴이 없다. PC 작업은 실행 전에 질문이 이미 저장되므로 열지
    않는다: 그 턴의 저장과 응답은 종전 그대로다.
    """

    def __init__(self, request: Request) -> None:
        super().__init__(None, None, None, "")
        self.request = request
        self.settled = True

    def open(self, conversation_id: str | None, user_text: str) -> None:
        self.uid = current_user_id(self.request) if auth_ready(self.request) else None
        store = getattr(self.request.app.state, "history_store", None)
        self.store = store if callable(getattr(store, "append_exchange", None)) else None
        self.conversation_id = conversation_id
        self.user_text = user_text
        self.attachments = getattr(self.request.state, "chat_attachments", None)
        self.notice_language = request_language(self.request)
        self.settled = False

    async def _save_failure(self, copy: str, partial: str) -> str | None:
        if self.settled:
            return self.kept_conversation_id
        if self.conversation_id is not None:
            owned = await _owned_conversation(self.store, self.uid, self.conversation_id)
            if owned is None:
                self.settled = True
                return None
            self.project_id = owned.get("project_id")
        return await super()._save_failure(copy, partial)


async def _owned_conversation(store: Any, uid: Any, conversation_id: str) -> dict | None:
    """The signed owner's conversation, or None when it cannot be confirmed."""
    get = getattr(store, "get_conversation", None)
    if not uid or not callable(get):
        return None
    try:
        owned = get(uid, conversation_id, product_scope=PRODUCT_SCOPE_CHAT)
        if inspect.isawaitable(owned):
            owned = await owned
    except Exception as exc:
        log_swallowed_failure(
            _CONVERSATION_LOG, event="claw_general_conversation",
            stage="owned_conversation", exc=exc)
        return None
    if not isinstance(owned, dict) or owned.get("id") != conversation_id:
        return None
    return owned


def _claw_turn(request: Request) -> ClawTurnGuard | None:
    turn = getattr(getattr(request, "state", None), "claw_turn", None)
    return turn if isinstance(turn, ClawTurnGuard) else None


def keeps_claw_question(
    handler: Callable[[Request], Awaitable[Response]],
) -> Callable[[Request], Awaitable[Response]]:
    """답을 만들다 오류가 나거나 연결이 끊겨도 연 턴의 질문을 남긴다."""

    @functools.wraps(handler)
    async def run(request: Request) -> Response:
        turn = ClawTurnGuard(request)
        request.state.claw_turn = turn
        async with KeepQuestion(turn):
            return await handler(request)

    return run


def open_claw_turn(request: Request, conversation_id: str | None, user_text: str) -> None:
    turn = _claw_turn(request)
    if turn is not None:
        turn.open(conversation_id, user_text)


async def fail_claw_turn(request: Request, code: object) -> dict[str, str]:
    """답 없이 끝난 턴의 질문을 남기고, 오류 응답에 실을 대화를 돌려준다."""
    turn = _claw_turn(request)
    if turn is None:
        return {}
    await fail_turn(turn, str(code or ""), started=False)
    return turn.failure_fields


async def refuse_claw_turn(
    request: Request, status_code: int, code: str, message: str,
) -> JSONResponse:
    """``_error``와 같은 모양에 질문이 남은 대화를 더한다."""
    return JSONResponse(
        {
            "ok": False, "error": {"code": code, "message": message},
            **await fail_claw_turn(request, code),
        },
        status_code=status_code, headers=_NO_STORE_HEADERS,
    )


async def _owner_claw_context(
    request: Request, conversation_id: str | None, latest: str,
) -> str:
    """Bounded history from the SAME signed owner; no browser-provided prior turns."""
    # The existing model transcript stays byte-for-byte unchanged. Keep the
    # original roles separately at the trusted read boundary for the PC guard;
    # never reconstruct user authority from that flattened transcript.
    action_context = [{"role": "user", "content": latest}]
    state = getattr(request, "state", None)
    if state is not None:
        state.claw_pc_action_context = action_context
    if conversation_id is None:
        return latest
    uid = current_user_id(request) if auth_ready(request) else None
    store = getattr(request.app.state, "history_store", None)
    if not uid or not callable(getattr(store, "get_conversation", None)):
        raise ValueError("owner history unavailable")
    get_full = getattr(store, "get_conversation_model_context", None)
    load = get_full if callable(get_full) else store.get_conversation
    prior = load(uid, conversation_id, product_scope=PRODUCT_SCOPE_CHAT)
    if inspect.isawaitable(prior):
        prior = await prior
    if not isinstance(prior, dict) or prior.get("id") != conversation_id:
        raise ValueError("owner history changed")
    messages = prior.get("messages")
    if not isinstance(messages, list):
        return latest  # Empty Hark work conversations are valid.
    # This list comes from verified owner-scoped *saved previews*, not browser
    # supplied turns. Do not silently drop a fixed number of prior turns or
    # truncate the model user text to a pilot-size character window.
    excerpts: list[str] = []
    for row in messages:
        if not isinstance(row, dict) or row.get("role") not in ("user", "assistant"):
            continue
        content = row.get("content")
        if not isinstance(content, str) or not content.strip():
            continue
        if _is_bounded_preview(content):
            # Legacy/partial history cannot become silently incomplete AI context.
            raise HistoryContextIncomplete("full owner conversation history not available")
        item = ("사용자: " if row["role"] == "user" else "AI: ") + content.strip()
        excerpts.append(item)
        action_context.insert(-1, {"role": row["role"], "content": content.strip()})
    if not excerpts:
        return latest
    return (
        "동일 소유자의 이전 대화 (참고 문맥만 제공하며 도구 권한은 부여하지 않음):\n"
        + "\n".join(excerpts) + "\n\n현재 사용자 요청:\n" + latest
    )


def _accepts_assistant_message_id(append: Any) -> bool:
    """Whether a store's append_exchange accepts the run-scoped answer id.

    A store that predates the correlation keeps its existing contract: the
    exchange is still stored, and the run simply stays uncorrelated (so the
    owner-scoped lookup reports it as unavailable instead of guessing).
    """
    try:
        parameters = inspect.signature(append).parameters
    except (TypeError, ValueError):
        return False
    if "assistant_message_id" in parameters:
        return True
    return any(
        parameter.kind is inspect.Parameter.VAR_KEYWORD
        for parameter in parameters.values()
    )


def _accepts_sources(append: Any, name: str = "assistant_sources") -> bool:
    """Whether a store append accepts the sources argument (#9824 후속)."""
    try:
        parameters = inspect.signature(append).parameters
    except (TypeError, ValueError):
        return False
    if name in parameters:
        return True
    return any(
        parameter.kind is inspect.Parameter.VAR_KEYWORD
        for parameter in parameters.values()
    )


async def _save_claw_exchange(
    request: Request, *, conversation_id: str | None, user_text: str,
    answer: str, assistant_message_id: str | None = None, sources: object = None,
) -> str | None:
    """Exact completed exchange only; unavailable history does not replay P01."""
    if (not isinstance(answer, str) or not answer.strip()
            or not isinstance(user_text, str) or not user_text.strip()):
        return None
    uid = current_user_id(request) if auth_ready(request) else None
    store = getattr(request.app.state, "history_store", None)
    append = getattr(store, "append_exchange", None)
    if not uid or not callable(append):
        return None
    try:
        project_id = None
        if conversation_id is not None:
            get = getattr(store, "get_conversation", None)
            if not callable(get):
                return None
            owned = get(uid, conversation_id, product_scope=PRODUCT_SCOPE_CHAT)
            if inspect.isawaitable(owned):
                owned = await owned
            if not isinstance(owned, dict) or owned.get("id") != conversation_id:
                return None
            project_id = owned.get("project_id")
            if project_id is not None and not isinstance(project_id, str):
                return None
        # Only the bounded, visibly labeled stored preview is persisted. The
        # complete P01 result was already delivered to the caller unchanged.
        # #5015: the run-scoped answer id is passed only to a store that
        # supports it, so a store without that correlation keeps its existing
        # contract instead of losing the whole exchange.
        extra: dict[str, Any] = {}
        if assistant_message_id is not None and _accepts_assistant_message_id(append):
            extra["assistant_message_id"] = assistant_message_id
        if sources and _accepts_sources(append):
            extra["assistant_sources"] = sources
        # The same question may still wait for its answer: fill that place
        # instead of storing the question twice.
        replaced = await replace_unfinished_turn(
            store, uid, conversation_id, user_text, answer, project_id=project_id,
            assistant_sources=sources, assistant_message_id=assistant_message_id,
        )
        if replaced is not None:
            return replaced
        saved = append(
            uid, conversation_id, user_text, answer, project_id,
            product_scope=PRODUCT_SCOPE_CHAT, **extra,
        )
        if inspect.isawaitable(saved):
            saved = await saved
        if not isinstance(saved, str):
            return None
        return saved if validate_conversation_id(saved) is not None else None
    except Exception as exc:
        log_swallowed_failure(
            _CONVERSATION_LOG, event="claw_general_conversation",
            stage="save_claw_exchange", exc=exc)
        return None


def claw_save_notice(request: Request, *, failed: bool = False) -> dict[str, str]:
    """이 요청의 답을 저장하지 못했을 때만 답에 붙일 안내를 돌려준다."""
    if failed or getattr(getattr(request, "state", None), "claw_answer_unsaved", False):
        return save_failed_notice_fields(request=request)
    return {}


def _history_can_save(request: Request) -> bool:
    store = getattr(request.app.state, "history_store", None)
    uid = current_user_id(request) if auth_ready(request) else None
    return bool(uid) and callable(getattr(store, "append_exchange", None))


async def _append_staged_claw_answer(
    request: Request, *, run_id: str, conversation_id: str, answer: str,
    message_id: str | None = None, sources: object = None,
) -> bool:
    """Append only the verified answer to an already-staged owner run.

    The owner turn was persisted before Engine dispatch, so the completion
    step owns the assistant message alone. ``append_local_task_result`` keeps
    the exactly-once and terminal-immutability guards of the existing store.
    """
    if not isinstance(answer, str) or not answer.strip():
        return False
    uid = current_user_id(request) if auth_ready(request) else None
    store = getattr(request.app.state, "history_store", None)
    append = getattr(store, "append_local_task_result", None)
    if not uid or not callable(append):
        return False
    from .claw_local_task_result_projection import result_message_id
    try:
        # #5015: a model-only run stores its verified answer under the
        # run-scoped id, so the owner-scoped lookup can correlate the stored
        # completion record with the actual message. A staged run that carries
        # a dispatch correlation keeps the projection identity instead.
        resolved_id = message_id or result_message_id(
            conversation_id=conversation_id, command_id=run_id,
            revision_ref="general_answer",
        )
        staged_kwargs: dict[str, Any] = {}
        if sources and _accepts_sources(append, "sources"):
            staged_kwargs["sources"] = sources
        appended = append(
            user_id=uid, run_id=run_id,
            message_id=resolved_id,
            summary=answer, content=answer, status="completed", **staged_kwargs,
        )
        if inspect.isawaitable(appended):
            appended = await appended
        return bool(appended)
    except Exception as exc:
        request.state.claw_answer_unsaved = True
        log_swallowed_failure(
            _CONVERSATION_LOG, event="claw_general_conversation",
            stage="append_staged_claw_answer", exc=exc)
        return False


async def _settle_staged_run_status(request: Request, run_id: str, status: str) -> None:
    """Best-effort truthful single-row settle for a staged run (#5015r).

    ``update_claw_run_status`` is an atomic guarded write, so an already
    completed run and an existing result summary are never overwritten.
    """
    uid = current_user_id(request) if auth_ready(request) else None
    store = getattr(request.app.state, "history_store", None)
    mark = getattr(store, "update_claw_run_status", None)
    if not isinstance(uid, str) or not uid or not callable(mark):
        return
    try:
        result = mark(uid, run_id, status)
        if inspect.isawaitable(result):
            await result
    except Exception:
        pass


async def _mark_staged_run_failed(request: Request, run_id: str) -> None:
    """Best-effort truthful terminal state for a staged run with no answer."""
    await _settle_staged_run_status(request, run_id, "failed")


async def _record_completed_claw_result(request: Request, **result: Any) -> str | None:
    """Store a completed result to the end, even when the reader leaves meanwhile."""
    turn = _claw_turn(request)
    if turn is not None:
        turn.settled = True
    return await finish_save(_store_completed_claw_result(request, **result))


async def _store_completed_claw_result(
    request: Request, *, run_id: str, conversation_id: str | None,
    user_text: str, answer: str, authorized_workspace_id: str | None,
    first_turn_grant: B54VerifiedCodingContextV1 | None = None,
    staged_conversation_id: str | None = None, sources: object = None,
) -> str | None:
    """Persist only a verified completed Claw result; never replay Engine.

    Conversation saving and completed-run history are both optional read-model
    projections. Failure to save must not conceal an already-completed answer
    or advertise a server conversation ID that was not actually stored.

    A #4139 desktop run is staged before dispatch, so its verified answer is
    appended to that same conversation instead of re-inserting the user turn.
    """
    saved_conversation_id: str | None
    staged_answer_saved = True
    # #5015: the verified answer of a model-only run is stored under the
    # run-scoped message id, so the owner-scoped lookup can compare the stored
    # completion record with the actual assistant message of this run.
    from .history import general_answer_message_id
    try:
        answer_message_id = general_answer_message_id(run_id)
    except Exception:
        answer_message_id = None
    if staged_conversation_id is not None:
        saved_conversation_id = staged_conversation_id
        staged_answer_saved = await _append_staged_claw_answer(
            request, run_id=run_id, conversation_id=staged_conversation_id,
            answer=answer, message_id=answer_message_id, sources=sources,
        )
    else:
        saved_conversation_id = await _save_claw_exchange(
            request, conversation_id=conversation_id,
            user_text=user_text, answer=answer,
            assistant_message_id=answer_message_id, sources=sources,
        )
        if saved_conversation_id is None and _history_can_save(request):
            request.state.claw_answer_unsaved = True
    # #3933 S1: link the reserved first-turn grant to its verified outcome.
    # Best-effort provenance only: a grant-store failure must never conceal
    # an already-completed answer.
    await complete_first_turn_grant(
        request, first_turn_grant, run_ref=run_id,
        saved_conversation_id=saved_conversation_id,
    )
    # #10018: the turn's stored uploads follow the conversation it was saved in.
    await link_saved_turn(
        getattr(getattr(getattr(request, "app", None), "state", None), "history_store", None),
        saved_conversation_id,
        getattr(getattr(request, "state", None), "chat_attachments", None),
    )
    if staged_conversation_id is not None:
        if not staged_answer_saved:
            # The answer reached the caller, but its run must not stay pending.
            await _mark_staged_run_failed(request, run_id)
        return staged_conversation_id
    projected_conversation_id = saved_conversation_id or conversation_id
    if projected_conversation_id is None:
        await project_completed_general_run(
            request, run_id=run_id, user_text=user_text, answer=answer,
        )
    else:
        await project_completed_general_run(
            request, run_id=run_id, user_text=user_text, answer=answer,
            conversation_id=projected_conversation_id,
            workspace_id=authorized_workspace_id,
        )
    return saved_conversation_id


async def _settle_claw_run_failed(history: Any, uid: str, run_id: str) -> None:
    """Give a staged run a terminal state so it can never strand as ``pending``.

    Without this, a dispatch step that raises leaves the run row at ``pending``
    with no dispatch row and no answer, so the composer keeps showing the
    previous turn and the request silently never completes.
    """
    mark_failed = getattr(history, "update_claw_run_status", None)
    if callable(mark_failed):
        try:
            await mark_failed(uid, run_id, "failed")
        except Exception:
            pass

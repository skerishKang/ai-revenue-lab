"""#7841 — a PC-tool turn ends inside its own window with a fixed notice.

The model-first PC lane waits on the Engine's orchestration call. A PC tool
turn carries no execution deadline on that wire (#5573), so Chat's own wait had
no bound either: when the PC claimed a dispatch and then sent no byte, the
client gave up first and the user received no guidance at all.

This module bounds only Chat's wait for the first orchestration result. The PC
work itself keeps running, and a result that lands late still meets the
unchanged ``summary_guard`` in ``history.py``. The bound is the turn's own
remaining answer budget, so no second wait number is introduced.
"""
from __future__ import annotations

import asyncio
import contextvars
from collections.abc import Awaitable
from typing import Any, TypeVar

#: PC no-response notice. Only for a dispatch that was actually registered
#: and then failed to answer: the PC side is the side to check. No English,
#: tool name, or dispatch id.
PC_DISPATCH_NO_RESULT_TEXT = (
    "PC가 응답하지 않습니다. PC가 켜져 있고 PADIEM 연결 프로그램이 실행 중인지 확인한 뒤 다시 시도해 주세요."
)
#: No dispatch was visible at Chat's check. The Engine may still register one
#: afterwards, so this copy must not claim the PC work never started and must
#: not ask for a PC check: it names only that the result was not confirmed.
PC_PRE_DISPATCH_WAIT_TEXT = (
    "답변 준비가 늦어져 이번 요청은 완료하지 못했습니다. "
    "PC 작업 결과를 확인하지 못했습니다. 잠시 후 다시 시도해 주세요."
)
#: The closed reason word the timing line carries when the turn window ended
#: first. Same shape as the #7857 append reasons: a lower-case word only.
PC_DISPATCH_NO_RESULT_CODE = "pc_dispatch_no_result_in_window"
PC_DISPATCH_WAIT_NONE = "none"
# A terminal no-dispatch outcome, distinct from a PC that started but is late.
PC_RESULT_WINDOW_EXPIRED = "pc_result_window_expired"
PC_RESULT_WAITING_TEXT = (
    "PC 작업은 계속 진행 중입니다. 결과가 오면 이 대화에서 다시 볼 수 있습니다."
)
PC_DISPATCH_NO_RESULT_TEXTS = {
    "ko": PC_DISPATCH_NO_RESULT_TEXT,
    "en": (
        "The PC did not respond. Check that the PC is on and the PADIEM "
        "connector is running, then try again."
    ),
}
PC_PRE_DISPATCH_WAIT_TEXTS = {
    "ko": PC_PRE_DISPATCH_WAIT_TEXT,
    "en": (
        "Answer preparation took too long, so this request could not be completed. "
        "We couldn't confirm the PC task result. Please try again shortly."
    ),
}
PC_RESULT_WAITING_TEXTS = {
    "ko": PC_RESULT_WAITING_TEXT,
    "en": (
        "The PC task is still in progress. When the result arrives, you can "
        "see it again in this conversation."
    ),
}
_RESULT_STILL_PENDING = contextvars.ContextVar(
    "pc_result_still_pending_after_chat_window", default=None,
)
_PC_DISPATCH_WAIT_CODES = frozenset({
    PC_DISPATCH_WAIT_NONE,
    PC_DISPATCH_NO_RESULT_CODE,
})
_WAIT_REASON = contextvars.ContextVar(
    "pc_dispatch_wait_reason", default=PC_DISPATCH_WAIT_NONE,
)
# PR1.1 (나): the dispatch_state verdict of the most recent expired window in
# this context. The NDJSON lane reads it to pin the tool_failed card label:
# "none" (no dispatch visible at the check) reads as unconfirmed because a
# late dispatch may still exist; anything else keeps the registered-PC
# failure wording. Fail-closed default is "pending".
_DISPATCH_STATE = contextvars.ContextVar(
    "pc_dispatch_expiry_state", default="pending",
)
_DISPATCH_STATES = frozenset({"none", "pending", "failed"})

_Result = TypeVar("_Result")


def request_language(request: Any) -> str:
    """Fold the request's first Accept-Language tag to a Chat UI locale."""

    headers = getattr(request, "headers", None)
    try:
        raw = headers.get("accept-language") if headers is not None else ""
    except Exception:
        raw = ""
    first = raw.split(",")[0].strip().lower() if isinstance(raw, str) else ""
    return "en" if first.startswith("en") else "ko"


def pc_wait_text(
    kind: str, request: Any = None, *, language: str | None = None,
) -> str:
    """Return the Korean or English PC wait notice for one closed kind."""

    tables = {
        "no_result": PC_DISPATCH_NO_RESULT_TEXTS,
        "pre_dispatch": PC_PRE_DISPATCH_WAIT_TEXTS,
        "waiting": PC_RESULT_WAITING_TEXTS,
    }
    table = tables.get(kind, PC_PRE_DISPATCH_WAIT_TEXTS)
    lang = language if language in ("ko", "en") else request_language(request)
    return table.get(lang, table["ko"])


def reset_wait_reason() -> None:
    """Clear the reason so a reused context cannot inherit the previous turn."""

    _WAIT_REASON.set(PC_DISPATCH_WAIT_NONE)
    _RESULT_STILL_PENDING.set(None)
    _DISPATCH_STATE.set("pending")


def note_dispatch_state(state: str) -> None:
    """Record one closed dispatch verdict; unknown words stay fail-closed."""

    _DISPATCH_STATE.set(state if state in _DISPATCH_STATES else "pending")


def last_dispatch_state() -> str:
    """The verdict the most recent expired window in this context recorded."""

    return _DISPATCH_STATE.get()


def note_result_still_pending(run_id: str) -> None:
    """Carry the original run identity needed by browser result recovery."""

    _RESULT_STILL_PENDING.set(run_id)


def pending_run_id() -> str | None:
    """The run admitted by the owner-scoped PC lane, never a client guess."""

    value = _RESULT_STILL_PENDING.get()
    return value if isinstance(value, str) and value else None


def result_still_pending() -> bool:
    """Presentation flag for late work, without adding a wait deadline."""

    return pending_run_id() is not None


async def dispatch_state(store: object, *, user_id: str, run_id: str) -> str:
    """One closed word for a window-expired turn: none / pending / failed.

    ``none`` needs both owner-scoped queue lookups available and empty.
    ``failed`` means a dispatch was registered and failed. Everything
    unreadable stays ``pending``: a storage error or partial API cannot prove
    no dispatch, and the run may already have a verified receipt.
    """

    try:
        row = await store.get_claw_run(user_id, run_id)
    except Exception:
        return "pending"
    if isinstance(row, dict) and row.get("status") == "completed":
        return "pending"
    open_state = getattr(store, "get_oracle_mesh_run_open_state", None)
    receipt = getattr(store, "get_oracle_mesh_run_correlation", None)
    if not callable(open_state) or not callable(receipt):
        return "pending"
    try:
        state = await open_state(user_id=user_id, run_id=run_id)
        done = await receipt(user_id=user_id, run_id=run_id)
    except Exception:
        return "pending"
    if not isinstance(state, dict):
        return "pending"
    if state.get("pending_dispatch_id") or done:
        return "pending"
    if state.get("failed_dispatch_id"):
        return "failed"
    return "none"


async def dispatched_or_uncertain(store: object, *, user_id: str, run_id: str) -> bool:
    """Fail closed against premature terminal failure (see dispatch_state)."""

    return await dispatch_state(store, user_id=user_id, run_id=run_id) != "none"


def note_wait_reason(code: str) -> None:
    """Record one closed reason word; never raises and never writes a record."""

    _WAIT_REASON.set(code if code in _PC_DISPATCH_WAIT_CODES else PC_DISPATCH_WAIT_NONE)


def last_wait_reason() -> str:
    """The reason the most recent wait in this context recorded."""

    return _WAIT_REASON.get()


async def await_pc_dispatch(
    awaitable: Awaitable[_Result], *, wait_seconds: float | None,
) -> tuple[bool, _Result | None]:
    """Wait for one PC-tool orchestration result inside the turn window.

    Returns ``(True, result)`` when the Engine answered in time. On timeout it
    records the reason and returns ``(False, None)``. ``None`` keeps the exact
    pre-existing unbounded wait for callers that carry no turn budget.
    """

    if wait_seconds is None:
        return True, await awaitable
    try:
        value = await asyncio.wait_for(
            awaitable, timeout=max(0.001, float(wait_seconds)),
        )
    except asyncio.TimeoutError:
        note_wait_reason(PC_DISPATCH_NO_RESULT_CODE)
        return False, None
    return True, value


__all__ = [
    "PC_DISPATCH_NO_RESULT_CODE",
    "PC_DISPATCH_NO_RESULT_TEXT",
    "PC_DISPATCH_NO_RESULT_TEXTS",
    "PC_DISPATCH_WAIT_NONE",
    "PC_PRE_DISPATCH_WAIT_TEXT",
    "PC_PRE_DISPATCH_WAIT_TEXTS",
    "PC_RESULT_WINDOW_EXPIRED",
    "PC_RESULT_WAITING_TEXT",
    "PC_RESULT_WAITING_TEXTS",
    "dispatch_state",
    "dispatched_or_uncertain",
    "last_dispatch_state",
    "note_dispatch_state",
    "note_result_still_pending",
    "pc_wait_text",
    "pending_run_id",
    "request_language",
    "result_still_pending",
    "await_pc_dispatch",
    "last_wait_reason",
    "note_wait_reason",
    "reset_wait_reason",
]

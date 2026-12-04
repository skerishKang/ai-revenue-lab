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
from typing import TypeVar

#: The owner-facing failure notice. No English, tool name, or dispatch id: the
#: user only needs to know which side to check and that trying again is safe.
PC_DISPATCH_NO_RESULT_TEXT = (
    "PC가 응답하지 않습니다. PC가 켜져 있고 PADIEM 연결 프로그램이 실행 중인지 확인한 뒤 다시 시도해 주세요."
)
#: The closed reason word the timing line carries when the turn window ended
#: first. Same shape as the #7857 append reasons: a lower-case word only.
PC_DISPATCH_NO_RESULT_CODE = "pc_dispatch_no_result_in_window"
PC_DISPATCH_WAIT_NONE = "none"
# A terminal no-dispatch outcome, distinct from a PC that started but is late.
PC_RESULT_WINDOW_EXPIRED = "pc_result_window_expired"
PC_RESULT_WAITING_TEXT = (
    "?? PC ??? ???? ????. ?? ???? ??? ?? ??? ? ????."
)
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

_Result = TypeVar("_Result")


def reset_wait_reason() -> None:
    """Clear the reason so a reused context cannot inherit the previous turn."""

    _WAIT_REASON.set(PC_DISPATCH_WAIT_NONE)
    _RESULT_STILL_PENDING.set(None)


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


async def dispatched_or_uncertain(store: object, *, user_id: str, run_id: str) -> bool:
    """Fail closed against premature terminal failure.

    Both owner-scoped queue lookups must be available and empty to establish no
    dispatch. On a storage error or partial API, the run remains pending: it may
    already have a verified receipt even when Chat has lost the response.
    """

    try:
        row = await store.get_claw_run(user_id, run_id)
    except Exception:
        # A missing/failed owner read cannot prove no dispatch.
        return True
    if isinstance(row, dict) and row.get("status") == "completed":
        return True
    open_state = getattr(store, "get_oracle_mesh_run_open_state", None)
    receipt = getattr(store, "get_oracle_mesh_run_correlation", None)
    if not callable(open_state) or not callable(receipt):
        return True
    try:
        state = await open_state(user_id=user_id, run_id=run_id)
        done = await receipt(user_id=user_id, run_id=run_id)
    except Exception:
        return True
    if not isinstance(state, dict):
        return True
    return bool(
        state.get("pending_dispatch_id")
        or state.get("failed_dispatch_id")
        or done
    )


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
    "PC_DISPATCH_WAIT_NONE",
    "PC_RESULT_WINDOW_EXPIRED",
    "PC_RESULT_WAITING_TEXT",
    "dispatched_or_uncertain",
    "note_result_still_pending",
    "pending_run_id",
    "result_still_pending",
    "await_pc_dispatch",
    "last_wait_reason",
    "note_wait_reason",
    "reset_wait_reason",
]

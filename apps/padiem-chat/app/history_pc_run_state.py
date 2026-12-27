"""Owner-scoped queue state for a Chat PC run and its single terminal decision.

``run_open_state`` reads the queue's signals without rewriting the queue or the
Chat run. ``settle_open_pc_run`` turns those signals into one terminal Chat run
status only when the work itself has ended: every command is terminal, or the
run never reached the queue and its answer window is over. A late verified
result is still appended to the conversation, and a run cancelled by its owner
stays cancelled.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from .history_pc_answer import answer_coming
from .pc_dispatch_ttl import answer_window_ended
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

_OPEN_RUN_STATUSES = frozenset({"pending", "running"})
_OPEN_PC_RUN_ACTIONS = frozenset({
    "pc_drive_query", "pc_files_query", "pc_browser_query", "pc_command",
})
#: Runs that may hold several commands in one turn. Their result is not final
#: while the turn is still going: a failed command can be followed by another
#: command or by the model's answer.
MULTI_COMMAND_PC_RUN_ACTIONS = frozenset({
    "pc_drive_query", "pc_files_query", "pc_browser_query",
})
#: The read lanes whose failed command is reported as ``pc_read_failed``.
_PC_READ_RUN_ACTIONS = frozenset({"pc_files_query", "pc_browser_query"})


def _moment(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)


def _unconfirmed_reason(single: Any) -> str | None:
    """Why the command that ends a run can no longer be waited for, or None."""
    reason = None
    if isinstance(single, dict):
        if single.get("state") == "failed" and single.get("termination") == "no_reply":
            reason = "pc_result_unconfirmed"
        elif single.get("state") == "pending":
            expiry = _moment(single.get("expires_at"))
            if expiry is not None and datetime.now(timezone.utc) >= expiry:
                reason = (
                    "pc_result_unconfirmed" if single.get("nonce_sha256")
                    else "pc_dispatch_expired"
                )
    return reason


async def _queue_turn_ends(
    store: Any, *, user_id: str, run_id: str, rows: list[dict],
) -> bool:
    """Every command of the run belongs to a turn that is over and has no open dispatch."""
    all_reader = getattr(store, "_all", None)
    if not rows or not callable(all_reader):
        return False
    now = datetime.now(timezone.utc)
    first_reader = getattr(store, "_first", None)
    has_table = False
    if callable(first_reader):
        try:
            has_table = bool(await first_reader(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name='queue_background_dispatch'",
            ))
        except Exception:
            has_table = False
    turns: dict[str, datetime | None] = {}
    if has_table:
        try:
            loaded = await all_reader(
                "SELECT d.dispatch_id, t.turn_ends_at FROM oracle_mesh_dispatch AS d "
                "JOIN queue_background_dispatch AS t ON t.dispatch_id=d.dispatch_id "
                "WHERE d.user_id=? AND d.run_id=?",
                user_id, run_id,
            )
            turns = {
                str(item.get("dispatch_id")): _moment(item.get("turn_ends_at"))
                for item in loaded if isinstance(item, dict)
            }
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="history_pc_run_state", stage="turn_ends_read", exc=exc,
            )
            turns = {}
    for row in rows:
        dispatch_id = str(row.get("dispatch_id"))
        deadline = turns.get(dispatch_id)
        if deadline is None:
            deadline = _moment(row.get("expires_at"))
        if deadline is None or now < deadline:
            return False
    return True


async def run_open_state(store: Any, *, user_id: str, run_id: str) -> dict:
    """Find pending/failed commands and an existing queue-expiry signal.

    A multiple-command run cannot be called finished when one dispatch expires.
    The derived status only ends a browser's waiting presentation; it never
    rewrites, retries, or cancels the queue or run row.
    """

    pending = await store._first(
        "SELECT dispatch_id FROM oracle_mesh_dispatch "
        "WHERE user_id=? AND run_id=? AND state NOT IN ('done', 'failed') LIMIT 1",
        user_id, run_id,
    )
    failed = await store._first(
        "SELECT dispatch_id FROM oracle_mesh_dispatch "
        "WHERE user_id=? AND run_id=? AND state='failed' LIMIT 1",
        user_id, run_id,
    )
    single = await store._first(
        "SELECT candidate.state, candidate.nonce_sha256, "
        "candidate.expires_at, candidate.termination "
        "FROM oracle_mesh_dispatch AS candidate "
        "WHERE candidate.user_id=? AND candidate.run_id=? "
        "AND NOT EXISTS (SELECT 1 FROM oracle_mesh_dispatch AS other "
        "WHERE other.user_id=candidate.user_id AND other.run_id=candidate.run_id "
        "AND other.dispatch_id<>candidate.dispatch_id) LIMIT 1",
        user_id, run_id,
    )
    rows = []
    all_reader = getattr(store, "_all", None)
    if callable(all_reader):
        loaded = await all_reader(
            "SELECT dispatch_id, state, termination, exit_code, kind, tool_request_ref, "
            "nonce_sha256, expires_at, "
            "COALESCE(read_only, CASE WHEN kind='read' THEN 1 ELSE 0 END) AS read_only, "
            "created_at FROM oracle_mesh_dispatch WHERE user_id=? AND run_id=? ORDER BY rowid",
            user_id, run_id,
        )
        rows = [dict(row) for row in loaded if isinstance(row, dict)]
    if single is None:
        # An attachment save sends its last command after all of its parts, so
        # that one command's end is the end of the run.
        last = next((row["dispatch_id"] for row in rows if (
            ":attachment:" in str(row.get("tool_request_ref"))
            and str(row["tool_request_ref"]).endswith(":commit"))), None)
        if last is not None:
            single = await store._first(
                "SELECT state, nonce_sha256, expires_at, termination "
                "FROM oracle_mesh_dispatch WHERE user_id=? AND dispatch_id=?", user_id, last,
            )
    return {
        "pending_dispatch_id": (pending or {}).get("dispatch_id"),
        "failed_dispatch_id": (failed or {}).get("dispatch_id"),
        "result_unconfirmed_reason": _unconfirmed_reason(single),
        "dispatches": rows,
        "turn_ended": await _queue_turn_ends(
            store, user_id=user_id, run_id=run_id, rows=rows,
        ),
    }


def _dispatch_end(row: dict, now: datetime) -> str:
    """Terminal meaning of one dispatch row, or ``active`` while it can still finish."""
    if row.get("termination") == "cancelled":
        return "cancelled"
    state = row.get("state")
    if state == "done":
        return "completed"
    if state == "failed":
        return "failed"
    if state == "pending":
        expiry = _moment(row.get("expires_at"))
        if expiry is not None and now >= expiry:
            return "failed"
    return "active"


async def fail_open_pc_run(
    store: Any, *, user_id: str, run_id: str, summary: str | None = None,
) -> bool:
    """Best-effort failed terminal for a staged PC run that failed before its own notice."""
    if not isinstance(user_id, str) or not user_id or not isinstance(run_id, str) or not run_id:
        return False
    reader = getattr(store, "get_claw_run", None)
    update = getattr(store, "update_claw_run_status", None)
    if not callable(reader) or not callable(update):
        return False
    try:
        row = await reader(user_id, run_id)
        if (not isinstance(row, dict)
                or row.get("status") not in _OPEN_RUN_STATUSES
                or row.get("action") not in _OPEN_PC_RUN_ACTIONS):
            return False
        changed = await update(user_id, run_id, "failed")
        return bool(changed)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="history_pc_run_state", stage="fail_open_run", exc=exc,
        )
        return False


async def settle_open_pc_run(
    store: Any, *, user_id: str, run_id: str, run_row: Any = None,
) -> str | None:
    """Decide the one terminal status of an open PC run from its queue evidence.

    A multi-command run closes only after its turn has ended: a failed command
    may be followed by another command or by the model's answer in the same
    turn. A single-command ``pc_command`` run and an owner's own ``cancelled``
    keep closing as soon as their queue evidence is terminal. ``run_row`` lets
    a caller that already holds the listed row reuse it instead of reading it
    again.

    Returns the new status when this call closed the run; ``None`` keeps it open
    or leaves a store without queue state untouched.
    """
    if not isinstance(user_id, str) or not user_id or not isinstance(run_id, str) or not run_id:
        return None
    reader = getattr(store, "get_claw_run", None)
    first_reader = getattr(store, "_first", None)
    state_reader = getattr(store, "get_oracle_mesh_run_open_state", None)
    if not callable(first_reader) or not callable(state_reader):
        return None
    if isinstance(run_row, dict):
        row = run_row
    elif callable(reader):
        try:
            row = await reader(user_id, run_id)
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="history_pc_run_state", stage="settle_read_run", exc=exc,
            )
            return None
    else:
        return None
    if (not isinstance(row, dict)
            or row.get("status") not in _OPEN_RUN_STATUSES
            or row.get("action") not in _OPEN_PC_RUN_ACTIONS):
        return None
    action = row.get("action")
    waits_turn_end = action in MULTI_COMMAND_PC_RUN_ACTIONS
    try:
        state = await state_reader(user_id=user_id, run_id=run_id)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="history_pc_run_state", stage="settle_read_state", exc=exc,
        )
        return None
    if not isinstance(state, dict) or not isinstance(state.get("dispatches"), list):
        return None
    rows = [dict(item) for item in state["dispatches"] if isinstance(item, dict)]
    now = datetime.now(timezone.utc)
    decision: str | None = None
    summary: str | None = None
    # The screen left, the Engine did not: its next command or its answer is still to come.
    coming = waits_turn_end and answer_coming(row, now=now)
    if not rows:
        if coming or not answer_window_ended(row, now=now.timestamp()):
            return None
        # A listed row with no queue dispatch: the queue has confirmed that
        # no command was ever sent. Only then, and only after the answer
        # window is over, does the list path close it as failed. A queue read
        # failure or a malformed answer leaves it open (state_reader already
        # returned None above).
        decision = "failed"
    else:
        ends = [_dispatch_end(item, now) for item in rows]
        if "active" in ends:
            return None
        turn_ended = bool(state.get("turn_ended")) and not coming
        if "failed" in ends:
            if waits_turn_end and not turn_ended:
                return None
            decision = "failed"
            if (action in _PC_READ_RUN_ACTIONS
                    and any(item.get("state") == "failed" for item in rows)):
                summary = "pc_read_failed"
        elif "cancelled" in ends:
            decision = "cancelled"
        else:
            if not turn_ended:
                return None
            candidate = row.get("result_summary")
            if isinstance(candidate, str) and candidate:
                decision = "completed"
                summary = candidate
            else:
                decision = "failed"
    try:
        if decision == "completed":
            if not isinstance(summary, str) or not summary:
                return None
            sealed = await store.seal_run_terminal(
                user_id=user_id, run_id=run_id, summary=summary, status="completed",
            )
            return "completed" if sealed else None
        if decision in ("failed", "cancelled"):
            update = getattr(store, "update_claw_run_status", None)
            if not callable(update):
                return None
            changed = await update(user_id, run_id, decision, result_summary=summary)
            return decision if changed else None
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="history_pc_run_state", stage="settle_write", exc=exc,
        )
        return None
    return None


__all__ = [
    "MULTI_COMMAND_PC_RUN_ACTIONS", "fail_open_pc_run", "run_open_state", "settle_open_pc_run",
]

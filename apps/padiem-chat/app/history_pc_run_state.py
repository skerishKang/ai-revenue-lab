"""Owner-scoped queue end signals for a Chat run after its response window.

Read only. Returning an unconfirmed reason does not seal the durable Chat run;
a late authenticated PC result retains the authority to complete it.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any


def _unconfirmed_reason(single: Any) -> str | None:
    """Why the command that ends a run can no longer be waited for, or None."""
    reason = None
    if isinstance(single, dict):
        if single.get("state") == "failed" and single.get("termination") == "no_reply":
            reason = "pc_result_unconfirmed"
        elif single.get("state") == "pending":
            try:
                timestamp = single.get("expires_at")
                expiry = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
                if expiry.tzinfo is None:
                    expiry = expiry.replace(tzinfo=timezone.utc)
            except (AttributeError, TypeError, ValueError):
                expiry = None
            if expiry is not None and datetime.now(timezone.utc) >= expiry:
                reason = (
                    "pc_result_unconfirmed" if single.get("nonce_sha256")
                    else "pc_dispatch_expired"
                )
    return reason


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
    }

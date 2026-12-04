"""Owner-scoped queue end signals for a Chat run after its response window.

Read only. Returning an unconfirmed reason does not seal the durable Chat run;
a late authenticated PC result retains the authority to complete it.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any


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
    return {
        "pending_dispatch_id": (pending or {}).get("dispatch_id"),
        "failed_dispatch_id": (failed or {}).get("dispatch_id"),
        "result_unconfirmed_reason": reason,
    }

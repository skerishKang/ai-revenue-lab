"""A Chat turn's own PC work is not started after that turn has ended (#7841, #9124).

A dispatch staged by a Chat PC turn is stamped with the instant that turn ends
(``turn_ends_at``, the ``expires_at`` the turn's remaining budget gave it). The first claim
re-bases ``expires_at`` so waiting in a PC's line does not eat a job's time, but that must
not let a PC that wakes up after the conversation is over run what the conversation asked
for, read or write. While the turn is alive the row waits as long as it takes; once it has
ended and nobody claimed it, it is settled as ``failed`` with the termination
``skipped_turn_ended``. Work with no turn behind it (a job a tool agent started) is never
stamped and never skipped by time. A row that has been claimed is not touched here.
"""
from __future__ import annotations

from app.history import _changed_rows, _now_iso

SKIPPED_TURN_ENDED = "skipped_turn_ended"

#: True for a row that may still be started: it is not turn-bound, its turn is alive, or it
#: was claimed already. One placeholder: the current instant. ``candidate`` is the dispatch row.
TURN_NOT_ENDED_SQL = (
    "(candidate.nonce_sha256 IS NOT NULL OR NOT EXISTS ("
    "SELECT 1 FROM queue_background_dispatch AS turn "
    "WHERE turn.dispatch_id=candidate.dispatch_id "
    "AND turn.turn_ends_at IS NOT NULL AND turn.turn_ends_at<=?))"
)

_SETTLE_SQL = (
    "UPDATE oracle_mesh_dispatch SET state='failed', termination=? "
    "WHERE state='pending' AND nonce_sha256 IS NULL "
    "AND EXISTS (SELECT 1 FROM queue_background_dispatch AS turn "
    "WHERE turn.dispatch_id=oracle_mesh_dispatch.dispatch_id "
    "AND turn.turn_ends_at IS NOT NULL AND turn.turn_ends_at<=?)"
)


async def settle_turn_ended(store, *, dispatch_id=None) -> int:
    """End the unclaimed turn-bound rows whose turn is over (one named row, or all)."""
    sql, values = _SETTLE_SQL, [SKIPPED_TURN_ENDED, _now_iso()]
    if dispatch_id is not None:
        sql += " AND dispatch_id=?"
        values.append(dispatch_id)
    changed = _changed_rows(await store.db.prepare(sql).bind(*values).run())
    if changed:
        wake = getattr(store, "_wake_result_waiters", None)
        if callable(wake):
            wake()
    return changed

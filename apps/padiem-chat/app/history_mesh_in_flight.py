"""Which of one owner's PC dispatches are still unfinished, by the lane's own columns (#9315).

The connector retention pass must leave a conversation alone while one of its
runs is really unfinished. The run row cannot say that: a run whose command
ended without anyone reading the end keeps saying ``pending`` or ``running``
for good. The dispatch row can, from the columns the lane already writes:

* still waiting to be handed out (no nonce yet);
* handed out and its deadline not reached, so the claim may be renewed, a read
  may be handed out again, and its answer is expected;
* handed out with a live lease, however long it has been running;
* an answer arrived and is being stored (``received``, ``store_failed``).

What is left out is a row in a final state, and a handed-out row whose deadline
passed and whose lease ran out: the lane no longer offers it and no longer
holds it for anyone.

This only reads. The answer carries ids and nothing a command, a path or a
result contained. More rows than the cap is reported as an incomplete answer,
which a caller must treat as not knowing.
"""
from __future__ import annotations

from typing import Any, Awaitable, Callable

from .history_errors import HistoryError
from .history_text import _now_iso

#: The name the store method carries on both sides of the queue boundary.
IN_FLIGHT_METHOD = "oracle_mesh_owner_in_flight"

#: One owner has a handful of PC commands unfinished at a time. An answer longer
#: than this is not a list anyone should act on, so it is reported incomplete.
IN_FLIGHT_ROWS = 500  # tier-limit-keep: 4 진행 중 명령 조회 행 수(넘으면 불완전 표시)

_IN_FLIGHT_SQL = (
    "SELECT run_id, dispatch_id FROM oracle_mesh_dispatch "
    "WHERE user_id=? AND state NOT IN ('done','failed') "
    "AND (state<>'pending' OR nonce_sha256 IS NULL OR expires_at>? "
    "OR (claimed_until IS NOT NULL AND claimed_until>?)) "
    "ORDER BY created_at, dispatch_id LIMIT ?"
)


async def owner_in_flight(
    all_rows: Callable[..., Awaitable[list[dict[str, Any]]]], user_id: str,
) -> dict[str, Any]:
    """``{"complete": bool, "dispatches": [{"run_id", "dispatch_id"}, ...]}`` for one owner."""
    if not isinstance(user_id, str) or not user_id:
        raise HistoryError("user_id is required")
    now = _now_iso()
    rows = await all_rows(_IN_FLIGHT_SQL, user_id, now, now, IN_FLIGHT_ROWS + 1)
    listed = [row for row in rows or [] if isinstance(row, dict)]
    return {
        "complete": len(listed) <= IN_FLIGHT_ROWS,
        "dispatches": [
            {"run_id": row.get("run_id"), "dispatch_id": row.get("dispatch_id")}
            for row in listed[:IN_FLIGHT_ROWS]
        ],
    }

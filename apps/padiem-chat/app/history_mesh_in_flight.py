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
result contained. The rows are read one page at a time, oldest first, and a
short page ends the read, so no count of rows cuts the answer (#9097).
"""
from __future__ import annotations

from typing import Any, Awaitable, Callable

from .history_errors import HistoryError
from .history_text import _now_iso

#: The name the store method carries on both sides of the queue boundary.
IN_FLIGHT_METHOD = "oracle_mesh_owner_in_flight"

#: Rows per read: the size of one read's batch, which bounds the response and the
#: memory held at once. It is not a count of unfinished commands; the next page
#: is asked for while a page comes back full.
IN_FLIGHT_PAGE_ROWS = 500  # tier-limit-keep: 4 한 번 읽는 행 묶음(응답·메모리 크기), 개수 상한 아님

_IN_FLIGHT_WHERE = (
    "FROM oracle_mesh_dispatch INDEXED BY idx_oracle_mesh_dispatch_state_expiry "
    "WHERE user_id=? AND state IN ('pending','received','store_failed') "
    "AND (state<>'pending' OR nonce_sha256 IS NULL OR expires_at>? "
    "OR (claimed_until IS NOT NULL AND claimed_until>?))"
)
_IN_FLIGHT_FIRST_SQL = (
    "SELECT run_id, dispatch_id, created_at " + _IN_FLIGHT_WHERE
    + " ORDER BY created_at, dispatch_id LIMIT ?"
)
_IN_FLIGHT_NEXT_SQL = (
    "SELECT run_id, dispatch_id, created_at " + _IN_FLIGHT_WHERE
    + " AND (created_at>? OR (created_at=? AND dispatch_id>?))"
    + " ORDER BY created_at, dispatch_id LIMIT ?"
)


async def owner_in_flight(
    all_rows: Callable[..., Awaitable[list[dict[str, Any]]]], user_id: str,
) -> dict[str, Any]:
    """``{"complete": True, "dispatches": [{"run_id", "dispatch_id"}, ...]}`` for one owner."""
    if not isinstance(user_id, str) or not user_id:
        raise HistoryError("user_id is required")
    now = _now_iso()
    dispatches: list[dict[str, Any]] = []
    after: tuple[str, str] | None = None
    while True:
        if after is None:
            rows = await all_rows(_IN_FLIGHT_FIRST_SQL, user_id, now, now, IN_FLIGHT_PAGE_ROWS)
        else:
            created_at, dispatch_id = after
            rows = await all_rows(
                _IN_FLIGHT_NEXT_SQL, user_id, now, now,
                created_at, created_at, dispatch_id, IN_FLIGHT_PAGE_ROWS,
            )
        page = list(rows or [])
        dispatches.extend(
            {"run_id": row.get("run_id"), "dispatch_id": row.get("dispatch_id")}
            for row in page if isinstance(row, dict)
        )
        if len(page) < IN_FLIGHT_PAGE_ROWS:
            return {"complete": True, "dispatches": dispatches}
        last = page[-1]
        if (not isinstance(last, dict) or not isinstance(last.get("created_at"), str)
                or not isinstance(last.get("dispatch_id"), str)):
            raise HistoryError("in-flight page has no readable cursor")
        if after == (last["created_at"], last["dispatch_id"]):
            raise HistoryError("in-flight cursor did not advance")
        after = (last["created_at"], last["dispatch_id"])

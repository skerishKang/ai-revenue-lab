"""#9422: one guarded queue transition for a pre-epoch claimed dispatch.

Kept separately from the bounded Mesh history store; no new table or
schema migration is introduced.
"""
from __future__ import annotations

from .history_errors import HistoryError
from .history_rows import _changed_rows


async def fail_unconfirmed_pending(store, dispatch_id: str) -> bool:
    """Close only a previously claimed, still-pending dispatch.

    Retain its nonce as an audit receipt; never turn a completed, received,
    unclaimed or already failed dispatch into a new execution.
    """
    if not isinstance(dispatch_id, str) or not dispatch_id:
        raise HistoryError("dispatch_id is required")
    written = await store._run(
        "UPDATE oracle_mesh_dispatch SET state='failed', "
        "termination='unconfirmed', exit_code=NULL "
        "WHERE dispatch_id=? AND state='pending' "
        "AND nonce_sha256 IS NOT NULL",
        dispatch_id,
    )
    return _changed_rows(written) == 1

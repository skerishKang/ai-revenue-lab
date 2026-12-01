"""One owned command receipt, read when a request is retried."""
from __future__ import annotations


async def run_command(store, user_id, run_id, command_id, request_fingerprint=None):
    """Whether one command was dispatched by this owner inside this run.

    With ``request_fingerprint`` the same row also says whether that private input
    comparison matched, so a retry can tell a replay from a different input.
    """
    if request_fingerprint is not None:
        row = await store._first(
            "SELECT user_id, dispatch_id, (request_fingerprint = ?) AS receipt_matched "
            "FROM oracle_mesh_dispatch WHERE user_id=? AND run_id=? AND command_id=? LIMIT 1",
            request_fingerprint, user_id, run_id, command_id,
        )
        return store._verified(row, user_id)
    row = await store._first(
        "SELECT user_id, dispatch_id FROM oracle_mesh_dispatch "
        "WHERE user_id=? AND run_id=? AND command_id=? LIMIT 1",
        user_id, run_id, command_id,
    )
    return store._verified(row, user_id)

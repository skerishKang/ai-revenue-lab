"""Who holds and who waits for one PC's command console - a read-only view.

The line is the rows the queue's own command slot already orders: commands that are not
read-only, for one owner and one PC, either claimed and holding the console (a stopped one
holds it until the PC ends it) or waiting unclaimed in the order they were staged. A waiting
command the owner stopped is already settled and is not in the line. This module only reads. It adds no limit on how
long the line may be, and an answer never carries a command, a path or any other row
content: only the kind of work and the instants.
"""
from __future__ import annotations

import json

from padiem_ai_core.pc_action_verification import FILE_MUTATION_OPERATIONS

from app.history import HistoryError, _now_iso
from app.pc_user_parallel_capability import parallel_user_sql

_LINE_SQL = (
    "SELECT d.dispatch_id, d.created_at, d.nonce_sha256 IS NOT NULL AS claimed, "
    "b.job_operation_json, b.claimed_at, " + parallel_user_sql("d") + " AS parallel "
    "FROM oracle_mesh_dispatch AS d "
    "LEFT JOIN queue_background_dispatch AS b ON b.dispatch_id=d.dispatch_id "
    "WHERE d.user_id=? AND d.device_id=? AND d.state='pending' AND d.kind='command' "
    "AND COALESCE(d.read_only,0)=0 "
    "AND (d.nonce_sha256 IS NULL OR (d.claimed_until>? AND COALESCE(b.console_released,0)=0)) "
    "ORDER BY (d.nonce_sha256 IS NULL), d.created_at, d.dispatch_id"
)
_JOB_SQL = (
    "SELECT d.dispatch_id, d.state, d.created_at, d.nonce_sha256 IS NOT NULL AS claimed, "
    "b.job_operation_json, b.claimed_at, " + parallel_user_sql("d") + " AS parallel "
    "FROM oracle_mesh_dispatch AS d "
    "LEFT JOIN queue_background_dispatch AS b ON b.dispatch_id=d.dispatch_id "
    "WHERE d.dispatch_id=? AND d.user_id=? AND d.device_id=?"
)

_FILE_READS = frozenset({"read", "list", "search", "read_chunk"})


def line_kind(operation_json) -> str:
    """The kind of work, from a fixed vocabulary; never anything the operation carried."""
    try:
        operation = json.loads(operation_json) if isinstance(operation_json, str) else None
    except ValueError:
        operation = None
    op = operation.get("op") if isinstance(operation, dict) else None
    if op == "shell":
        return "shell"
    if op == "session":
        return "session"
    if op == "browser_act":
        return "browser"
    if op in _FILE_READS:
        return "file_read"
    if isinstance(op, str) and op in FILE_MUTATION_OPERATIONS:
        return "file_write"
    return "command"


def _entry(row, *, state: str) -> dict:
    return {
        "dispatch_id": row["dispatch_id"], "kind": line_kind(row["job_operation_json"]),
        "state": state, "queued_at": row["created_at"], "started_at": row["claimed_at"],
        "parallel": bool(row["parallel"]),
    }


def _text(value, name: str) -> str:
    if not isinstance(value, str) or not value:
        raise HistoryError(name + " is required")
    return value


async def device_line(store, *, user_id, device_id, dispatch_id=None) -> dict:
    """The line on one of an owner's PCs and, if named, where one of its jobs stands.

    ``line`` lists the console holder first, then the waiting commands in staging order.
    ``job`` is the named dispatch (queued, running or finished) or None when it is not
    this owner's on this PC.
    """
    _text(user_id, "user_id")
    _text(device_id, "device_id")
    if dispatch_id is not None:
        _text(dispatch_id, "dispatch_id")
    now = _now_iso()
    rows = await store.db.prepare(_LINE_SQL).bind(user_id, device_id, now).all()
    line = [_entry(row, state="running" if row["claimed"] else "queued") for row in rows]
    job = None
    if dispatch_id is not None:
        row = await store.db.prepare(_JOB_SQL).bind(dispatch_id, user_id, device_id).first()
        if row is not None:
            if row["state"] != "pending":
                state = "finished"
            else:
                state = "running" if row["claimed"] else "queued"
            job = _entry(row, state=state)
    return {"as_of": now, "line": line, "job": job}

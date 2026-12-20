"""A conversation run that has ended never hands its PC work to a PC.

The queue does not own conversation rows; it learns that a run ended through
``settle_oracle_mesh_dispatches_for_ended_run`` (the Chat side calls it after
the run row closes).  The fact is kept in ``queue_ended_runs`` beside the
dispatch and, in the same savepoint, every still-pending row of that run is
settled as ``failed`` with ``skipped_turn_ended``.  A row already claimed is
not touched: once a PC has it, the ordinary result path decides what happened.

A dispatch the server stages without a conversation run is never stamped with
``run_must_be_open`` and has no marker row, so it keeps its old behaviour.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from app.history import HistoryError, _changed_rows, _iso, _now_iso

SKIPPED_TURN_ENDED = "skipped_turn_ended"

#: True for a candidate row whose linked conversation run has not been marked ended.
RUN_NOT_ENDED_SQL = (
    "NOT (COALESCE((SELECT b.conversation_run FROM queue_background_dispatch AS b "
    "WHERE b.dispatch_id=candidate.dispatch_id),1)=1 AND EXISTS ("
    "SELECT 1 FROM queue_ended_runs AS ended "
    "WHERE ended.user_id=candidate.user_id AND ended.run_id=candidate.run_id))"
)

_SETTLE_SQL = (
    "UPDATE oracle_mesh_dispatch SET state='failed', termination=? "
    "WHERE state='pending' AND nonce_sha256 IS NULL "
    "AND COALESCE((SELECT b.conversation_run FROM queue_background_dispatch AS b "
    "WHERE b.dispatch_id=oracle_mesh_dispatch.dispatch_id),1)=1 "
    "AND EXISTS (SELECT 1 FROM queue_ended_runs AS ended "
    "WHERE ended.user_id=oracle_mesh_dispatch.user_id "
    "AND ended.run_id=oracle_mesh_dispatch.run_id)"
)


#: One day: 24 times the longest allowed dispatch lifetime (3600 s), so every
#: pending row an ended-run marker could still settle is long expired; older
#: markers only occupy space.
_ENDED_RUN_RETENTION = timedelta(days=1)


async def prune_ended_runs(store, *, now=None) -> int:
    """Delete ended-run markers whose dispatch lifetime has long passed."""
    moment = now or datetime.now(timezone.utc)
    cutoff = _iso(moment - _ENDED_RUN_RETENTION)
    result = await store.db.prepare(
        "DELETE FROM queue_ended_runs WHERE ended_at<?"
    ).bind(cutoff).run()
    return _changed_rows(result)


async def run_has_ended(store, *, user_id, run_id) -> bool:
    if not isinstance(user_id, str) or not user_id or not isinstance(run_id, str) or not run_id:
        return False
    try:
        row = await store.db.prepare(
            "SELECT 1 FROM queue_ended_runs WHERE user_id=? AND run_id=?"
        ).bind(user_id, run_id).first()
    except Exception:
        return False
    return row is not None


async def settle_ended_runs(store, *, dispatch_id=None) -> int:
    """Close the unclaimed rows whose run has ended (one named row, or all)."""
    sql, values = _SETTLE_SQL, [SKIPPED_TURN_ENDED]
    if dispatch_id is not None:
        sql += " AND dispatch_id=?"
        values.append(dispatch_id)
    return _changed_rows(await store.db.prepare(sql).bind(*values).run())


async def record_run_ended(store, *, user_id, run_id) -> int:
    """Remember that one conversation run ended and settle its pending rows."""
    if not isinstance(user_id, str) or not user_id:
        raise HistoryError("user_id is required")
    if not isinstance(run_id, str) or not run_id:
        raise HistoryError("run_id is required")
    connection = store.db.connection
    connection.execute("SAVEPOINT queue_run_ended_settle")
    try:
        await store.db.prepare(
            "INSERT OR IGNORE INTO queue_ended_runs(user_id, run_id, ended_at) "
            "VALUES (?,?,?)"
        ).bind(user_id, run_id, _now_iso()).run()
        settled = await settle_ended_runs(store)
        connection.execute("RELEASE SAVEPOINT queue_run_ended_settle")
    except BaseException:
        connection.execute("ROLLBACK TO SAVEPOINT queue_run_ended_settle")
        connection.execute("RELEASE SAVEPOINT queue_run_ended_settle")
        raise
    return settled


def closed_dispatch_row(arguments, *, background=False):
    """The closed-row answer in the normal dispatch projection shape."""
    now = _now_iso()
    expires = arguments.get("expires_at") or (
        datetime.now(timezone.utc) + timedelta(minutes=15)
    ).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    row = {
        "dispatch_id": "dsp_" + uuid.uuid4().hex,
        "user_id": arguments.get("user_id"),
        "run_id": arguments.get("run_id"),
        "command_id": arguments.get("command_id"),
        "tool_request_ref": arguments.get("tool_request_ref"),
        "request_id": arguments.get("request_id"),
        "revision_ref": arguments.get("revision_ref"),
        "evidence_ref": arguments.get("evidence_ref"),
        "request_fingerprint": arguments.get("request_fingerprint"),
        "account_ref": arguments.get("account_ref"),
        "workspace_ref": arguments.get("workspace_ref"),
        "device_id": arguments.get("device_id"),
        "binding_ref": arguments.get("binding_ref"),
        "node_ref": arguments.get("node_ref"),
        "root_ref": arguments.get("root_ref"),
        "path_relative": arguments.get("path_relative"),
        "file_path": arguments.get("file_path"),
        "kind": arguments.get("kind", "read"),
        "command_text": arguments.get("command_text"),
        "nonce_sha256": None,
        "state": "failed",
        "termination": SKIPPED_TURN_ENDED,
        "exit_code": None,
        "result_sha256": None,
        "result_bytes": None,
        "expires_at": expires,
        "created_at": now,
        "user_mode": 1 if arguments.get("user_mode") is True else 0,
    }
    if arguments.get("share_roots"):
        row["share_roots"] = list(arguments["share_roots"])
    if background:
        row["background"] = True
        row["owner_ref"] = arguments.get("user_id")
    return row

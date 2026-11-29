"""A response timeout cannot change the job's queue lane or lose its evidence."""

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys

import pytest

QUEUE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(QUEUE), str(QUEUE.parent / "padiem-chat")]
import schema
from app.d1_sqlite import SqliteD1, connect
from app.history import HistoryError
from background_history import QueueHistoryStore
from service import _forwarded_run_ownership


@pytest.mark.parametrize("operation", [
    {"op": "write", "path": "notes.txt", "expected_bytes": 5, "expected_sha256": "e" * 64,
     "mode": "append"},
    {"op": "edit", "path": "notes.txt", "edit": True},
    {"op": "mkdir", "path": "notes"}, {"op": "delete", "path": "notes.txt"},
    {"op": "move", "path": "notes.txt", "destination": "archive.txt"},
    {"op": "browser_act", "action": "click"},
])
def test_owned_foreground_operation_survives_reopen_and_stays_immutable(tmp_path, operation):
    database = str(tmp_path / "queue.sqlite3")
    expires = datetime.now(timezone.utc) + timedelta(minutes=5)
    fields = dict(user_id="owner", run_id="run_job", command_id="cmd_job",
                  tool_request_ref="tool_job", request_id="request_job", revision_ref="revision_job",
                  evidence_ref=None, request_fingerprint="c" * 64, account_ref="account",
                  workspace_ref="workspace", device_id="dev_" + "d" * 24, binding_ref=None,
                  node_ref="node_job", root_ref="root_job", path_relative="command", file_path="command",
                  expires_at=expires.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
                  kind="command", command_text="fixture", job_operation=operation)
    connection = connect(database)
    try:
        schema.apply(connection)
        store = QueueHistoryStore(SqliteD1(connection), run_ownership=_forwarded_run_ownership)
        staged = asyncio.run(store.create_oracle_mesh_dispatch(**fields))
    finally:
        connection.close()

    connection = connect(database)
    try:
        store = QueueHistoryStore(SqliteD1(connection), run_ownership=_forwarded_run_ownership)
        job = staged["dispatch_id"]
        private = asyncio.run(store.get_pc_output_dispatch_for_owner(user_id="owner", dispatch_id=job))
        assert private["job_operation"] == operation and not private.get("background")
        assert asyncio.run(store.get_pc_output_dispatch_for_owner(user_id="someone", dispatch_id=job)) is None
        pending = asyncio.run(store.oldest_pending_oracle_mesh_dispatch())
        assert "job_operation" not in pending and not pending.get("background")
        changed = {"action": "type"} if operation["op"] == "browser_act" else {"path": "changed"}
        with pytest.raises(HistoryError, match="operation changed"):
            asyncio.run(store.create_oracle_mesh_dispatch(**{
                **fields, "job_operation": {**operation, **changed}}))
    finally:
        connection.close()

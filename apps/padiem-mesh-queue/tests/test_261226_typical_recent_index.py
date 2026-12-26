"""The PC console's typical duration read walks the newest commands and uses its index.

#261226: the read ordered by a column on the joined background table, which forced a
temporary sort over every finished command. It now orders by the dispatch's own
created_at, and the new ``(user_id, device_id, created_at)`` index serves the order.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
CHAT = ROOT.parents[1] / "apps" / "padiem-chat"
sys.path.insert(0, str(CHAT))
sys.path.insert(0, str(ROOT))

from app.d1_sqlite import SqliteD1  # noqa: E402
from background_history import QueueHistoryStore  # noqa: E402
from command_line import _TYPICAL_SQL, typical_seconds  # noqa: E402
from schema import MIGRATION_DIR, apply  # noqa: E402

OWNER = "owner-a"
NOW = datetime.now(timezone.utc)
INDEX = "idx_oracle_mesh_dispatch_device_recent"
MIGRATION = "186_oracle_mesh_dispatch_device_recent.sql"


def _iso(moment):
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _run(coroutine):
    return asyncio.run(asyncio.wait_for(coroutine, 15))


@pytest.fixture
def queue():
    db = sqlite3.connect(":memory:", isolation_level=None)
    db.row_factory = sqlite3.Row
    apply(db)
    try:
        yield db
    finally:
        db.close()


def _stage(db, number, *, seconds_ago=0.0, user=OWNER, device="device-a",
           state="pending", termination="exited", ran=1):
    created = NOW - timedelta(seconds=seconds_ago)
    dispatch_id = "dsp_" + format(number, "032x")
    db.execute(
        "INSERT INTO oracle_mesh_dispatch (dispatch_id, user_id, run_id, command_id, "
        "tool_request_ref, request_id, revision_ref, evidence_ref, request_fingerprint, "
        "account_ref, workspace_ref, device_id, binding_ref, node_ref, root_ref, "
        "path_relative, file_path, kind, command_text, state, expires_at, created_at, "
        "read_only, termination) VALUES (" + ",".join("?" * 24) + ")",
        (dispatch_id, user, "run-" + str(number), "cmd-" + str(number), "tool-" + str(number),
         "req-" + str(number), "rev-" + str(number), "evid-" + str(number),
         "fingerprint-" + str(number), "acct-a", "ws-a", device, "bind-a", "node-a", "C:",
         "a.txt", "C:/a.txt", "command", "echo", state, _iso(created + timedelta(seconds=600)),
         _iso(created), 0, termination),
    )
    db.execute(
        "INSERT INTO queue_background_dispatch (dispatch_id, background, claimed_at, finished_at) "
        "VALUES (?,?,?,?)",
        (dispatch_id, 0, _iso(created + timedelta(seconds=1)),
         _iso(created + timedelta(seconds=1 + ran))),
    )
    return dispatch_id


def _typical(db):
    return _run(typical_seconds(QueueHistoryStore(SqliteD1(db)), user_id=OWNER,
                                device_id="device-a"))


def test_the_typical_duration_uses_only_the_newest_finished_commands(queue):
    _stage(queue, 1, seconds_ago=400_000, state="done", ran=9000)
    for number in range(2, 202):
        _stage(queue, number, seconds_ago=100_000 - number, state="done", ran=20)
    assert _typical(queue) == 20


def test_cancelled_unexecuted_other_owner_and_other_pc_commands_are_left_out(queue):
    _stage(queue, 10, seconds_ago=100, state="done", ran=10)
    _stage(queue, 11, seconds_ago=99, state="done", ran=30)
    _stage(queue, 12, seconds_ago=98, state="failed", termination="cancelled", ran=5000)
    _stage(queue, 13, seconds_ago=97, state="failed", termination="not_executed", ran=6000)
    _stage(queue, 14, seconds_ago=96, state="done", ran=7000, user="owner-b")
    _stage(queue, 15, seconds_ago=95, state="done", ran=8000, device="device-b")
    assert _typical(queue) == 20


def test_the_plan_uses_the_new_index_and_has_no_temporary_sort(queue):
    plan = queue.execute(
        "EXPLAIN QUERY PLAN " + _TYPICAL_SQL, (OWNER, "device-a", 200)).fetchall()
    details = " | ".join(str(row[3]) for row in plan)
    assert INDEX in details
    assert "USE TEMP B-TREE FOR ORDER BY" not in details


def test_the_index_migration_can_run_twice(queue):
    statement = (MIGRATION_DIR / MIGRATION).read_text(encoding="utf-8")
    queue.execute(statement)
    queue.execute(statement)
    found = queue.execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE type='index' AND name=?", (INDEX,)).fetchone()[0]
    assert found == 1

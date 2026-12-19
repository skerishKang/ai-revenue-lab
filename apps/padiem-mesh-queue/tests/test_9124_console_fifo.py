"""#9124 item 3 - one physical PC's command line is a FIFO.

Same PC command commands (system, user-mode, background, edit, write) are handed
out in acceptance order, one at a time. A light read (file read, list, search
page, range read) beside them does not wait, and it is not a command.

Uses the production QueueHistoryStore on real SQLite statements. No network, no
clock beyond ISO instants staged in the rows, no import from another test module.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
import sqlite3
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
CHAT = ROOT.parents[1] / "apps" / "padiem-chat"
sys.path.insert(0, str(CHAT))
sys.path.insert(0, str(ROOT))

from app.d1_sqlite import SqliteD1  # noqa: E402
from background_history import QueueHistoryStore  # noqa: E402
from schema import apply  # noqa: E402

OWNER = "owner-a"
SHELL = {"op": "shell", "detached": False}
SESSION = {"op": "session"}
EDIT = {"op": "write_file", "path": "C:/work/a.txt"}
READ = {"op": "read", "path": "C:/work/a.txt"}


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
        yield db, QueueHistoryStore(SqliteD1(db))
    finally:
        db.close()


def _stage(db, number, *, user=OWNER, device="device-a", node="node-a", read_only=False,
           seconds_ago=0.0, operation=None, kind="command"):
    created = datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)
    dispatch_id = "dsp_" + format(number, "032x")
    db.execute(
        "INSERT INTO oracle_mesh_dispatch (dispatch_id, user_id, run_id, "
        "command_id, tool_request_ref, request_id, revision_ref, evidence_ref, "
        "request_fingerprint, account_ref, workspace_ref, device_id, binding_ref, "
        "node_ref, root_ref, path_relative, file_path, kind, command_text, state, "
        "expires_at, created_at, read_only) VALUES (" + ",".join("?" * 23) + ")",
        (dispatch_id, user, "run-" + str(number), "cmd-" + str(number),
         "tool-" + str(number), "req-" + str(number), "rev-" + str(number),
         "evid-" + str(number), "fingerprint-" + str(number),
         "acct-a", "ws-a", device, "bind-a", node, "C:", "private.txt",
         "C:/work/private.txt", kind, "command-" + str(number), "pending",
         _iso(created + timedelta(seconds=600)), _iso(created), int(read_only)),
    )
    db.execute(
        "INSERT INTO queue_background_dispatch (dispatch_id, background, job_operation_json) VALUES (?,?,?)",
        (dispatch_id, 1 if operation else 0, json.dumps(operation) if operation else None),
    )
    return dispatch_id


def _claim(store, dispatch_id):
    assert _run(store.claim_oracle_mesh_dispatch(dispatch_id=dispatch_id, nonce_sha256="nonce-" + dispatch_id))


def _oldest(store, *, short_only=False):
    row = _run(store.oldest_pending_oracle_mesh_dispatch(short_only=short_only))
    return row["dispatch_id"] if row is not None else None


def _finish(db, dispatch_id, what="done"):
    db.execute("UPDATE oracle_mesh_dispatch SET state=?, nonce_sha256=NULL, claimed_until=NULL "
               "WHERE dispatch_id=?", (what, dispatch_id))


def test_commands_of_one_pc_run_one_at_a_time_in_acceptance_order(queue):
    db, store = queue
    first = _stage(db, 1, seconds_ago=90, operation=SHELL)
    second = _stage(db, 2, seconds_ago=60, operation=SESSION)
    third = _stage(db, 3, seconds_ago=30, operation=EDIT)
    # Each acceptance is answered at once with its job_id; the line is the order.
    assert _oldest(store) == first
    _claim(store, first)
    assert _oldest(store) is None
    _finish(db, first)
    assert _oldest(store) == second
    _claim(store, second)
    assert _oldest(store) is None
    _finish(db, second)
    assert _oldest(store) == third


def test_a_later_command_never_jumps_a_waiting_command(queue):
    db, store = queue
    first = _stage(db, 11, seconds_ago=90, operation=SHELL)
    second = _stage(db, 12, seconds_ago=60, operation=SHELL)
    third = _stage(db, 13, seconds_ago=30, operation=SHELL)
    _claim(store, first)
    _finish(db, first)
    # Try the newest first, as a poll that skipped the older row would.
    assert not _run(store.claim_oracle_mesh_dispatch(dispatch_id=third, nonce_sha256="nonce-x"))
    assert _oldest(store) == second


def test_executor_user_mode_commands_cannot_jump_by_id(queue):
    db, store = queue
    first = _stage(db, 14, seconds_ago=60, operation=SHELL)
    second = _stage(db, 15, seconds_ago=30, operation=SHELL)
    db.execute("UPDATE oracle_mesh_dispatch SET user_mode=1 WHERE dispatch_id IN (?,?)", (first, second))
    assert not _run(store.claim_oracle_mesh_dispatch(dispatch_id=second, nonce_sha256="nonce-later"))
    _claim(store, first)
    _finish(db, first)
    _claim(store, second)


def test_a_light_read_beside_a_long_quiet_command_does_not_wait(queue):
    db, store = queue
    first = _stage(db, 21, seconds_ago=90, operation=SHELL)
    _stage(db, 22, seconds_ago=60, operation=SHELL)
    light = _stage(db, 23, seconds_ago=10, operation=READ, read_only=True, kind="read")
    _claim(store, first)
    # The light read is handed out beside the running command; the queued command waits.
    assert _oldest(store, short_only=True) == light
    assert _oldest(store) == light


def test_commands_on_another_pc_run_beside(queue):
    db, store = queue
    first = _stage(db, 31, seconds_ago=90, operation=SHELL)
    other_pc = _stage(db, 32, seconds_ago=80, device="device-b", node="node-b", operation=SHELL)
    _stage(db, 33, seconds_ago=70, operation=SHELL)
    _claim(store, first)
    assert _oldest(store) == other_pc


def test_a_user_mode_command_held_by_the_helper_keeps_the_line(queue):
    db, store = queue
    held = _stage(db, 41, seconds_ago=90, operation=SHELL)
    behind = _stage(db, 42, seconds_ago=60, operation=SHELL)
    db.execute("UPDATE oracle_mesh_dispatch SET user_mode=1 WHERE dispatch_id=?", (held,))
    _claim(store, held)
    db.execute("UPDATE queue_background_dispatch SET console_released=1 WHERE dispatch_id=?", (held,))
    # The helper's own job holds no console (step six), so the next command may run.
    assert _oldest(store) == behind

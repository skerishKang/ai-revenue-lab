"""#9124 - cancelling a job that waits for its PC, in both places it can wait.

Uses the production QueueHistoryStore on real SQLite statements. A job nobody claimed yet leaves
the queue the moment its owner stops it: it is never handed out and never in the line. A job a
worker already claimed and holds while it waits for its PC's turn keeps its claim and gets the
owner's stop recorded, which the worker reads while waiting. No import from another test module;
every call has a time bound.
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
from schema import apply  # noqa: E402

OWNER = "owner-a"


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


def _stage(db, number, *, seconds_ago):
    now = datetime.now(timezone.utc)
    created = now - timedelta(seconds=seconds_ago)
    dispatch_id = "dsp_" + format(number, "032x")
    db.execute(
        "INSERT INTO oracle_mesh_dispatch (dispatch_id, user_id, run_id, "
        "command_id, tool_request_ref, request_id, revision_ref, evidence_ref, "
        "request_fingerprint, account_ref, workspace_ref, device_id, binding_ref, "
        "node_ref, root_ref, path_relative, file_path, kind, command_text, state, "
        "expires_at, created_at, read_only) VALUES (" + ",".join("?" * 23) + ")",
        (dispatch_id, OWNER, "run-" + str(number), "cmd-" + str(number),
         "tool-" + str(number), "req-" + str(number), "rev-" + str(number),
         "evid-" + str(number), "fingerprint-" + str(number),
         "acct-a", "ws-a", "device-a", "bind-a", "node-a", "C:", "a.txt",
         "C:/a.txt", "command", "echo", "pending",
         _iso(created + timedelta(seconds=600)), _iso(created), 0),
    )
    db.execute(
        "INSERT INTO queue_background_dispatch (dispatch_id, background, job_operation_json) VALUES (?,?,NULL)",
        (dispatch_id, 0),
    )
    return dispatch_id


def _row(db, dispatch_id):
    return db.execute(
        "SELECT state, termination, nonce_sha256 FROM oracle_mesh_dispatch WHERE dispatch_id=?",
        (dispatch_id,),
    ).fetchone()


def _cancel(store, number):
    return _run(store.cancel_oracle_mesh_dispatches_for_run(user_id=OWNER, run_id="run-" + str(number)))


def test_a_job_waiting_unclaimed_is_removed_from_the_line_and_never_handed_out(queue):
    db, store = queue
    holder = _stage(db, 1, seconds_ago=90)
    waiting = _stage(db, 2, seconds_ago=60)
    assert _run(store.claim_oracle_mesh_dispatch(dispatch_id=holder, nonce_sha256="n-holder"))
    assert _cancel(store, 2) == 1
    row = _row(db, waiting)
    assert (row["state"], row["termination"], row["nonce_sha256"]) == ("failed", "cancelled", None)
    assert _run(store.claim_oracle_mesh_dispatch(dispatch_id=waiting, nonce_sha256="n-late")) is False
    assert _run(store.oracle_mesh_device_line(user_id=OWNER, device_id="device-a", dispatch_id=waiting))["line"][0][
        "dispatch_id"] == holder
    assert [entry["dispatch_id"] for entry in _run(store.oracle_mesh_device_line(
        user_id=OWNER, device_id="device-a"))["line"]] == [holder]


def test_a_job_a_worker_holds_while_it_waits_gets_the_stop_recorded_for_the_worker_to_read(queue):
    db, store = queue
    held = _stage(db, 3, seconds_ago=30)
    assert _run(store.claim_oracle_mesh_dispatch(dispatch_id=held, nonce_sha256="n-held"))
    assert _run(store.oracle_mesh_dispatch_cancellation(dispatch_id=held)) is False
    assert _cancel(store, 3) == 1
    row = _row(db, held)
    assert (row["state"], row["termination"], row["nonce_sha256"]) == ("pending", "cancelled", "n-held")
    assert _run(store.oracle_mesh_dispatch_cancellation(dispatch_id=held)) is True

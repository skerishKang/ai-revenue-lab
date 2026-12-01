"""#9124 - the waiting card's numbers come from the queue: where the run stands and, only if measured, how long.

Uses the production QueueHistoryStore on real SQLite statements. A run's waiting command is found by
its run id; the line in front of it and the middle duration of the owner's recent finished commands on
that PC come back; a result accepted for the first time stamps the finish instant those durations are
measured from. No import from another test module; every call has a time bound.
"""
from __future__ import annotations

import asyncio
import hashlib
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
from app.queue_store_proxy import QUEUE_DISPATCH_METHODS  # noqa: E402
from background_history import QueueHistoryStore  # noqa: E402
from internal_store import DISPATCH_METHODS  # noqa: E402
from schema import apply  # noqa: E402

OWNER = "owner-a"
NOW = datetime.now(timezone.utc)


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


def _stage(db, number, *, seconds_ago=0.0, user=OWNER, device="device-a", state="pending",
           termination=None, read_only=False, ran=None):
    """One command row. `ran`: it was claimed and finished, and took this many seconds."""
    created = NOW - timedelta(seconds=seconds_ago)
    dispatch_id = "dsp_" + format(number, "032x")
    db.execute(
        "INSERT INTO oracle_mesh_dispatch (dispatch_id, user_id, run_id, "
        "command_id, tool_request_ref, request_id, revision_ref, evidence_ref, "
        "request_fingerprint, account_ref, workspace_ref, device_id, binding_ref, "
        "node_ref, root_ref, path_relative, file_path, kind, command_text, state, "
        "expires_at, created_at, read_only, termination) VALUES (" + ",".join("?" * 24) + ")",
        (dispatch_id, user, "run-" + str(number), "cmd-" + str(number),
         "tool-" + str(number), "req-" + str(number), "rev-" + str(number),
         "evid-" + str(number), "fingerprint-" + str(number),
         "acct-a", "ws-a", device, "bind-a", "node-a", "C:", "a.txt",
         "C:/a.txt", "command", "echo", state,
         _iso(created + timedelta(seconds=600)), _iso(created), int(read_only), termination),
    )
    started = _iso(created + timedelta(seconds=1)) if ran is not None else None
    finished = _iso(created + timedelta(seconds=1 + ran)) if ran is not None else None
    db.execute(
        "INSERT INTO queue_background_dispatch (dispatch_id, background, claimed_at, finished_at) VALUES (?,?,?,?)",
        (dispatch_id, 0, started, finished),
    )
    return dispatch_id


def _claim(store, dispatch_id):
    digest = hashlib.sha256(b"nonce-" + dispatch_id.encode()).hexdigest()
    assert _run(store.claim_oracle_mesh_dispatch(dispatch_id=dispatch_id, nonce_sha256=digest))


def _line(store, run_number):
    return _run(store.oracle_mesh_run_line(user_id=OWNER, run_id="run-" + str(run_number)))


def test_a_run_finds_its_waiting_command_and_the_line_in_front_of_it(queue):
    db, store = queue
    holder = _stage(db, 1, seconds_ago=90)
    middle = _stage(db, 2, seconds_ago=60)
    mine = _stage(db, 3, seconds_ago=30)
    _stage(db, 4, seconds_ago=20, device="device-b")  # another PC
    _claim(store, holder)
    answer = _line(store, 3)
    assert answer["dispatch_id"] == mine
    assert [entry["dispatch_id"] for entry in answer["line"]] == [holder, middle, mine]
    assert [entry["state"] for entry in answer["line"]] == ["running", "queued", "queued"]


@pytest.mark.parametrize("claimed", [False, True])
def test_a_run_with_nothing_waiting_has_no_line(queue, claimed):
    db, store = queue
    only = _stage(db, 5, seconds_ago=10)
    if claimed:
        _claim(store, only)  # claimed: it is running, not waiting
    assert (_line(store, 5) is None) is claimed
    assert _line(store, 99) is None  # a run with no command at all


def test_another_owners_run_is_never_found(queue):
    db, store = queue
    _stage(db, 6, seconds_ago=10, user="owner-b")
    assert _line(store, 6) is None


def test_the_typical_duration_is_the_middle_of_recent_finished_commands_and_only_those(queue):
    db, store = queue
    for number, took in enumerate([10, 20, 300], start=10):
        _stage(db, number, seconds_ago=1000 - number, state="done", termination="exited", ran=took)
    _stage(db, 20, seconds_ago=900, state="failed", termination="cancelled", ran=5000)  # a stop says nothing
    _stage(db, 21, seconds_ago=900, state="done", termination="exited", ran=7000, device="device-b")
    _stage(db, 22, seconds_ago=900, state="done", termination="exited", ran=8000, user="owner-b")
    _stage(db, 23, seconds_ago=900, state="done", termination="exited", ran=9000, read_only=True)
    _stage(db, 24, seconds_ago=5)
    answer = _line(store, 24)
    assert answer["typical_seconds"] == 20


def test_a_detached_command_counts_only_the_console_time_it_held(queue):
    db, store = queue
    # Claimed 1 s after its creation, handed the console on 5 s after it, and ran for 600 s.
    detached = _stage(db, 50, seconds_ago=1000, state="done", termination="exited", ran=600)
    db.execute(
        "UPDATE queue_background_dispatch SET console_released_at=? WHERE dispatch_id=?",
        (_iso(NOW - timedelta(seconds=995)), detached),
    )
    _stage(db, 51, seconds_ago=5)
    assert _line(store, 51)["typical_seconds"] == 4


def test_without_a_measured_command_there_is_nothing_to_go_on(queue):
    db, store = queue
    _stage(db, 30, seconds_ago=5)
    assert _line(store, 30)["typical_seconds"] is None


def test_a_first_accepted_result_stamps_the_finish_instant_once(queue):
    db, store = queue
    done = _stage(db, 40, seconds_ago=20)
    _claim(store, done)
    row = db.execute("SELECT nonce_sha256 FROM oracle_mesh_dispatch WHERE dispatch_id=?", (done,)).fetchone()
    assert row["nonce_sha256"]
    accepted = _run(store.consume_oracle_mesh_dispatch(dispatch_id=done, nonce="nonce-" + done))
    assert accepted is not None and accepted["claim"] == "first"
    stamped = db.execute("SELECT finished_at FROM queue_background_dispatch WHERE dispatch_id=?", (done,)).fetchone()[0]
    assert stamped is not None
    # A second delivery of the same result is refused and does not move the instant.
    assert _run(store.consume_oracle_mesh_dispatch(dispatch_id=done, nonce="nonce-" + done)) is None
    assert db.execute("SELECT finished_at FROM queue_background_dispatch WHERE dispatch_id=?",
                      (done,)).fetchone()[0] == stamped


def test_a_stamp_that_cannot_be_written_never_fails_the_result(queue, monkeypatch):
    db, store = queue
    done = _stage(db, 41, seconds_ago=20)
    _claim(store, done)
    real = store.db.prepare

    def prepare(sql):
        if sql.startswith("UPDATE queue_background_dispatch SET finished_at"):
            raise RuntimeError("the stamp is unavailable")
        return real(sql)

    monkeypatch.setattr(store.db, "prepare", prepare)
    assert _run(store.consume_oracle_mesh_dispatch(dispatch_id=done, nonce="nonce-" + done))["claim"] == "first"


def test_the_call_is_on_both_allow_lists():
    assert "oracle_mesh_run_line" in DISPATCH_METHODS
    assert "oracle_mesh_run_line" in QUEUE_DISPATCH_METHODS

"""#9124 - one PC's command line: who holds the console, who waits, and for how long.

Uses the production QueueHistoryStore on real SQLite statements. The line is read only, has no
length limit, and never carries a command or a path. No import from another test module; every
call has a time bound.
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
from app.queue_store_proxy import QUEUE_DISPATCH_METHODS  # noqa: E402
from background_history import QueueHistoryStore  # noqa: E402
from internal_store import DISPATCH_METHODS  # noqa: E402
from schema import apply  # noqa: E402

OWNER = "owner-a"
SECRET = "SECRET-COMMAND-TEXT"
SECRET_PATH = "C:/secret-folder/private.txt"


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
           seconds_ago=0.0, operation=None, state="pending"):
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
         SECRET_PATH, "command", SECRET, state,
         _iso(created + timedelta(seconds=600)), _iso(created), int(read_only)),
    )
    db.execute(
        "INSERT INTO queue_background_dispatch (dispatch_id, background, job_operation_json) VALUES (?,?,?)",
        (dispatch_id, 1 if operation else 0, json.dumps(operation) if operation else None),
    )
    return dispatch_id


def _claim(store, dispatch_id):
    assert _run(store.claim_oracle_mesh_dispatch(dispatch_id=dispatch_id, nonce_sha256="nonce-" + dispatch_id))


def _line(store, dispatch_id=None, *, user=OWNER, device="device-a"):
    return _run(store.oracle_mesh_device_line(user_id=user, device_id=device, dispatch_id=dispatch_id))


SHELL = {"op": "shell", "detached": False}


def test_the_line_lists_the_console_holder_then_the_waiting_commands_in_order(queue):
    db, store = queue
    holder = _stage(db, 1, seconds_ago=90, operation=SHELL)
    first = _stage(db, 2, seconds_ago=60, operation=SHELL)
    second = _stage(db, 3, seconds_ago=30, operation=SHELL)
    _stage(db, 4, read_only=True, seconds_ago=40)                      # a read-only page: not in the line
    _stage(db, 5, device="device-b", node="node-b", seconds_ago=50)    # another PC
    _stage(db, 6, user="owner-b", seconds_ago=55)                      # another account, same device id
    _claim(store, holder)
    answer = _line(store, second)
    assert [entry["dispatch_id"] for entry in answer["line"]] == [holder, first, second]
    assert [entry["state"] for entry in answer["line"]] == ["running", "queued", "queued"]
    assert answer["job"]["state"] == "queued" and answer["job"]["dispatch_id"] == second
    assert datetime.fromisoformat(answer["as_of"].replace("Z", "+00:00")) > datetime.now(timezone.utc) - timedelta(seconds=5)
    assert _line(store, user="owner-b")["line"][0]["dispatch_id"] == "dsp_" + format(6, "032x")


def test_the_console_holder_is_in_front_even_when_a_waiting_command_is_older(queue):
    db, store = queue
    waiting = _stage(db, 50, seconds_ago=100, operation=SHELL)
    holder = _stage(db, 51, seconds_ago=10, operation=SHELL)
    # #9124 item 3 made claim by id refuse to jump the older row, so put the
    # holder's claimed state in directly: the line must still show the holder first.
    db.execute(
        "UPDATE oracle_mesh_dispatch SET nonce_sha256=?, claimed_until=? WHERE dispatch_id=?",
        ("nonce-" + holder, _iso(datetime.now(timezone.utc) + timedelta(seconds=300)), holder),
    )
    answer = _line(store, waiting)
    assert [(entry["dispatch_id"], entry["state"]) for entry in answer["line"]] == [
        (holder, "running"), (waiting, "queued")]


def test_cancelled_released_and_lapsed_work_leaves_the_line(queue):
    db, store = queue
    holder = _stage(db, 1, seconds_ago=90, operation=SHELL)
    stopped = _stage(db, 2, seconds_ago=60, operation=SHELL)
    waiting = _stage(db, 3, seconds_ago=30, operation=SHELL)
    _claim(store, holder)
    assert _run(store.cancel_oracle_mesh_dispatches_for_run(user_id=OWNER, run_id="run-2")) == 1
    assert [entry["dispatch_id"] for entry in _line(store)["line"]] == [holder, waiting]
    # A holder the owner stopped keeps the console until the PC ends it, so it stays in front.
    db.execute("UPDATE oracle_mesh_dispatch SET termination='cancelled' WHERE dispatch_id=?", (holder,))
    stopping = _line(store)["line"][0]
    assert stopping["dispatch_id"] == holder and stopping["state"] == "running"
    db.execute("UPDATE queue_background_dispatch SET console_released=1 WHERE dispatch_id=?", (holder,))
    assert [entry["dispatch_id"] for entry in _line(store)["line"]] == [waiting]
    db.execute("UPDATE queue_background_dispatch SET console_released=0 WHERE dispatch_id=?", (holder,))
    db.execute("UPDATE oracle_mesh_dispatch SET claimed_until=? WHERE dispatch_id=?",
               (_iso(datetime.now(timezone.utc) - timedelta(seconds=5)), holder))
    assert [entry["dispatch_id"] for entry in _line(store)["line"]] == [waiting]
    assert stopped not in {entry["dispatch_id"] for entry in _line(store)["line"]}


def test_the_answer_carries_kinds_and_instants_and_never_content(queue):
    db, store = queue
    ops = [{"op": "shell", "detached": True}, {"op": "session"}, {"op": "browser_act", "action": "click"},
           {"op": "read_chunk", "path": SECRET_PATH, "selectors": []}, None]
    ids = [_stage(db, 10 + index, seconds_ago=100 - index, operation=op) for index, op in enumerate(ops)]
    answer = _line(store, ids[-1])
    assert [entry["kind"] for entry in answer["line"]] == ["shell", "session", "browser", "file_read", "command"]
    text = json.dumps(answer)
    assert SECRET not in text and "secret-folder" not in text and "private.txt" not in text
    assert set(answer["line"][0]) == {"dispatch_id", "kind", "state", "queued_at", "started_at"}


def test_a_finished_job_is_finished_and_another_owners_job_is_unknown(queue):
    db, store = queue
    done = _stage(db, 20, seconds_ago=20, operation=SHELL, state="done")
    other = _stage(db, 21, user="owner-b", seconds_ago=10)
    assert _line(store, done)["job"]["state"] == "finished"
    assert _line(store, done)["line"] == []
    assert _line(store, other)["job"] is None                       # not this owner's
    assert _line(store, done, device="device-b")["job"] is None     # not on this PC


def test_the_first_claim_instant_is_kept_once_and_shows_as_the_start(queue):
    db, store = queue
    holder = _stage(db, 30, seconds_ago=45, operation=SHELL)
    before = datetime.now(timezone.utc)
    _claim(store, holder)
    first = db.execute("SELECT claimed_at FROM queue_background_dispatch WHERE dispatch_id=?", (holder,)).fetchone()[0]
    assert first is not None
    started = datetime.fromisoformat(first.replace("Z", "+00:00"))
    assert before - timedelta(seconds=2) <= started <= datetime.now(timezone.utc) + timedelta(seconds=2)
    db.execute("UPDATE oracle_mesh_dispatch SET claimed_until=? WHERE dispatch_id=?", (_iso(before - timedelta(seconds=1)), holder))
    db.execute("UPDATE oracle_mesh_dispatch SET read_only=1 WHERE dispatch_id=?", (holder,))
    _claim(store, holder)  # a read-only row whose lease lapsed may be handed out again
    again = db.execute("SELECT claimed_at FROM queue_background_dispatch WHERE dispatch_id=?", (holder,)).fetchone()[0]
    assert again == first


def test_a_note_that_cannot_be_written_never_fails_the_claim(queue, monkeypatch):
    db, store = queue
    holder = _stage(db, 40, seconds_ago=5, operation=SHELL)
    real = store.db.prepare

    def prepare(sql):
        if sql.startswith("UPDATE queue_background_dispatch SET claimed_at"):
            raise RuntimeError("the note is unavailable")
        return real(sql)

    monkeypatch.setattr(store.db, "prepare", prepare)
    _claim(store, holder)
    assert db.execute("SELECT nonce_sha256 FROM oracle_mesh_dispatch WHERE dispatch_id=?", (holder,)).fetchone()[0]


def test_an_older_queue_table_gets_the_new_column_and_applying_again_changes_nothing(queue):
    db, _store = queue
    db.execute("ALTER TABLE queue_background_dispatch DROP COLUMN claimed_at")
    apply(db)
    apply(db)
    columns = [row[1] for row in db.execute("PRAGMA table_info(queue_background_dispatch)")]
    assert columns.count("claimed_at") == 1


def test_the_new_read_travels_the_same_two_allow_lists():
    assert "oracle_mesh_device_line" in DISPATCH_METHODS
    assert "oracle_mesh_device_line" in QUEUE_DISPATCH_METHODS

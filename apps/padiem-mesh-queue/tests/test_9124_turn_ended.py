"""#9124 - a PC that wakes up after the conversation ended does not run what it stored.

Uses the production QueueHistoryStore on real SQLite statements. A row staged by a Chat PC turn
carries the instant that turn ends; once that has passed and nobody claimed the row, the row is
never handed out (read or write) and reads back as skipped. A row with no turn behind it, and a
row somebody already claimed, keep their old behaviour. No import from another test module;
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
from service import _forwarded_run_ownership  # noqa: E402
from turn_end import SKIPPED_TURN_ENDED  # noqa: E402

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
        yield db, QueueHistoryStore(SqliteD1(db), run_ownership=_forwarded_run_ownership)
    finally:
        db.close()


def _stage(db, number, *, turn_ends_in=None, read_only=False, expired=False, seconds_ago=0.0):
    """One pending row; `turn_ends_in` seconds from now (negative: already over) or no turn."""
    now = datetime.now(timezone.utc)
    created = now - timedelta(seconds=seconds_ago)
    expires = now - timedelta(minutes=30) if expired else created + timedelta(seconds=600)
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
         _iso(expires), _iso(created), int(read_only)),
    )
    ends = None if turn_ends_in is None else _iso(now + timedelta(seconds=turn_ends_in))
    db.execute(
        "INSERT INTO queue_background_dispatch (dispatch_id, background, turn_ends_at) VALUES (?,?,?)",
        (dispatch_id, 0, ends),
    )
    return dispatch_id


def _row(db, dispatch_id):
    return db.execute(
        "SELECT state, termination, nonce_sha256 FROM oracle_mesh_dispatch WHERE dispatch_id=?",
        (dispatch_id,),
    ).fetchone()


def _claim(store, dispatch_id):
    return _run(store.claim_oracle_mesh_dispatch(dispatch_id=dispatch_id, nonce_sha256="n-" + dispatch_id))


@pytest.mark.parametrize("read_only", [False, True], ids=["write", "read"])
def test_a_row_whose_turn_ended_is_never_handed_out_and_reads_back_as_skipped(queue, read_only):
    db, store = queue
    late = _stage(db, 1, turn_ends_in=-5, read_only=read_only, seconds_ago=60)
    assert _run(store.oldest_pending_oracle_mesh_dispatch()) is None
    assert _claim(store, late) is False
    row = _row(db, late)
    assert (row["state"], row["termination"], row["nonce_sha256"]) == ("failed", SKIPPED_TURN_ENDED, None)
    shown = _run(store.get_oracle_mesh_dispatch_for_owner(user_id=OWNER, dispatch_id=late))
    assert shown["state"] == "failed" and shown["termination"] == SKIPPED_TURN_ENDED


def test_a_direct_claim_is_refused_even_before_any_poll_settled_the_row(queue):
    db, store = queue
    late = _stage(db, 2, turn_ends_in=-1)
    assert _claim(store, late) is False
    assert _row(db, late)["nonce_sha256"] is None


def test_the_status_read_alone_settles_a_late_row_while_the_pc_is_offline(queue):
    db, store = queue
    late = _stage(db, 3, turn_ends_in=-1)
    shown = _run(store.get_oracle_mesh_dispatch_for_owner(user_id=OWNER, dispatch_id=late))
    assert shown["termination"] == SKIPPED_TURN_ENDED


def test_a_live_conversation_keeps_waiting_however_long_the_row_has_waited(queue):
    db, store = queue
    # Created long ago and past the original delivery window, but the turn is still alive.
    waiting = _stage(db, 4, turn_ends_in=300, expired=True, seconds_ago=1500)
    assert _run(store.oldest_pending_oracle_mesh_dispatch())["dispatch_id"] == waiting
    assert _claim(store, waiting) is True
    assert _row(db, waiting)["state"] == "pending"


def test_work_with_no_turn_behind_it_is_not_skipped_by_time(queue):
    db, store = queue
    job = _stage(db, 5, turn_ends_in=None, expired=True, seconds_ago=1500)
    assert _run(store.oldest_pending_oracle_mesh_dispatch())["dispatch_id"] == job
    assert _claim(store, job) is True


def test_a_row_claimed_before_its_turn_ended_keeps_running(queue):
    db, store = queue
    running = _stage(db, 6, turn_ends_in=60)
    assert _claim(store, running) is True
    db.execute("UPDATE queue_background_dispatch SET turn_ends_at=? WHERE dispatch_id=?",
               (_iso(datetime.now(timezone.utc) - timedelta(seconds=5)), running))
    _run(store.oldest_pending_oracle_mesh_dispatch())
    row = _row(db, running)
    assert row["state"] == "pending" and row["termination"] is None and row["nonce_sha256"]


def test_a_late_row_does_not_hold_the_line_for_the_rows_behind_it(queue):
    db, store = queue
    late = _stage(db, 7, turn_ends_in=-1, seconds_ago=120)
    alive = _stage(db, 8, turn_ends_in=300, seconds_ago=30)
    assert _run(store.oldest_pending_oracle_mesh_dispatch())["dispatch_id"] == alive
    assert [entry["dispatch_id"] for entry in _run(store.oracle_mesh_device_line(
        user_id=OWNER, device_id="device-a", dispatch_id=late))["line"]] == [alive]


def test_the_staging_call_keeps_the_turn_end_only_when_it_is_asked_to(queue):
    db, store = queue
    base = dict(
        user_id=OWNER, command_id="cmd_" + "c" * 32, tool_request_ref="treq_" + "d" * 32,
        request_id="oreq_" + "e" * 32, revision_ref="rev_" + "f" * 32, evidence_ref=None,
        request_fingerprint="f" * 64, account_ref="acct_1", workspace_ref="ws_" + "1" * 32,
        device_id="dev_" + "d" * 24, binding_ref="bind_1", node_ref="node_ABC", root_ref="C:",
        path_relative="Windows/win.ini", file_path="C:/Windows/win.ini",
    )
    ends = _iso(datetime.now(timezone.utc) + timedelta(seconds=90))
    bound = _run(store.create_oracle_mesh_dispatch(**base, run_id="run-bound", expires_at=ends, turn_bound=True))
    plain = _run(store.create_oracle_mesh_dispatch(**base, run_id="run-plain", expires_at=ends))
    stored = {row[0]: row[1] for row in db.execute(
        "SELECT dispatch_id, turn_ends_at FROM queue_background_dispatch")}
    assert stored[bound["dispatch_id"]] == ends
    assert stored[plain["dispatch_id"]] is None


def test_the_turn_bound_flag_must_be_a_real_boolean(queue):
    _db, store = queue
    with pytest.raises(Exception):
        _run(store.create_oracle_mesh_dispatch(user_id=OWNER, run_id="r", turn_bound="yes"))

"""#9124: a page request that ran out of time is settled and never handed out again.

Production QueueHistoryStore on real SQLite statements. An expired page request, taken by a
PC or not, ends as failed/page_expired on the next poll, claim or status read; it is not
offered again and a late reply to it is refused. A page request still in time and every row
that is not a page request keep their old behaviour. Every wait has an end time.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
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
from page_expiry import PAGE_EXPIRED  # noqa: E402
from schema import apply  # noqa: E402
from service import _forwarded_run_ownership  # noqa: E402

OWNER = "owner-a"
PAGE = {"op": "output_page", "job_id": "dsp_" + "e" * 32, "offset": 0, "length": 4}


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


def _stage(db, number, *, operation=PAGE, expires_in=-1740.0, claimed=False):
    """One pending read-only command; `expires_in` seconds from now (negative: ran out)."""
    now = datetime.now(timezone.utc)
    dispatch_id = "dsp_" + format(number, "032x")
    db.execute(
        "INSERT INTO oracle_mesh_dispatch (dispatch_id, user_id, run_id, "
        "command_id, tool_request_ref, request_id, revision_ref, evidence_ref, "
        "request_fingerprint, account_ref, workspace_ref, device_id, binding_ref, "
        "node_ref, root_ref, path_relative, file_path, kind, command_text, state, "
        "expires_at, created_at, read_only, nonce_sha256, claimed_until) VALUES ("
        + ",".join("?" * 25) + ")",
        (dispatch_id, OWNER, "run-" + str(number), "cmd-" + str(number),
         "tool-" + str(number), "req-" + str(number), "rev-" + str(number),
         "evid-" + str(number), "fingerprint-" + str(number),
         "acct-a", "ws-a", "device-a", "bind-a", "node-a", "C:", "a.txt",
         "C:/a.txt", "command", "echo", "pending",
         _iso(now + timedelta(seconds=expires_in)), _iso(now - timedelta(seconds=1800)), 1,
         "n-" + dispatch_id if claimed else None,
         _iso(now - timedelta(seconds=1700)) if claimed else None),
    )
    db.execute(
        "INSERT INTO queue_background_dispatch (dispatch_id, background, job_operation_json) VALUES (?,?,?)",
        (dispatch_id, 0, json.dumps(operation, sort_keys=True) if operation else None),
    )
    return dispatch_id


def _row(db, dispatch_id):
    return tuple(db.execute(
        "SELECT state, termination FROM oracle_mesh_dispatch WHERE dispatch_id=?", (dispatch_id,)
    ).fetchone())


@pytest.mark.parametrize("claimed", [False, True], ids=["never_taken", "taken_then_lost"])
def test_an_expired_page_request_is_settled_and_not_offered_again(queue, claimed):
    db, store = queue
    old = _stage(db, 1, claimed=claimed)
    for _ in range(3):
        assert _run(store.oldest_pending_oracle_mesh_dispatch()) is None
    assert _row(db, old) == ("failed", PAGE_EXPIRED)


def test_a_direct_claim_of_an_expired_page_request_is_refused(queue):
    db, store = queue
    old = _stage(db, 2)
    assert _run(store.claim_oracle_mesh_dispatch(dispatch_id=old, nonce_sha256="x")) is False
    assert _row(db, old) == ("failed", PAGE_EXPIRED)


def test_the_status_read_settles_an_expired_page_request(queue):
    db, store = queue
    old = _stage(db, 3, claimed=True)
    shown = _run(store.get_oracle_mesh_dispatch_for_owner(user_id=OWNER, dispatch_id=old))
    assert shown["state"] == "failed" and shown["termination"] == PAGE_EXPIRED


def test_a_late_reply_to_an_expired_page_request_is_refused(queue):
    db, store = queue
    old = _stage(db, 4, claimed=True)
    _run(store.oldest_pending_oracle_mesh_dispatch())
    assert _run(store.consume_oracle_mesh_dispatch(dispatch_id=old, nonce="n-" + old)) is None
    assert _row(db, old) == ("failed", PAGE_EXPIRED)


def test_a_page_request_still_in_time_is_handed_out(queue):
    db, store = queue
    fresh = _stage(db, 5, expires_in=50.0)
    assert _run(store.oldest_pending_oracle_mesh_dispatch())["dispatch_id"] == fresh
    assert _run(store.claim_oracle_mesh_dispatch(dispatch_id=fresh, nonce_sha256="x")) is True
    assert _row(db, fresh)[0] == "pending"


def test_an_expired_row_that_is_not_a_page_request_keeps_its_old_rules(queue):
    db, store = queue
    job = _stage(db, 6, operation=None)
    other = _stage(db, 7, operation={"op": "shell", "detached": True})
    assert _run(store.oldest_pending_oracle_mesh_dispatch())["dispatch_id"] in (job, other)
    assert _row(db, job) == ("pending", None) and _row(db, other) == ("pending", None)


def test_an_expired_page_request_does_not_hold_the_line_for_the_rows_behind_it(queue):
    db, store = queue
    old = _stage(db, 8, claimed=True)
    fresh = _stage(db, 9, operation=None, expires_in=300.0)
    assert _run(store.oldest_pending_oracle_mesh_dispatch())["dispatch_id"] == fresh
    assert _row(db, old)[1] == PAGE_EXPIRED

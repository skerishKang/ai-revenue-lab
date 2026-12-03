"""#9124: a held page reply is accepted once; a reply the queue can no longer take is a final refusal.

Production QueueHistoryStore and page store on real SQLite statements, with the Chat route that
answers the PC. In production the connector's result is first inspected (claim "preview"), which
leaves the row pending, so closing it as "received -> done" matched no row and every submission
was answered 503, which the PC retried without end. Now the page row is closed from pending,
a reply to a row that has already ended (done, failed, expired) is answered 410 with a code the
PC does not retry, and a store that is down is still a 503. Every call has a time bound.
"""
from __future__ import annotations

import asyncio
import base64
from datetime import datetime, timedelta, timezone
import hashlib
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
from app.oracle_mesh_result_routes import _page_result  # noqa: E402
from background_history import QueueHistoryStore  # noqa: E402
from page_expiry import PAGE_EXPIRED  # noqa: E402
from pc_page_store import PcPageStore  # noqa: E402
from schema import apply  # noqa: E402
from service import _forwarded_run_ownership  # noqa: E402

from padiem_ai_core.pc_detached_page import PAGE_COMMAND_TEXT  # noqa: E402

OWNER = "owner-a"
JOB = "dsp_" + "e" * 32
PAGE = {"op": "output_page", "job_id": JOB, "offset": 6, "length": 4}
NODE = "node-a"
FRAME = b"PADIEM_DETACHED_PART:6:10:" + base64.b64encode(b"abcd")


def _iso(moment):
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _run(coroutine):
    return asyncio.run(asyncio.wait_for(coroutine, 15))


class ChatSide:
    """What the Chat route sees: the queue store, with the page methods the proxy forwards."""

    def __init__(self, store, pages):
        self._store, self._pages = store, pages
        self.finish_error = False

    def __getattr__(self, name):
        return getattr(self._store, name)

    async def store_oracle_mesh_page_result(self, **arguments):
        return await self._pages.store_page_result(**arguments)

    async def finish_oracle_mesh_dispatch(self, **arguments):
        if self.finish_error:
            raise RuntimeError("queue down")
        return await self._store.finish_oracle_mesh_dispatch(**arguments)


@pytest.fixture
def queue():
    db = sqlite3.connect(":memory:", isolation_level=None)
    db.row_factory = sqlite3.Row
    apply(db)
    store = QueueHistoryStore(SqliteD1(db), run_ownership=_forwarded_run_ownership)
    try:
        yield db, store, ChatSide(store, PcPageStore(db=SqliteD1(db), history=store))
    finally:
        db.close()


def _stage(db, number, *, expires_in=50.0, state="pending", operation=PAGE):
    """A page request the PC has taken: claimed, so it carries a nonce, and still pending."""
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
         "acct-a", "ws-a", "device-a", "bind-a", NODE, "C:", "a.txt",
         "C:/a.txt", "command", PAGE_COMMAND_TEXT, state,
         _iso(now + timedelta(seconds=expires_in)), _iso(now - timedelta(seconds=10)), 1,
         hashlib.sha256(("n-" + dispatch_id).encode()).hexdigest(), _iso(now + timedelta(seconds=30))),
    )
    db.execute(
        "INSERT INTO queue_background_dispatch (dispatch_id, background, job_operation_json) VALUES (?,?,?)",
        (dispatch_id, 0, json.dumps(operation, sort_keys=True) if operation else None),
    )
    return dispatch_id


def _answer(chat, dispatch_id, raw=FRAME, termination="exited"):
    dispatch = {"dispatch_id": dispatch_id, "user_id": OWNER, "run_id": "run-1", "command_id": "cmd-1",
                "kind": "command", "command_text": PAGE_COMMAND_TEXT, "receipt_ref": None}
    wire = {"dispatch_id": dispatch_id, "nonce": "n-" + dispatch_id, "termination": termination,
            "exit_code": 0, "content_utf8": raw.decode("utf-8"),
            "content_sha256": hashlib.sha256(raw).hexdigest(), "content_bytes": len(raw)}
    return _run(_page_result(chat, dispatch, wire, raw, "preview", PAGE))


def _row(db, dispatch_id):
    return tuple(db.execute(
        "SELECT state, termination FROM oracle_mesh_dispatch WHERE dispatch_id=?", (dispatch_id,)).fetchone())


def _body(response):
    return json.loads(response.body)


def test_the_inspected_result_leaves_the_page_row_pending_which_is_why_the_old_close_matched_nothing(queue):
    db, store, _chat = queue
    row = _stage(db, 1)
    taken = _run(store.consume_oracle_mesh_dispatch(
        dispatch_id=row, nonce="n-" + row, node_ref=NODE, inspect_result=True))
    assert taken["claim"] == "preview" and _row(db, row)[0] == "pending"
    assert _run(super(QueueHistoryStore, store).finish_oracle_mesh_dispatch(dispatch_id=row, outcome="done")) is False


def test_a_held_reply_of_a_taken_page_request_is_accepted_and_the_row_ends_done(queue):
    db, _store, chat = queue
    row = _stage(db, 2)
    response = _answer(chat, row)
    assert response.status_code == 200
    assert _row(db, row)[0] == "done"
    assert db.execute("SELECT frame_base64 FROM oracle_mesh_page_result WHERE dispatch_id=?", (row,)).fetchone()


def test_a_reply_that_is_not_this_page_ends_the_row_failed_and_is_accepted(queue):
    db, _store, chat = queue
    row = _stage(db, 3)
    assert _answer(chat, row, termination="timed_out").status_code == 200
    assert _row(db, row)[0] == "failed"


def test_the_same_reply_sent_again_is_a_final_refusal_not_a_503(queue):
    db, _store, chat = queue
    row = _stage(db, 4)
    assert _answer(chat, row).status_code == 200
    again = _answer(chat, row)
    assert again.status_code == 410 and _body(again)["error"]["code"] == "oracle_mesh_page_gone"
    assert _row(db, row)[0] == "done"


def test_a_reply_to_an_expired_page_request_is_a_final_refusal_and_the_row_ends_expired(queue):
    db, _store, chat = queue
    row = _stage(db, 5, expires_in=-1740.0)
    response = _answer(chat, row)
    assert response.status_code == 410 and _body(response)["error"]["code"] == "oracle_mesh_page_gone"
    assert _row(db, row) == ("failed", PAGE_EXPIRED)


def test_a_reply_to_a_page_request_that_already_failed_is_a_final_refusal(queue):
    db, _store, chat = queue
    row = _stage(db, 6, state="failed")
    assert _answer(chat, row).status_code == 410


def test_a_queue_that_is_down_is_still_a_retryable_503(queue):
    db, _store, chat = queue
    row = _stage(db, 7)
    chat.finish_error = True
    assert _answer(chat, row).status_code == 503
    assert _row(db, row)[0] == "pending"


def test_a_row_that_is_not_a_page_request_is_never_closed_from_pending(queue):
    db, store, _chat = queue
    row = _stage(db, 8, operation={"op": "shell", "detached": True})
    assert _run(store.finish_oracle_mesh_dispatch(dispatch_id=row, outcome="done")) is False
    assert _row(db, row)[0] == "pending"

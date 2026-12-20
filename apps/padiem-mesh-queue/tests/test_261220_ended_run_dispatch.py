"""An ended conversation run never gets its PC dispatch handed out (task 11 C).

Real QueueHistoryStore on SQLite and the real Chat D1 store for the terminal
hook. No polling: each test drives one fixed sequence.
"""
from __future__ import annotations

import asyncio
import datetime
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CHAT = ROOT.parents[1] / "apps" / "padiem-chat"
sys.path.insert(0, str(CHAT))
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(CHAT / "tests"))

from app.d1_sqlite import SqliteD1  # noqa: E402
from app.queue_store_proxy import QueueForwardingHistoryStore  # noqa: E402
from _support.multi_tool_result_storage import (  # noqa: E402
    OWNER, RUN, WORKSPACE, _database, _stage_run, _store,
)
from background_history import QueueHistoryStore  # noqa: E402
from run_end import SKIPPED_TURN_ENDED  # noqa: E402
from schema import apply  # noqa: E402

SECOND_RUN = "chat_pcq_" + "7" * 32
SERVER_RUN = "rundm_" + "9" * 32


def _run(coroutine):
    return asyncio.run(asyncio.wait_for(coroutine, 15))


def _iso(seconds=900):
    moment = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=seconds)
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _arguments(run_id=RUN):
    return {
        "user_id": OWNER,
        "run_id": run_id,
        "command_id": "cmd_" + "c" * 32,
        "tool_request_ref": "treq_" + "d" * 32,
        "request_id": "oreq_" + "e" * 32,
        "revision_ref": "rev_" + "f" * 32,
        "evidence_ref": None,
        "request_fingerprint": "f" * 64,
        "account_ref": "acct_1",
        "workspace_ref": WORKSPACE,
        "device_id": "device-a",
        "binding_ref": "bind_1",
        "node_ref": "node_ABC",
        "root_ref": "C:",
        "path_relative": "Windows/win.ini",
        "file_path": "C:/Windows/win.ini",
        "expires_at": _iso(),
        "read_only": True,
    }


class _Forward:
    def __init__(self, queue):
        self.queue = queue

    async def call(self, method, **fields):
        return await getattr(self.queue, method)(**fields)


@pytest.fixture
def queue():
    connection = sqlite3.connect(":memory:", isolation_level=None)
    connection.row_factory = sqlite3.Row
    apply(connection)
    async def owns(run_id, user_id):
        return user_id == OWNER and run_id in {RUN, SECOND_RUN}

    store = QueueHistoryStore(SqliteD1(connection), run_ownership=owns)
    try:
        yield connection, store
    finally:
        connection.close()


def _row(connection, dispatch_id):
    return connection.execute(
        "SELECT state, termination, nonce_sha256 FROM oracle_mesh_dispatch WHERE dispatch_id=?",
        (dispatch_id,),
    ).fetchone()


def test_a_run_that_ended_while_queued_is_never_delivered_and_reads_closed(queue):
    db, store = queue
    staged = _run(store.create_oracle_mesh_dispatch(**_arguments(), run_must_be_open=True))
    assert staged["state"] == "pending"

    settled = _run(store.settle_oracle_mesh_dispatches_for_ended_run(
        user_id=OWNER, run_id=RUN))
    assert settled == 1
    row = _row(db, staged["dispatch_id"])
    assert (row["state"], row["termination"], row["nonce_sha256"]) == (
        "failed", SKIPPED_TURN_ENDED, None)
    assert _run(store.oldest_pending_oracle_mesh_dispatch()) is None
    assert _run(store.claim_oracle_mesh_dispatch(
        dispatch_id=staged["dispatch_id"], nonce_sha256="n" * 64)) is False
    shown = _run(store.get_oracle_mesh_dispatch_for_owner(
        user_id=OWNER, dispatch_id=staged["dispatch_id"]))
    assert shown["state"] == "failed" and shown["termination"] == SKIPPED_TURN_ENDED

    closed = _run(store.create_oracle_mesh_dispatch(**_arguments(), run_must_be_open=True))
    assert closed["state"] == "failed" and closed["termination"] == SKIPPED_TURN_ENDED
    assert db.execute("SELECT COUNT(*) FROM oracle_mesh_dispatch").fetchone()[0] == 1


def test_a_live_run_is_handed_out_normally(queue):
    db, store = queue
    staged = _run(store.create_oracle_mesh_dispatch(**_arguments(), run_must_be_open=True))
    assert _run(store.oldest_pending_oracle_mesh_dispatch())["dispatch_id"] == staged["dispatch_id"]
    assert _run(store.claim_oracle_mesh_dispatch(
        dispatch_id=staged["dispatch_id"], nonce_sha256="b" * 64)) is True
    row = _row(db, staged["dispatch_id"])
    assert row["state"] == "pending" and row["termination"] is None and row["nonce_sha256"]


def test_a_server_created_dispatch_without_a_conversation_run_is_not_guarded(queue):
    db, store = queue
    _run(store.settle_oracle_mesh_dispatches_for_ended_run(user_id=OWNER, run_id=RUN))
    server = _run(store.create_oracle_mesh_dispatch(**_arguments(RUN)))
    assert server["state"] == "pending"
    assert _run(store.oldest_pending_oracle_mesh_dispatch())["dispatch_id"] == server["dispatch_id"]
    assert _run(store.claim_oracle_mesh_dispatch(
        dispatch_id=server["dispatch_id"], nonce_sha256="s" * 64)) is True


def test_chat_terminal_hook_closes_the_queue_dispatch_before_pickup():
    d1 = _database()
    try:
        _stage_run(d1, run_id=RUN, status="pending")
        inner = _store(d1)
        qdb = sqlite3.connect(":memory:", isolation_level=None)
        qdb.row_factory = sqlite3.Row
        apply(qdb)
        async def owns(run_id, user_id):
            return await inner.get_claw_run(user_id, run_id) is not None
        queue = QueueHistoryStore(SqliteD1(qdb), run_ownership=owns)
        history = QueueForwardingHistoryStore(inner, _Forward(queue))
        staged = _run(history.create_oracle_mesh_dispatch(**_arguments()))
        assert staged["state"] == "pending"
        assert _run(history.update_claw_run_status(OWNER, RUN, "completed")) is True
        assert _run(inner.get_claw_run(OWNER, RUN))["status"] == "completed"
        row = _row(qdb, staged["dispatch_id"])
        assert (row["state"], row["termination"], row["nonce_sha256"]) == (
            "failed", SKIPPED_TURN_ENDED, None)
        assert _run(queue.oldest_pending_oracle_mesh_dispatch()) is None
        assert _run(queue.claim_oracle_mesh_dispatch(
            dispatch_id=staged["dispatch_id"], nonce_sha256="q" * 64)) is False
        closed = _run(history.create_oracle_mesh_dispatch(**_arguments()))
        assert closed["state"] == "failed" and closed["termination"] == SKIPPED_TURN_ENDED
        assert qdb.execute("SELECT COUNT(*) FROM oracle_mesh_dispatch").fetchone()[0] == 1
        qdb.close()
        d1.close()
    except Exception:
        d1.close()
        raise


def test_chat_seal_hook_also_closes_the_queued_dispatch():
    d1 = _database()
    try:
        _stage_run(d1, run_id=RUN, status="running")
        inner = _store(d1)
        qdb = sqlite3.connect(":memory:", isolation_level=None)
        qdb.row_factory = sqlite3.Row
        apply(qdb)
        async def owns(run_id, user_id):
            return await inner.get_claw_run(user_id, run_id) is not None
        queue = QueueHistoryStore(SqliteD1(qdb), run_ownership=owns)
        history = QueueForwardingHistoryStore(inner, _Forward(queue))
        staged = _run(history.create_oracle_mesh_dispatch(**_arguments()))
        assert _run(history.seal_run_terminal(
            user_id=OWNER, run_id=RUN, summary="failed", status="failed")) is True
        assert _run(inner.get_claw_run(OWNER, RUN))["status"] == "failed"
        row = _row(qdb, staged["dispatch_id"])
        assert (row["state"], row["termination"]) == ("failed", SKIPPED_TURN_ENDED)
        assert _run(queue.oldest_pending_oracle_mesh_dispatch()) is None
        qdb.close()
        d1.close()
    except Exception:
        d1.close()
        raise


def test_d1_store_closes_its_own_pending_dispatch_when_the_run_ends():
    d1 = _database()
    try:
        _stage_run(d1, run_id=RUN, status="pending")
        store = _store(d1)
        staged = _run(store.create_oracle_mesh_dispatch(**_arguments()))
        assert staged["state"] == "pending"
        assert _run(store.update_claw_run_status(OWNER, RUN, "completed")) is True
        row = _row(d1, staged["dispatch_id"])
        assert (row["state"], row["termination"], row["nonce_sha256"]) == (
            "failed", SKIPPED_TURN_ENDED, None)
        closed = _run(store.create_oracle_mesh_dispatch(**_arguments()))
        assert closed["state"] == "failed" and closed["termination"] == SKIPPED_TURN_ENDED
        assert d1.execute("SELECT COUNT(*) FROM oracle_mesh_dispatch").fetchone()[0] == 1

        _stage_run(d1, run_id=SECOND_RUN, status="pending")
        live = _run(store.create_oracle_mesh_dispatch(**_arguments(SECOND_RUN)))
        assert live["state"] == "pending"
        assert d1.execute("SELECT COUNT(*) FROM oracle_mesh_dispatch").fetchone()[0] == 2
        d1.close()
    except Exception:
        d1.close()
        raise

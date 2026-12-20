"""A command failure that leaves its run running does not block the next command.

The previous follow-up recorded a run as ended from the append calls without
reading the run row. A failed command whose dispatch closes while the run is
still running must leave no queue run-end marker and must not close the next
command of the same run.
"""
from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path

from app.d1_sqlite import SqliteD1
from app.queue_store_proxy import QueueForwardingHistoryStore
from _support.multi_tool_result_storage import (
    OWNER, RUN, _database, _dispatch_arguments, _stage_run, _store,
)

QUEUE = Path(__file__).resolve().parents[3] / "apps" / "padiem-mesh-queue"


class _Forward:
    def __init__(self, queue):
        self.queue = queue

    async def call(self, method, **fields):
        return await getattr(self.queue, method)(**fields)


class _RunningAppendOnly:
    def __init__(self):
        self.appended = 0

    async def get_claw_run(self, user_id, run_id):
        return {"user_id": user_id, "run_id": run_id, "status": "running"}

    async def append_local_task_result(self, **fields):
        self.appended += 1
        return True

    async def append_command_result(self, **fields):
        self.appended += 1
        return True


class _RecordingQueue:
    def __init__(self):
        self.calls = []

    async def call(self, method, **fields):
        self.calls.append((method, fields))
        return None


def _run(coroutine):
    return asyncio.run(asyncio.wait_for(coroutine, 15))


def test_a_result_append_reads_the_run_and_tells_the_queue_only_when_ended():
    inner = _RunningAppendOnly()
    queue = _RecordingQueue()
    history = QueueForwardingHistoryStore(inner, queue)
    assert _run(history.append_local_task_result(
        user_id=OWNER, run_id=RUN, message_id="m1", summary="s", content="c",
        status="failed")) is True
    assert _run(history.append_command_result(
        user_id=OWNER, run_id=RUN, message_id="m2", command_id="cmd_1",
        summary="s", content="c", status="failed")) is True
    assert inner.appended == 2 and queue.calls == []

def test_a_failed_command_leaves_the_running_run_open_for_the_next_command(monkeypatch):
    monkeypatch.syspath_prepend(str(QUEUE))
    from background_history import QueueHistoryStore
    from schema import apply

    d1 = _database()
    qdb = sqlite3.connect(":memory:", isolation_level=None)
    qdb.row_factory = sqlite3.Row
    apply(qdb)
    try:
        _stage_run(d1, run_id=RUN, status="running")
        inner = _store(d1)

        async def owns(run_id, user_id):
            return await inner.get_claw_run(user_id, run_id) is not None

        queue = QueueHistoryStore(SqliteD1(qdb), run_ownership=owns)
        history = QueueForwardingHistoryStore(inner, _Forward(queue))

        first = _run(history.create_oracle_mesh_dispatch(**_dispatch_arguments(
            "call_one_" + "1" * 20, suffix="one", command="hostname.exe")))
        assert first["state"] == "pending"
        assert _run(queue.claim_oracle_mesh_dispatch(
            dispatch_id=first["dispatch_id"], nonce_sha256="1" * 64)) is True
        # The PC does not answer command 1: its dispatch closes failed, the run stays running.
        qdb.execute(
            "UPDATE oracle_mesh_dispatch SET state='failed', termination='no_reply' "
            "WHERE dispatch_id=?", (first["dispatch_id"],))
        qdb.commit()
        assert _run(inner.get_claw_run(OWNER, RUN))["status"] == "running"
        assert qdb.execute("SELECT COUNT(*) FROM queue_ended_runs").fetchone()[0] == 0

        second = _run(history.create_oracle_mesh_dispatch(**_dispatch_arguments(
            "call_two_" + "2" * 20, suffix="two", command="ipconfig.exe")))
        assert second["state"] == "pending"
        handed = _run(queue.oldest_pending_oracle_mesh_dispatch())
        assert handed["dispatch_id"] == second["dispatch_id"]
        assert _run(queue.claim_oracle_mesh_dispatch(
            dispatch_id=second["dispatch_id"], nonce_sha256="2" * 64)) is True
        row = qdb.execute(
            "SELECT state, nonce_sha256 FROM oracle_mesh_dispatch WHERE dispatch_id=?",
            (second["dispatch_id"],)).fetchone()
        assert (row["state"], bool(row["nonce_sha256"])) == ("pending", True)
    finally:
        qdb.close()
        d1.close()

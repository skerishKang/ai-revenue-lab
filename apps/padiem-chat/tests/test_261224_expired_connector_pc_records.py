"""Every way a conversation goes by itself also has the PC queue let go of its records.

Real migrated database, the real store, and the two daily commands in the order the timer
runs them. The queue's door is a stand-in; the queue's own tests drive this pass against
the real one.
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app import connector_retention, expired_purge, queue_store_proxy
from app.connector_retention import Periods, purge_connector_retention
from app.history import PRODUCT_SCOPE_CHAT
from app.history_constants import CONNECTOR_RUN_TITLE_PREFIX
from app.history_mesh_in_flight import IN_FLIGHT_METHOD
from app.queue_store_proxy import QueueUnavailable

from _support.connector_retention_rig import (
    NOW, OTHER_OWNER, OWNER, connector_conversation, in_flight, open_host, person_conversation,
    remains, scalar, stamp)

MARKED, EMPTIED = CONNECTOR_RUN_TITLE_PREFIX + " ", CONNECTOR_RUN_TITLE_PREFIX
DOWN = QueueUnavailable("down", unanswered=True)
OLD = QueueUnavailable("refused", status_code=400)
PERIODS = Periods(conversations=1)


class Queue:
    def __init__(self):
        self.asked, self.error, self.unfinished, self.waiting = [], None, [], set()

    async def call(self, method, **arguments):
        if method == IN_FLIGHT_METHOD:
            return {"complete": True, "dispatches": [
                {"run_id": run, "dispatch_id": "dsp_" + "1" * 32} for run in self.unfinished]}
        assert method == "forget_run_records"
        if self.error is not None:
            raise self.error
        self.asked.append((arguments["user_id"], sorted(arguments["run_ids"])))
        return {"cleared": [run for run in arguments["run_ids"] if run not in self.waiting],
                "waiting": sorted(self.waiting)}

    async def aclose(self):
        return None


@pytest.fixture
def host(tmp_path):
    opened = open_host(tmp_path)
    try:
        yield opened
    finally:
        opened.connection.close()


@pytest.fixture
def queue(host, monkeypatch):
    door = Queue()
    monkeypatch.setattr("app.local_cpython.local_data_dir", lambda: host.folder)
    monkeypatch.setattr(expired_purge, "_entry_mode", lambda environ: None)
    monkeypatch.setattr(queue_store_proxy, "build_queue_client", lambda env: door)
    return door


async def night(host):
    """The daily timer: the expired purge, then the retention pass."""
    host.connection.commit()
    await expired_purge._run_once_async({}, dry_run=False)
    return await connector_retention._run_once_async(PERIODS, dry_run=False)


def runs(host, *run_ids):
    return [dict(host.connection.execute(
        "SELECT * FROM claw_run_history WHERE run_id=?", (run_id,)).fetchone() or {})
        for run_id in run_ids]


def titles(host, run_ids):
    return [run.get("title") for run in runs(host, *run_ids)]


async def _connector(host):
    return (await connector_conversation(host, idle_days=30))[1]


async def _person(host, **where):
    cid = await person_conversation(host)
    await host.store.record_claw_run(
        OWNER, "run-1", "web", "pc_files_query", "PC: 비밀", "completed", result_summary="비밀",
        conversation_id=cid, workspace_id="ws1")
    for column, value in where.items():
        host.connection.execute(f"UPDATE conversations SET {column}=? WHERE id=?", (value, cid))
    return cid


async def _trash(host):
    await _person(host, deleted_at=stamp(300))
    return ["run-1"]


async def _project_trash(host):
    project = await host.store.create_project(OWNER, "일", "")
    await _person(host, project_id=project.id)
    host.connection.execute("UPDATE projects SET deleted_at=?", (stamp(300),))
    return ["run-1"]


async def _empty(host):
    cid = await _person(host, deleted_at=datetime.now(timezone.utc).isoformat())
    host.connection.execute("DELETE FROM messages WHERE conversation_id=?", (cid,))
    return ["run-1"]


WAYS = {"connector": _connector, "trash": _trash, "project_trash": _project_trash, "empty": _empty}


@pytest.mark.parametrize("way", WAYS)
async def test_every_way_out_marks_the_runs_and_has_the_queue_empty_them(host, queue, way):
    run_ids = await WAYS[way](host)
    kept = ("run_id", "status", "action", "conversation_id", "created_at", "updated_at")
    before = [{key: run[key] for key in kept} for run in runs(host, *run_ids)]
    words = EMPTIED if way == "connector" else ""

    queue.error = DOWN
    await night(host)

    assert scalar(host, "SELECT COUNT(*) FROM conversations") == 0  # on time, queue or not
    assert titles(host, run_ids) == [words + " "] * len(run_ids)
    assert [{key: run[key] for key in kept} for run in runs(host, *run_ids)] == before
    assert all(run["result_summary"] is None for run in runs(host, *run_ids))
    assert await host.store.list_recent_claw_runs(OWNER) == []

    queue.error = None
    await night(host)
    assert queue.asked == [(OWNER, sorted(run_ids))]
    assert titles(host, run_ids) == [words] * len(run_ids)
    await night(host)
    assert len(queue.asked) == 1


async def test_a_connector_conversation_and_its_pc_records_go_the_same_night(host, queue):
    run_ids = await _connector(host)
    line = await night(host)
    assert '"runs":2' in line
    assert queue.asked == [(OWNER, sorted(run_ids))] and titles(host, run_ids) == [EMPTIED] * 2


async def test_an_older_queue_does_not_stop_the_pass_and_is_asked_again(host, queue):
    run_ids = await _connector(host)
    queue.error = OLD
    assert (await night(host)).startswith(connector_retention.STATUS_PREFIX + "ok ")
    assert titles(host, run_ids) == [MARKED] * 2
    queue.error, queue.waiting = None, {run_ids[0]}  # one result was not handed over yet
    await night(host)
    assert titles(host, run_ids) == [MARKED, EMPTIED]


async def test_work_still_open_and_other_members_are_left_alone(host, queue):
    gone = await _connector(host)
    held = (await connector_conversation(host, day="2026-11-27", idle_days=30, status="running"))[1]
    fresh = (await connector_conversation(host, day="2026-11-29", user_id=OTHER_OWNER, idle_days=30))[1]
    host.connection.execute(
        "UPDATE conversations SET updated_at=? WHERE user_id=?",
        (datetime.now(timezone.utc).isoformat(), OTHER_OWNER))
    queue.unfinished = held[:1]
    before = runs(host, *held, *fresh)
    await night(host)
    assert runs(host, *held, *fresh) == before
    assert queue.asked == [(OWNER, sorted(gone))]


async def test_what_earlier_passes_left_is_never_touched(host, queue):
    old = await _connector(host)
    host.connection.execute("DELETE FROM messages")
    host.connection.execute("DELETE FROM conversations")
    before = runs(host, *old)
    await night(host)
    assert runs(host, *old) == before and queue.asked == []


async def test_more_runs_than_one_write_holds_are_emptied_with_their_conversation(host, monkeypatch):
    monkeypatch.setattr(connector_retention, "_ROWS_PER_WRITE", 3)
    conversation, run_ids = await connector_conversation(host, calls=8, idle_days=30)
    counts = await purge_connector_retention(
        host.binding, periods=PERIODS, in_flight=in_flight(), bucket=host.bucket, now=NOW)
    assert (counts["conversations"], counts["messages"], counts["runs"]) == (1, 16, 8)
    assert remains(host, conversation) == (0, 0, 0, 0)
    assert titles(host, run_ids) == [MARKED] * 8


async def test_a_failed_write_keeps_the_row_and_its_runs_and_the_next_pass_finishes(host, monkeypatch):
    monkeypatch.setattr(connector_retention, "_ROWS_PER_WRITE", 4)
    conversation, run_ids = await connector_conversation(host, idle_days=30)
    before, real, calls = runs(host, *run_ids), host.binding.batch, []

    async def batch(statements):
        calls.append(len(statements))
        if len(calls) == 2:
            raise RuntimeError("disk")
        return await real(statements)

    async def once():
        return await purge_connector_retention(
            host.binding, periods=PERIODS, in_flight=in_flight(), bucket=host.bucket, now=NOW)

    monkeypatch.setattr(host.binding, "batch", batch)
    with pytest.raises(RuntimeError):
        await once()
    assert remains(host, conversation)[0::2] == (1, 2) and runs(host, *run_ids) == before
    assert (await once())["conversations"] == 1
    assert titles(host, run_ids) == [MARKED] * 2


async def test_a_chat_scope_read_no_longer_finds_the_conversation(host, queue):
    conversation, _ = await connector_conversation(host, idle_days=30)
    await night(host)
    assert await host.store.get_conversation(OWNER, conversation, product_scope=PRODUCT_SCOPE_CHAT) is None

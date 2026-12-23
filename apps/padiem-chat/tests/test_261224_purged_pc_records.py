"""Deleting a conversation for good also asks the PC queue to let go of its records.

Real migrated SQLite schema and the real store; the queue's door is a stand-in, and the
queue's own tests drive the same pass against the real one.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from starlette.requests import Request

from app import conversation_routes, expired_purge, project_routes, queue_store_proxy
from app.d1_sqlite import SqliteD1
from app.history import D1HistoryStore, PRODUCT_SCOPE_CHAT
from app.history_constants import CONNECTOR_RUN_TITLE_PREFIX
from app.purged_conversation_pc_records import clear_purged_pc_records
from app.queue_store_proxy import QueueForwardingHistoryStore, QueueUnavailable
from _support.migrated_db_template import migrated_connection

OWNER, OTHER = "usr_" + "a" * 32, "usr_" + "b" * 32
LONG_AGO = "2026-01-01T00:00:00.000Z"


class Queue:
    """The queue's door: up, down or from before this call existed."""

    def __init__(self):
        self.asked, self.error, self.waiting = [], None, set()

    async def call(self, method, **arguments):
        if self.error is not None:
            raise self.error
        assert method == "forget_run_records"
        self.asked.append((arguments["user_id"], sorted(arguments["run_ids"])))
        return {"cleared": [r for r in arguments["run_ids"] if r not in self.waiting],
                "waiting": sorted(self.waiting)}

    async def aclose(self):
        return None


DOWN = QueueUnavailable("down", unanswered=True)
OLD = QueueUnavailable("refused", status_code=400)


@pytest.fixture
def db(tmp_path):
    connection = migrated_connection(tmp_path / "chat.sqlite3", row_factory=sqlite3.Row)
    for user_id in (OWNER, OTHER):
        connection.execute(
            "INSERT INTO users (id, auth_provider, provider_subject, email, created_at, updated_at) "
            "VALUES (?, 'google', ?, ?, ?, ?)",
            (user_id, "s-" + user_id[-1], f"{user_id[-1]}@example.test", LONG_AGO, LONG_AGO))
    yield connection
    connection.close()


@pytest.fixture
def queue():
    return Queue()


@pytest.fixture
def history(db, queue, monkeypatch):
    for module in (conversation_routes, project_routes):
        monkeypatch.setattr(module, "auth_ready", lambda request: True)
        monkeypatch.setattr(module, "current_user_id", lambda request: OWNER)
    bucket = SimpleNamespace(put=lambda *a, **k: None, delete=lambda key: None)
    return QueueForwardingHistoryStore(D1HistoryStore(SqliteD1(db), full_context_bucket=bucket), queue)


async def conversation(history, run_id, *, status="completed", title="PC: 비밀", user_id=OWNER, project_id=None):
    cid = await history.append_exchange(
        user_id, None, "질문", "답변", project_id=project_id, product_scope=PRODUCT_SCOPE_CHAT)
    await history.record_claw_run(user_id, run_id, "web", "pc_files_query", title, status,
                                  result_summary="비밀", conversation_id=cid, workspace_id="ws1")
    return cid


def request(history, key, value, body):
    raw = json.dumps(body).encode()

    async def receive():
        return {"type": "http.request", "body": raw, "more_body": False}

    app = SimpleNamespace(state=SimpleNamespace(history_store=history))
    return Request({"type": "http", "method": "DELETE", "path": "/", "path_params": {key: value},
                    "headers": [(b"content-type", b"application/json")], "query_string": b"", "app": app}, receive)


async def delete(history, cid):
    """The member's own permanent delete, with what runs after the answer."""
    await history.trash_conversation(OWNER, cid, product_scope=PRODUCT_SCOPE_CHAT)
    response = await conversation_routes.api_conversation_permanent_delete(
        request(history, "conversation_id", cid, {"title": "질문"}))
    assert response.status_code == 200, response.body
    if response.background is not None:
        await response.background()


def title(db, run_id):
    return db.execute("SELECT title FROM claw_run_history WHERE run_id=?", (run_id,)).fetchone()[0]


async def test_a_members_delete_asks_for_that_conversation_only(history, db, queue):
    cid = await conversation(history, "run-1")
    await conversation(history, "run-2")
    await conversation(history, "run-3", user_id=OTHER)
    await delete(history, cid)
    assert queue.asked == [(OWNER, ["run-1"])]
    assert [title(db, run) for run in ("run-1", "run-2", "run-3")] == ["", "PC: 비밀", "PC: 비밀"]


async def test_a_project_delete_asks_for_every_conversation_in_it(history, db, queue):
    project = await history.create_project(OWNER, "일", "")
    for run in ("run-1", "run-2"):
        await conversation(history, run, project_id=project.id)
    db.execute("UPDATE projects SET deleted_at=?", (datetime.now(timezone.utc).isoformat(),))
    response = await project_routes.project_permanent_delete(
        request(history, "project_id", project.id, {"name": "일"}))
    assert response.status_code == 200, response.body
    await response.background()
    assert queue.asked == [(OWNER, ["run-1", "run-2"])]


@pytest.mark.parametrize("error", [DOWN, OLD])
async def test_the_delete_succeeds_without_the_queue_and_is_finished_later(history, db, queue, error):
    cid = await conversation(history, "run-1")
    connector = await conversation(history, "run-2", title=CONNECTOR_RUN_TITLE_PREFIX + "비밀")
    queue.error = error
    await delete(history, cid)
    await delete(history, connector)
    assert db.execute("SELECT COUNT(*) FROM conversations").fetchone()[0] == 0
    assert "비밀" not in str([tuple(row) for row in db.execute("SELECT * FROM claw_run_history")])
    assert await history.list_recent_claw_runs(OWNER) == []
    assert (await clear_purged_pc_records(SqliteD1(db), queue))["unreachable"] == 1
    queue.error = None
    assert await clear_purged_pc_records(SqliteD1(db), queue) == {"cleared": 2, "waiting": 0, "unreachable": 0}
    assert (title(db, "run-1"), title(db, "run-2")) == ("", CONNECTOR_RUN_TITLE_PREFIX)
    queue.asked.clear()
    await clear_purged_pc_records(SqliteD1(db), queue)
    assert queue.asked == []


async def test_a_run_still_working_is_asked_about_once_it_ends(history, db, queue):
    cid = await conversation(history, "run-1", status="running")
    await delete(history, cid)
    assert queue.asked == []
    assert await history.update_claw_run_status(OWNER, "run-1", "completed", result_summary="비밀")
    queue.waiting = {"run-1"}  # the PC side has not finished yet
    assert (await clear_purged_pc_records(SqliteD1(db), queue))["waiting"] == 1
    queue.waiting = set()
    assert (await clear_purged_pc_records(SqliteD1(db), queue))["cleared"] == 1
    assert (title(db, "run-1"), len(queue.asked)) == ("", 2)


async def test_a_run_abandoned_for_a_day_is_asked_about(history, db, queue):
    await delete(history, await conversation(history, "run-1", status="pending"))
    later = datetime.now(timezone.utc) + timedelta(days=1, minutes=1)
    assert (await clear_purged_pc_records(SqliteD1(db), queue, now=later))["cleared"] == 1


async def test_what_earlier_deletions_left_is_never_asked_about(history, db, queue):
    for run, text in (("run-old", "PC: 비밀"), ("run-emptied", "")):
        await conversation(history, run, title=text)
    db.execute("DELETE FROM messages")
    db.execute("DELETE FROM conversations")
    before = [tuple(row) for row in db.execute("SELECT * FROM claw_run_history")]
    await clear_purged_pc_records(SqliteD1(db), queue)
    assert queue.asked == [] and [tuple(row) for row in db.execute("SELECT * FROM claw_run_history")] == before


async def test_many_runs_are_asked_about_in_pages(history, db, queue):
    cid = await conversation(history, "run-0")
    for number in range(1, 230):
        await history.record_claw_run(OWNER, f"run-{number}", "web", "pc_files_query", "PC", "completed",
                                      conversation_id=cid, workspace_id="ws1")
    queue.waiting = {f"run-{number}" for number in range(0, 230, 2)}
    await delete(history, cid)
    assert [len(runs) for _, runs in queue.asked] == [100, 100, 30]
    assert db.execute("SELECT COUNT(*) FROM claw_run_history WHERE title=''").fetchone()[0] == 115


async def test_the_daily_purge_asks_for_what_it_deleted_and_survives_a_dead_queue(
    history, db, queue, monkeypatch, tmp_path,
):
    cid = await conversation(history, "run-1")
    db.execute("UPDATE conversations SET deleted_at=? WHERE id=?", (LONG_AGO, cid))
    db.commit()
    monkeypatch.setenv("PADIEM_CHAT_LOCAL_DATA_DIR", str(tmp_path))
    monkeypatch.setattr("app.local_cpython.local_data_dir", lambda: tmp_path)
    monkeypatch.setattr(expired_purge, "_entry_mode", lambda environ: None)
    monkeypatch.setattr(queue_store_proxy, "build_queue_client", lambda env: queue)
    queue.error = DOWN
    line = await expired_purge._run_once_async({}, dry_run=False)
    assert '"deleted_conversations":1' in line.replace(" ", "") and title(db, "run-1") == " "
    assert '"pc_queue_unreachable":1' in line.replace(" ", "")
    queue.error = None
    await expired_purge._run_once_async({}, dry_run=True)
    assert queue.asked == []
    line = await expired_purge._run_once_async({}, dry_run=False)
    assert '"cleared_pc_runs":1' in line.replace(" ", "") and title(db, "run-1") == ""

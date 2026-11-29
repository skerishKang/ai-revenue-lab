"""#21 — how many chat DB writes one connector PC tool call costs.

The lane's per-call path is ``ensure/record_chat_pc_drive_run`` (conversation,
staged message, run row) plus the engine-pc-files pin and status writes. This
test drives the real store against in-memory SQLite and counts every
INSERT/UPDATE/DELETE, so the reduction is a number, not a claim.
"""
from __future__ import annotations

import asyncio
import logging
import sqlite3
import time
from types import SimpleNamespace

import pytest

from app.history import D1HistoryStore

OWNER = "usr_" + "a" * 32


class _Counter:
    def __init__(self) -> None:
        self.writes = 0
        self.statements: list[str] = []

    def record(self, sql: str) -> None:
        body = " ".join(sql.split()).upper()
        if " INSERT INTO " in " " + body or body.startswith(("INSERT", "UPDATE", "DELETE", "REPLACE")):
            self.writes += 1
            self.statements.append(body[:60])

    def reset(self) -> None:
        self.writes = 0
        self.statements = []


class _CountingDB:
    def __init__(self, connection: sqlite3.Connection, counter: _Counter) -> None:
        self.connection = connection
        self.counter = counter

    def prepare(self, sql: str):
        connection = self.connection
        counter = self.counter

        class _Statement:
            def __init__(self) -> None:
                self.sql = sql
                self.values: tuple = ()

            def bind(self, *values):
                self.values = values
                return self

            async def first(self):
                row = connection.execute(self.sql, self.values).fetchone()
                return dict(row) if row is not None else None

            async def run(self):
                counter.record(self.sql)
                cursor = connection.execute(self.sql, self.values)
                connection.commit()
                return SimpleNamespace(
                    results=[dict(row) for row in cursor.fetchall()],
                    meta={"changes": cursor.rowcount},
                )

            async def all(self):
                return [dict(row) for row in connection.execute(self.sql, self.values).fetchall()]

        return _Statement()


def _store():
    connection = sqlite3.connect(":memory:", check_same_thread=False)
    connection.row_factory = sqlite3.Row
    connection.executescript(
        "CREATE TABLE conversations (id TEXT PRIMARY KEY, user_id TEXT, project_id TEXT, "
        "title TEXT, created_at TEXT, updated_at TEXT, product_scope TEXT, deleted_at TEXT);"
        "CREATE TABLE messages (id TEXT PRIMARY KEY, conversation_id TEXT, role TEXT, content TEXT, "
        "created_at TEXT, sequence_number INTEGER, UNIQUE(conversation_id, sequence_number));"
        "CREATE TABLE claw_run_history (id TEXT PRIMARY KEY, user_id TEXT, run_id TEXT, "
        "channel TEXT, action TEXT, title TEXT, status TEXT, created_at TEXT, updated_at TEXT, "
        "result_summary TEXT, artifact_document_id TEXT, artifact_filename TEXT, "
        "artifact_media_type TEXT, conversation_id TEXT, workspace_id TEXT);"
    )
    counter = _Counter()
    return D1HistoryStore(_CountingDB(connection, counter)), connection, counter


def _root_run(connection: sqlite3.Connection, run_id: str, status: str = "pending") -> None:
    connection.execute(
        "INSERT INTO claw_run_history (id, user_id, run_id, action, status, conversation_id) "
        "VALUES (?,?,?,?,?,?)",
        ("row-" + run_id, OWNER, run_id, "pc_files_query", status, None),
    )
    connection.commit()


def test_ten_connector_calls_write_far_less_than_before():
    store, connection, counter = _store()
    try:
        # Before: every call inserted its own conversation.
        counter.reset()
        for index in range(10):
            asyncio.run(store.record_chat_pc_drive_run(
                user_id=OWNER, run_id="run_old_%02d" % index, workspace_id="ws",
                user_text="외부 AI 도구 요청: pc_read", conversation_id=None,
                action="pc_files_query", title_prefix="외부 AI PC 작업: ",
            ))
        before = counter.writes

        # After: one account+token+day conversation, reused by all ten calls.
        conversations_before = connection.execute(
            "SELECT COUNT(*) AS n FROM conversations WHERE user_id=?", (OWNER,)
        ).fetchone()["n"]
        counter.reset()
        for index in range(10):
            conversation_id = asyncio.run(store.ensure_chat_pc_drive_conversation(
                user_id=OWNER, scope_key="token-1", day="2026-11-29",
                title="외부 AI PC 작업",
            ))
            asyncio.run(store.record_chat_pc_drive_run(
                user_id=OWNER, run_id="run_new_%02d" % index, workspace_id="ws",
                user_text="외부 AI 도구 요청: pc_read", conversation_id=conversation_id,
                action="pc_files_query", title_prefix="외부 AI PC 작업: ",
            ))
        after = counter.writes

        assert before == 40, before
        assert after == 31, after
        assert conversations_before == 10
        assert connection.execute(
            "SELECT COUNT(*) AS n FROM conversations WHERE user_id=?", (OWNER,)
        ).fetchone()["n"] == conversations_before + 1
        assert after < before
    finally:
        connection.close()


def test_a_second_pin_of_the_same_claim_is_not_a_write():
    store, connection, counter = _store()
    try:
        _root_run(connection, "run_pin")
        connection.execute(
            "UPDATE claw_run_history SET conversation_id='chat_scope', status='running' "
            "WHERE run_id='run_pin'"
        )
        connection.execute("INSERT INTO conversations (id,user_id) VALUES ('chat_scope',?)", (OWNER,))
        connection.commit()
        claim = {"version": 1, "requested": "files", "admitted": "files_list",
                 "source": "declared", "ops": ["list"], "app_id": "padiem-chat"}
        asyncio.run(store.pin_pc_run_scope(user_id=OWNER, run_id="run_pin", claim=claim))
        counter.reset()
        asyncio.run(store.pin_pc_run_scope(user_id=OWNER, run_id="run_pin", claim=claim))
        assert counter.writes == 0
        assert connection.execute("SELECT COUNT(*) AS n FROM messages").fetchone()["n"] == 1
    finally:
        connection.close()


def test_repeating_running_status_is_not_a_write():
    store, connection, counter = _store()
    try:
        _root_run(connection, "run_status", status="pending")
        assert asyncio.run(store.update_claw_run_status(OWNER, "run_status", "running")) is True
        for _ in range(3):
            assert asyncio.run(store.update_claw_run_status(OWNER, "run_status", "running")) is False
        assert connection.execute(
            "SELECT status FROM claw_run_history WHERE run_id='run_status'"
        ).fetchone()["status"] == "running"
    finally:
        connection.close()


def test_engine_pc_files_logs_one_identity_line(caplog):
    from app import oracle_mesh_engine_files as files

    with caplog.at_level(logging.INFO, logger=files.__name__):
        files._log_pc_files_identity(
            {"uid": "usr_abcdef0123456789", "device_id": "dev123456789",
             "mode": "dispatch", "tool": "read"},
            time.monotonic() - 0.02,
        )
    text = caplog.text
    assert "engine-pc-files" in text
    assert "account=usr_ab" in text
    assert "device=dev123" in text
    assert "tool=read" in text
    assert "ms=" in text
    assert "dev123456789" not in text  # only the short device prefix


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))

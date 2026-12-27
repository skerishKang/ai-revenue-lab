"""새 Chat PC 실행 기록은 대화·질문과 한 묶음으로 저장되어야 한다 (#10570)."""
from __future__ import annotations

import asyncio
import sqlite3

import pytest

from _support.migrated_db_template import apply_copied_migrations
from app.d1_sqlite import SqliteD1
from app.history import D1HistoryStore
from app.queue_store_proxy import QueueForwardingHistoryStore

OWNER = "usr_" + "a" * 32
RUN = "chat_pcq_" + "1" * 32
WORKSPACE = "ws-pc-save"
PREFIX = "PC 파일 탐색: "


class _NoQueue:
    async def call(self, method, **_arguments):
        raise AssertionError("저장 시험이 PC 큐를 부르면 안 된다: " + method)


def _store(wrapped: bool):
    connection = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
    connection.row_factory = sqlite3.Row
    apply_copied_migrations(connection)
    connection.execute(
        "INSERT INTO users (id, auth_provider, provider_subject, email, created_at, updated_at) "
        "VALUES (?,'google',?,?, '2026-12-27','2026-12-27')",
        (OWNER, OWNER, OWNER + "@example.test"),
    )
    inner = D1HistoryStore(SqliteD1(connection, threaded=True))
    store = QueueForwardingHistoryStore(inner, _NoQueue()) if wrapped else inner
    return store, connection


def _stage(store, *, run_id=RUN, conversation_id=None):
    return store.record_chat_pc_drive_run(
        user_id=OWNER, run_id=run_id, workspace_id=WORKSPACE,
        user_text="D드라이브 목록 보여줘", conversation_id=conversation_id,
        action="pc_files_query", title_prefix=PREFIX, new_run_only=True,
    )


def _counts(connection):
    return tuple(connection.execute(
        "SELECT COUNT(*) AS n FROM " + table).fetchone()["n"]
        for table in ("conversations", "messages", "claw_run_history"))


@pytest.mark.parametrize("wrapped", [False, True], ids=["direct", "queue-wrapped"])
def test_a_failed_batch_leaves_no_conversation_question_or_run_and_can_be_retried(wrapped):
    store, connection = _store(wrapped)
    try:
        connection.execute(
            "CREATE TRIGGER fail_pc_question BEFORE INSERT ON messages "
            "BEGIN SELECT RAISE(ABORT, 'question save failed'); END")
        with pytest.raises(Exception):
            asyncio.run(_stage(store))
        assert _counts(connection) == (0, 0, 0)

        connection.execute("DROP TRIGGER fail_pc_question")
        conversation_id = asyncio.run(_stage(store))
        assert conversation_id.startswith("chat_")
        assert _counts(connection) == (1, 1, 1)
    finally:
        connection.close()


@pytest.mark.parametrize("wrapped", [False, True], ids=["direct", "queue-wrapped"])
def test_two_simultaneous_stages_with_one_run_id_save_one_question_and_one_run(wrapped):
    store, connection = _store(wrapped)
    try:
        async def both():
            return await asyncio.gather(_stage(store), _stage(store), return_exceptions=True)

        outcomes = asyncio.run(both())
        assert sum(isinstance(item, BaseException) for item in outcomes) == 1, outcomes
        assert sum(isinstance(item, str) for item in outcomes) == 1, outcomes
        assert _counts(connection) == (1, 1, 1)
    finally:
        connection.close()

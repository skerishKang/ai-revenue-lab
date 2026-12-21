"""#10034 31차 후보: 첨부 정리·빈 대화·실패 답 표시·저장 안내가 실패를 숨기지 않게.

곳마다 성공 흐름은 그대로이고, 실패하면 사용자 결과가 바뀌거나 다음 정리가
이어받는지 실제 SQLite/D1 모양으로 확인한다.
"""
from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from types import SimpleNamespace

import pytest

from app import empty_conversation_cleanup as ecc
from app import orchestration_stream as os_
from app import tus_chat_attachment as tca
from app.account_cleanup_pending import CleanupPorts, drain, item_id
from app.chat_attachment_links import attachment_object_keys
from app.chat_failed_turn import (
    COPY_INTERRUPTED,
    SAVE_FAILED_NOTICE_TEXTS,
    annotate_failed_messages,
)
from app.d1_sqlite import SqliteD1
from app.empty_conversation_cleanup import (
    discard_failed_first_turn,
    purge_empty_conversations,
)
from app.history import D1HistoryStore, PRODUCT_SCOPE_CHAT
from app.history_store_core import StoreCore
from _support.migrated_db_template import migrated_connection
from _support.swallowed_failure_evidence import (
    BODY,
    broken,
    only_entry,
    records,
    request_stub,
    returns,
)

OWNER = "usr_" + "a" * 32
CONVERSATION = "chat_" + "c" * 32
FILE_ID = "file_" + "a" * 32
SAVED = {
    "attachment_id": FILE_ID, "user_id": OWNER,
    "name": "a.txt", "media_type": "text/plain", "size_bytes": 1,
    "sha256": "0" * 64,
}

pytestmark = pytest.mark.asyncio


# --- helpers: pending table + object bucket (account cleanup drain) ------------

class _Statement:
    def __init__(self, conn, sql, params=()):
        self.conn, self.sql, self.params = conn, sql, params

    def bind(self, *params):
        return _Statement(self.conn, self.sql, params)

    async def first(self):
        row = self.conn.execute(self.sql, self.params).fetchone()
        return dict(row) if row else None

    async def run(self):
        cursor = self.conn.execute(self.sql, self.params)
        return {
            "results": [dict(row) for row in cursor.fetchall()],
            "meta": {"changes": cursor.rowcount},
        }


class _PendingDb:
    def __init__(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(
            """
            CREATE TABLE account_deletion_cleanup_pending (
              item_id TEXT PRIMARY KEY,
              kind TEXT NOT NULL,
              target TEXT NOT NULL,
              created_at TEXT NOT NULL,
              attempts INTEGER NOT NULL DEFAULT 0,
              last_attempt_at TEXT
            );
            """
        )

    def prepare(self, sql):
        return _Statement(self.conn, sql)

    def rows(self):
        return [dict(row) for row in self.conn.execute(
            "SELECT item_id, kind, target, attempts"
            " FROM account_deletion_cleanup_pending ORDER BY item_id"
        ).fetchall()]


class _Bucket:
    def __init__(self, *, failing=()):
        self.failing = set(failing)
        self.deleted = []

    def delete(self, key):
        if key in self.failing:
            raise RuntimeError(BODY)
        self.deleted.append(key)


# --- 1. tus attachment cleanup queues failed R2 keys for the daily drain ------

def _attachment_request(db):
    return request_stub(state=SimpleNamespace(
        chat_attachment_store=SimpleNamespace(
            save=returns(SAVED), r2_bucket=SimpleNamespace(delete=broken)),
        history_store=SimpleNamespace(db=db),
    ))


async def test_attachment_cleanup_success_is_unchanged(monkeypatch, caplog):
    calls = []

    async def record(binding, **fields):
        calls.append(fields)
        return True

    monkeypatch.setattr(tca, "record_attachment", record)
    db = _PendingDb()
    log = tca._LOG.name
    meta = {"scope": {"user_id": OWNER}, "filename": "a.txt", "media_type": "text/plain"}
    with caplog.at_level(logging.WARNING, logger=log):
        result = await tca._finalize(_attachment_request(db), "/missing", meta)
    assert result["status"] == 201
    assert result["body"]["file"]["file_id"] == FILE_ID
    assert len(calls) == 1 and calls[0]["attachment_id"] == FILE_ID
    assert db.rows() == []
    assert records(caplog, log) == []


async def test_attachment_cleanup_delete_failure_queues_and_drain_deletes(
    monkeypatch, caplog,
):
    async def fail_record(*args, **kwargs):
        raise RuntimeError(BODY)

    failed_key = attachment_object_keys(OWNER, FILE_ID)[0]
    db = _PendingDb()
    request = request_stub(state=SimpleNamespace(
        chat_attachment_store=SimpleNamespace(
            save=returns(SAVED),
            r2_bucket=_Bucket(failing={failed_key})),
        history_store=SimpleNamespace(db=db),
    ))
    monkeypatch.setattr(tca, "record_attachment", fail_record)
    meta = {"scope": {"user_id": OWNER}, "filename": "a.txt", "media_type": "text/plain"}
    log = tca._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        result = await tca._finalize(request, "/missing", meta)
    assert result == {"status": 503, "body": {"ok": False, "error": {
        "code": "chat_attachment_unavailable",
        "message": "첨부 파일을 현재 저장할 수 없습니다."}}}
    only_entry(caplog, log, event="tus_chat_attachment",
               stage="attachment_cleanup_delete")
    rows = db.rows()
    assert len(rows) == 1
    assert rows[0]["item_id"] == item_id("r2_key", failed_key)
    assert rows[0]["kind"] == "r2_key" and rows[0]["target"] == failed_key
    assert rows[0]["attempts"] == 0

    retry_bucket = _Bucket()
    outcome = await drain(db, CleanupPorts(bucket=retry_bucket))
    assert outcome["done"] == 1 and outcome["pending"] == 0
    assert retry_bucket.deleted == [failed_key]
    assert db.rows() == []


# --- 2. failed first turn: retry, log, mark deleted, daily purge removes ------

class _CleanupStore:
    def __init__(self, *, delete_failures=0, mark_failures=0):
        self.delete_failures = delete_failures
        self.mark_failures = mark_failures
        self.calls = []

    async def _run(self, sql, *params):
        self.calls.append((sql, params))
        if sql.startswith("DELETE FROM conversations") and self.delete_failures:
            self.delete_failures -= 1
            raise RuntimeError(BODY)
        if sql.startswith("UPDATE conversations SET deleted_at") and self.mark_failures:
            self.mark_failures -= 1
            raise RuntimeError(BODY)
        return {"meta": {"changes": 1}}


async def test_failed_first_turn_cleanup_success_is_unchanged(caplog):
    store = _CleanupStore()
    log = ecc._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        removed = await discard_failed_first_turn(
            store, CONVERSATION, OWNER, PRODUCT_SCOPE_CHAT)
    assert removed is True
    assert [sql.split()[0] for sql, _ in store.calls] == ["DELETE", "DELETE"]
    assert records(caplog, log) == []


async def test_failed_first_turn_cleanup_retries_once_and_succeeds(caplog):
    store = _CleanupStore(delete_failures=1)
    log = ecc._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        removed = await discard_failed_first_turn(
            store, CONVERSATION, OWNER, PRODUCT_SCOPE_CHAT)
    assert removed is True
    assert len(store.calls) == 4
    assert records(caplog, log) == []


async def test_failed_first_turn_cleanup_persistent_failure_logs_and_marks_deleted(
    caplog,
):
    store = _CleanupStore(delete_failures=2)
    log = ecc._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        removed = await discard_failed_first_turn(
            store, CONVERSATION, OWNER, PRODUCT_SCOPE_CHAT)
    assert removed is False
    only_entry(caplog, log, event="history_store_conversations",
               stage="discard_failed_first_turn")
    mark = [call for call in store.calls if call[0].startswith("UPDATE conversations SET deleted_at")]
    assert len(mark) == 1
    assert mark[0][1][1:] == (CONVERSATION, OWNER, PRODUCT_SCOPE_CHAT)


async def test_failed_first_turn_mark_failure_logs_both_stages(caplog):
    store = _CleanupStore(delete_failures=2, mark_failures=2)
    log = ecc._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        removed = await discard_failed_first_turn(
            store, CONVERSATION, OWNER, PRODUCT_SCOPE_CHAT)
    assert removed is False
    stages = [json.loads(r.getMessage())["stage"] for r in records(caplog, log)]
    assert stages == ["discard_failed_first_turn", "mark_failed_first_turn_deleted"]


async def test_failed_first_turn_append_marks_row_then_daily_purge_removes(caplog):
    conn = migrated_connection(":memory:", row_factory=sqlite3.Row)
    try:
        conn.execute(
            "INSERT INTO users(id,auth_provider,provider_subject,email,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?)",
            (OWNER, "google", "subject-owner", "owner@example.test",
             "2026-12-21T00:00:00Z", "2026-12-21T00:00:00Z"),
        )
        store = D1HistoryStore(SqliteD1(conn))
        original_run = store._run

        async def flaky_run(sql, *params):
            if "INSERT INTO messages" in sql and "WITH next_sequence" in sql:
                raise RuntimeError("synthetic first turn failure")
            if sql.startswith("DELETE FROM conversations"):
                raise RuntimeError("synthetic cleanup failure")
            return await original_run(sql, *params)

        store._run = flaky_run
        log = ecc._LOG.name
        with caplog.at_level(logging.WARNING, logger=log):
            with pytest.raises(RuntimeError, match="synthetic first turn failure"):
                await store.append_exchange(
                    OWNER, None, "질문", "답", product_scope=PRODUCT_SCOPE_CHAT)
        rows = conn.execute("SELECT id, deleted_at FROM conversations").fetchall()
        assert len(rows) == 1 and rows[0]["deleted_at"]
        assert conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0
        only_entry(caplog, log, event="history_store_conversations",
                   stage="discard_failed_first_turn")
        assert await store.list_conversations(
            OWNER, product_scope=PRODUCT_SCOPE_CHAT) == []

        purged = await purge_empty_conversations(SqliteD1(conn))
        assert purged == {"conversations": 1}
        assert conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0] == 0
    finally:
        conn.close()


async def test_daily_purge_deletes_only_marked_empty_conversations():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript(
            """
            CREATE TABLE conversations (id TEXT PRIMARY KEY, deleted_at TEXT);
            CREATE TABLE messages (id TEXT PRIMARY KEY, conversation_id TEXT);
            INSERT INTO conversations(id, deleted_at) VALUES
              ('chat_marked_empty', '2026-12-21T00:00:00Z'),
              ('chat_live_empty', NULL),
              ('chat_marked_with_message', '2026-12-20T00:00:00Z'),
              ('chat_live_with_message', NULL);
            INSERT INTO messages(id, conversation_id) VALUES
              ('msg_1', 'chat_marked_with_message'),
              ('msg_2', 'chat_live_with_message');
            """
        )
        binding = SqliteD1(conn)
        counted = await purge_empty_conversations(binding, dry_run=True)
        assert counted == {"conversations": 1}
        assert conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0] == 4

        purged = await purge_empty_conversations(binding)
        assert purged == {"conversations": 1}
        left = [row["id"] for row in conn.execute(
            "SELECT id FROM conversations ORDER BY id")]
        assert left == [
            "chat_live_empty", "chat_live_with_message", "chat_marked_with_message"]
        with pytest.raises(ValueError, match="batch_size"):
            await purge_empty_conversations(binding, batch_size=0)
    finally:
        conn.close()


# --- 3. partial/failed status stamp retries, logs, and never looks complete ---

class _StatusStore:
    def __init__(self, *, status_failures=0, content_failures=0):
        self.status_failures = status_failures
        self.content_failures = content_failures
        self.calls = []

    async def run(self, sql, *params):
        if "SET status=" in sql:
            self.calls.append(("status", params))
            if self.status_failures:
                self.status_failures -= 1
                raise RuntimeError(BODY)
        elif "SET content=" in sql:
            self.calls.append(("content", params))
            if self.content_failures:
                self.content_failures -= 1
                raise RuntimeError(BODY)
        else:
            self.calls.append(("sources", params))
        return {"meta": {"changes": 1}}


def _store_with(status_store):
    store = StoreCore(SimpleNamespace())
    store._run = status_store.run
    return store


async def test_status_stamp_success_is_unchanged(caplog):
    status_store = _StatusStore()
    log = "app.history_store_core"
    with caplog.at_level(logging.WARNING, logger=log):
        await _store_with(status_store)._stamp_assistant_sources(
            None, "msg_1", CONVERSATION, status="partial")
    assert status_store.calls == [
        ("status", ("partial", "msg_1", CONVERSATION))]
    assert records(caplog, log) == []


async def test_status_stamp_first_failure_retries_and_succeeds(caplog):
    status_store = _StatusStore(status_failures=1)
    log = "app.history_store_core"
    with caplog.at_level(logging.WARNING, logger=log):
        await _store_with(status_store)._stamp_assistant_sources(
            None, "msg_1", CONVERSATION, status="failed")
    assert [kind for kind, _ in status_store.calls] == ["status", "status"]
    assert records(caplog, log) == []


@pytest.mark.parametrize("status", ["partial", "failed"])
async def test_status_stamp_persistent_failure_logs_and_replaces_body(
    status, caplog,
):
    status_store = _StatusStore(status_failures=2)
    log = "app.history_store_core"
    with caplog.at_level(logging.WARNING, logger=log):
        await _store_with(status_store)._stamp_assistant_sources(
            None, "msg_1", CONVERSATION, status=status)
    only_entry(caplog, log, event="history_store_core",
               stage="stamp_assistant_status")
    assert [kind for kind, _ in status_store.calls] == ["status", "status", "content"]
    assert status_store.calls[-1][1] == (COPY_INTERRUPTED, "msg_1", CONVERSATION)
    detail = annotate_failed_messages({"messages": [
        {"role": "assistant", "content": COPY_INTERRUPTED, "status": "complete"},
    ]})
    last = detail["messages"][-1]
    assert last["failed"] is True and last["error_code"] == "interrupted"


async def test_status_stamp_fallback_failure_logs_both_stages(caplog):
    status_store = _StatusStore(status_failures=2, content_failures=2)
    log = "app.history_store_core"
    with caplog.at_level(logging.WARNING, logger=log):
        await _store_with(status_store)._stamp_assistant_sources(
            None, "msg_1", CONVERSATION, status="partial")
    stages = [json.loads(r.getMessage())["stage"] for r in records(caplog, log)]
    assert stages == ["stamp_assistant_status", "stamp_assistant_failure_copy"]
    assert [kind for kind, _ in status_store.calls] == [
        "status", "status", "content", "content"]


async def test_status_stamp_success_also_saves_sources(caplog):
    status_store = _StatusStore()
    log = "app.history_store_core"
    source = {"url": "https://example.com/a", "title": "A",
              "retrieved_at": "2026-12-21T00:00:00Z"}
    with caplog.at_level(logging.WARNING, logger=log):
        await _store_with(status_store)._stamp_assistant_sources(
            [source], "msg_1", CONVERSATION, status="partial")
    assert [kind for kind, _ in status_store.calls] == ["status", "sources"]
    assert records(caplog, log) == []


# --- 4. incomplete-save hook failure still carries save_notice ---------------

class _TimeoutStream:
    def __aiter__(self):
        async def gen():
            if False:
                yield None
            raise asyncio.TimeoutError()
        return gen()

    async def aclose(self):
        return None


async def _ndjson_frames(on_incomplete, *, notice_language=None):
    bridge = SimpleNamespace(
        start_stream=lambda **kwargs: _TimeoutStream(),
        start=broken,
    )
    timing = SimpleNamespace(mark=lambda *args: None, emit=lambda: None)
    return [
        json.loads(chunk)
        async for chunk in os_.ndjson_answer(
            bridge=bridge, stream_kwargs={}, buffered_kwargs={},
            timing=timing, on_completed=returns({}),
            timeout_seconds=5, idle_seconds=5,
            on_incomplete=on_incomplete,
            notice_language=notice_language,
        )
    ]


async def test_ndjson_incomplete_hook_success_is_unchanged(caplog):
    async def hook(*args):
        return {"save_notice": "saved-by-hook"}

    log = os_._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        frames = await _ndjson_frames(hook)
    assert frames[-1] == {
        "type": "error", "code": "upstream_timeout",
        "save_notice": "saved-by-hook",
    }
    assert records(caplog, log) == []


async def test_ndjson_incomplete_hook_failure_logs_and_adds_save_notice(caplog):
    async def hook(*args):
        raise RuntimeError(BODY)

    log = os_._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        frames = await _ndjson_frames(hook, notice_language="en")
    assert frames[-1] == {
        "type": "error", "code": "upstream_timeout",
        "save_notice": SAVE_FAILED_NOTICE_TEXTS["en"],
    }
    assert BODY not in json.dumps(frames, ensure_ascii=False)
    only_entry(caplog, log, event="orchestration_stream",
               stage="incomplete_hook")


async def test_ndjson_incomplete_hook_failure_defaults_to_korean_notice(caplog):
    async def hook(*args):
        raise RuntimeError(BODY)

    log = os_._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        frames = await _ndjson_frames(hook)
    assert frames[-1]["save_notice"] == SAVE_FAILED_NOTICE_TEXTS["ko"]

"""#10034: deleted/abandoned R2 objects retry through the daily cleanup pending list."""
from __future__ import annotations

import asyncio
import json
import logging
import sqlite3

import pytest

from app import workspace_storage
from app.account_cleanup_pending import CleanupPorts, drain, item_id
from app.history_store_core import StoreCore
from app.workspace_storage import (
    WorkspaceDocumentStore, WorkspaceStorageError,
)
from _support.workspace_storage_fakes import MemoryMetadata, MemoryR2
from _support.web_quote_xlsx_editor import quote_fixture

OWNER = "usr_quote_owner"
WORKSPACE = "owner:usr_quote_owner"
RUN = "run_web_quote_one"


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
            raise RuntimeError("synthetic delete failure")
        self.deleted.append(key)


def _warnings(caplog, logger_name=None):
    return [
        record for record in caplog.records
        if record.levelno == logging.WARNING
        and (logger_name is None or record.name == logger_name)
    ]


def _entry(record):
    payload = json.loads(record.getMessage())
    assert set(payload) == {"event", "stage", "exception", "at"}
    return payload


async def test_full_key_delete_success_is_silent_and_queues_nothing(caplog):
    db = _PendingDb()
    bucket = _Bucket()
    store = StoreCore(db, full_context_bucket=bucket)
    with caplog.at_level(logging.WARNING):
        await store._delete_full_keys(["key/one", "key/two"])
    assert bucket.deleted == ["key/one", "key/two"]
    assert db.rows() == []
    assert _warnings(caplog) == []


async def test_full_key_delete_failure_logs_queues_and_daily_drain_removes(
        caplog):
    db = _PendingDb()
    bucket = _Bucket(failing={"claw-model-context/v1/chat_1/msg_1.utf8"})
    store = StoreCore(db, full_context_bucket=bucket)
    key = "claw-model-context/v1/chat_1/msg_1.utf8"
    with caplog.at_level(logging.WARNING):
        await store._delete_full_keys([key])
    logs = _warnings(caplog, "app.history_store_core")
    assert len(logs) == 1
    payload = _entry(logs[0])
    assert (payload["event"], payload["stage"], payload["exception"]) == (
        "history_store_core", "delete_full_keys", "RuntimeError")
    assert payload["at"].endswith(":delete")
    rows = db.rows()
    assert len(rows) == 1
    assert rows[0]["item_id"] == item_id("r2_key", key)
    assert rows[0]["kind"] == "r2_key"
    assert rows[0]["target"] == key
    assert rows[0]["attempts"] == 0

    retry_bucket = _Bucket()
    outcome = await drain(db, CleanupPorts(bucket=retry_bucket))
    assert outcome["done"] == 1 and outcome["pending"] == 0
    assert retry_bucket.deleted == [key]
    assert db.rows() == []


async def test_full_key_delete_drain_failure_keeps_row_and_logs(caplog):
    db = _PendingDb()
    key = "claw-model-context/v1/chat_2/msg_2.utf8"
    store = StoreCore(
        db, full_context_bucket=_Bucket(failing={key}))
    with caplog.at_level(logging.WARNING):
        await store._delete_full_keys([key])
    with caplog.at_level(logging.WARNING):
        outcome = await drain(
            db, CleanupPorts(bucket=_Bucket(failing={key})))
    assert outcome["failed"] == 1 and outcome["pending"] == 1
    rows = db.rows()
    assert len(rows) == 1 and rows[0]["attempts"] == 1
    drain_logs = _warnings(caplog, "padiem_chat.account_cleanup")
    assert any(
        _entry(record)["stage"] == "drain_item" for record in drain_logs
    )
    working = _Bucket()
    outcome = await drain(db, CleanupPorts(bucket=working))
    assert outcome["done"] == 1 and outcome["pending"] == 0
    assert working.deleted == [key]


async def _workspace_fixture():
    db = _PendingDb()
    metadata = MemoryMetadata()
    metadata.db = db
    r2 = MemoryR2()
    store = WorkspaceDocumentStore(metadata, r2)
    source = await store.put_web_xlsx(
        tenant_id=WORKSPACE, owner_id=OWNER, workspace_id=WORKSPACE,
        filename="test-quote.xlsx", body=quote_fixture(),
    )
    copy = await store.create_approved_web_xlsx_workcopy(
        tenant_id=WORKSPACE, owner_id=OWNER, workspace_id=WORKSPACE,
        source_document_id=source["document_id"],
        expected_source_sha256=source["source_sha256"],
        run_id=RUN, grant_verifier=lambda **kwargs: True,
    )
    return store, metadata, r2, db, source, copy


def _scope(source, copy):
    return dict(
        tenant_id=WORKSPACE, owner_id=OWNER, workspace_id=WORKSPACE,
        run_id=RUN, source_document_id=source["document_id"],
        expected_source_sha256=source["source_sha256"],
        workcopy_document_id=copy["workcopy_document_id"],
        school_name="광주대학교", supply_amount=99_200_000,
    )


async def test_revision_success_is_unchanged_and_queues_nothing(caplog):
    store, _metadata, r2, db, source, copy = await _workspace_fixture()
    with caplog.at_level(logging.WARNING):
        result = await store.create_authorized_web_quote_revision(
            **_scope(source, copy), write_grant_verifier=lambda **kw: True)
    assert result["revised_xlsx_created"] is True
    assert len(r2.objects) == 3
    assert db.rows() == []
    assert _warnings(caplog) == []


async def test_revision_cleanup_failure_logs_queues_and_daily_drain_removes(
        caplog):
    store, metadata, r2, db, source, copy = await _workspace_fixture()
    original_keys = set(r2.objects)

    async def broken_insert(_):
        raise RuntimeError("synthetic D1 outage")

    deleted_attempts = []

    async def failing_delete(key):
        deleted_attempts.append(key)
        raise RuntimeError("synthetic R2 cleanup outage")

    metadata.insert = broken_insert
    r2.delete = failing_delete
    with caplog.at_level(logging.WARNING):
        with pytest.raises(WorkspaceStorageError, match="revision storage unavailable"):
            await store.create_authorized_web_quote_revision(
                **_scope(source, copy), write_grant_verifier=lambda **kw: True)
    revision_key = r2.put_calls[-1][0]
    assert revision_key not in original_keys
    assert revision_key in r2.objects
    assert deleted_attempts == [revision_key]
    logs = _warnings(caplog, "app.workspace_storage")
    assert len(logs) == 1
    payload = _entry(logs[0])
    assert (payload["event"], payload["stage"], payload["exception"]) == (
        "workspace_storage", "web_quote_revision_cleanup", "RuntimeError")
    assert payload["at"].endswith(":failing_delete")
    rows = db.rows()
    assert len(rows) == 1
    assert rows[0]["item_id"] == item_id("r2_key", revision_key)
    assert rows[0]["kind"] == "r2_key"
    assert rows[0]["target"] == revision_key
    assert rows[0]["attempts"] == 0

    retry_bucket = _Bucket()
    outcome = await drain(db, CleanupPorts(bucket=retry_bucket))
    assert outcome["done"] == 1 and outcome["pending"] == 0
    assert retry_bucket.deleted == [revision_key]
    assert db.rows() == []


async def test_revision_cleanup_drain_failure_keeps_row_and_logs(caplog):
    store, metadata, r2, db, source, copy = await _workspace_fixture()

    async def broken_insert(_):
        raise RuntimeError("synthetic D1 outage")

    async def failing_delete(key):
        raise RuntimeError("synthetic R2 cleanup outage")

    metadata.insert = broken_insert
    r2.delete = failing_delete
    with caplog.at_level(logging.WARNING):
        with pytest.raises(WorkspaceStorageError):
            await store.create_authorized_web_quote_revision(
                **_scope(source, copy), write_grant_verifier=lambda **kw: True)
    revision_key = r2.put_calls[-1][0]
    with caplog.at_level(logging.WARNING):
        outcome = await drain(
            db, CleanupPorts(bucket=_Bucket(failing={revision_key})))
    assert outcome["failed"] == 1 and outcome["pending"] == 1
    rows = db.rows()
    assert len(rows) == 1 and rows[0]["target"] == revision_key
    assert rows[0]["attempts"] == 1
    assert any(
        _entry(record)["stage"] == "drain_item"
        for record in _warnings(caplog, "padiem_chat.account_cleanup")
    )
    working = _Bucket()
    outcome = await drain(db, CleanupPorts(bucket=working))
    assert outcome["done"] == 1 and outcome["pending"] == 0
    assert working.deleted == [revision_key]

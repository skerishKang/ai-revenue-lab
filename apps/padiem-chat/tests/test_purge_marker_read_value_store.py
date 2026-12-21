"""A "being deleted" marker is released only when it still holds the value that was read.

A stale-marker release reads the marker and then writes it away. If another request
writes a fresh marker in between, the old release must not clear that new claim.
These tests drive the real stores over migrated SQLite (and the in-memory calendar
reference store) to prove both the refused old-value release and the normal release.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
import sqlite3

import pytest

from app.calendar_contracts import AppointmentType, CalendarAppointment, CalendarWorkLog
from app.calendar_store import D1CalendarStore, InMemoryCalendarStore
from app.d1_sqlite import SqliteD1
from app.history import D1HistoryStore, PRODUCT_SCOPE_CHAT
from app.project_files import D1ProjectFileStore
from app.saved_outputs import D1SavedOutputStore
from _support.migrated_db_template import migrated_connection

OWNER = "usr_" + "a" * 32
WS = "ws_shared"
PROJECT = "proj_" + "c" * 32
CONVERSATION = "chat_" + "d" * 32
STAMP = "2026-01-01T00:00:00.000Z"
NEW_MARKER = "2099-01-01T00:00:00.000Z"
NEW_MARKER_DT = datetime(2099, 1, 1, tzinfo=timezone.utc)


class Bucket:
    def put(self, key, body, httpMetadata=None):
        pass

    def get(self, key):
        return None

    def delete(self, key):
        pass


@pytest.fixture
def db(tmp_path):
    connection = migrated_connection(tmp_path / "chat.sqlite3", row_factory=sqlite3.Row)
    try:
        connection.execute(
            "INSERT INTO users (id, auth_provider, provider_subject, email, created_at, updated_at) "
            "VALUES (?, 'google', ?, ?, ?, ?)",
            (OWNER, "subject-" + OWNER[-1], f"{OWNER[-1]}@example.test", STAMP, STAMP))
        connection.execute(
            "INSERT INTO projects (id, user_id, name, created_at, updated_at) VALUES (?,?,?,?,?)",
            (PROJECT, OWNER, "프로젝트", STAMP, STAMP))
        connection.execute(
            "INSERT INTO conversations (id, user_id, title, created_at, updated_at) VALUES (?,?,?,?,?)",
            (CONVERSATION, OWNER, "대화", STAMP, STAMP))
        yield connection
    finally:
        connection.close()


def _scalar(db, sql, *values):
    row = db.execute(sql, values).fetchone()
    return row[0] if row else None


@pytest.fixture
def calendar_store(db):
    return D1CalendarStore(SqliteD1(db))


@pytest.fixture
def history(db):
    return D1HistoryStore(SqliteD1(db), full_context_bucket=Bucket())


@pytest.fixture
def saved_store(db):
    return D1SavedOutputStore(SqliteD1(db))


@pytest.fixture
def project_store(db):
    return D1ProjectFileStore(SqliteD1(db))


async def _appointment(store):
    return await store.add_appointment(CalendarAppointment.create(
        workspace_id=WS, owner_id=OWNER, appointment_type=AppointmentType.DATE_ONLY,
        title="약속", date_val="2026-12-20",
    ))


async def _work_log(store):
    return await store.add_work_log(CalendarWorkLog.create(
        workspace_id=WS, owner_id=OWNER, date_val="2026-12-20", title="기록", content="본문",
    ))


async def test_appointment_unmark_keeps_a_newer_marker_and_releases_its_own(calendar_store, db):
    item = await _appointment(calendar_store)
    assert await calendar_store.trash_appointment(WS, OWNER, item.appointment_id) is True
    assert await calendar_store.mark_appointment_purging(WS, OWNER, item.appointment_id) is True
    read = (await calendar_store.get_trashed_appointment(
        WS, item.appointment_id, owner_id=OWNER)).purging_at
    assert read is not None

    db.execute(
        "UPDATE padiem_calendar_appointment SET purging_at=? WHERE id=?",
        (NEW_MARKER, item.appointment_id))
    assert await calendar_store.unmark_appointment_purging(
        WS, OWNER, item.appointment_id, purging_at=read) is False
    assert _scalar(db, "SELECT purging_at FROM padiem_calendar_appointment WHERE id=?",
                   item.appointment_id) == NEW_MARKER

    assert await calendar_store.unmark_appointment_purging(
        WS, OWNER, item.appointment_id, purging_at=NEW_MARKER_DT) is True
    assert _scalar(db, "SELECT purging_at FROM padiem_calendar_appointment WHERE id=?",
                   item.appointment_id) is None

    assert await calendar_store.mark_appointment_purging(WS, OWNER, item.appointment_id) is True
    own = (await calendar_store.get_trashed_appointment(
        WS, item.appointment_id, owner_id=OWNER)).purging_at
    assert await calendar_store.unmark_appointment_purging(
        WS, OWNER, item.appointment_id, purging_at=own) is True
    assert _scalar(db, "SELECT purging_at FROM padiem_calendar_appointment WHERE id=?",
                   item.appointment_id) is None


async def test_work_log_unmark_keeps_a_newer_marker_and_releases_its_own(calendar_store, db):
    item = await _work_log(calendar_store)
    assert await calendar_store.trash_work_log(WS, OWNER, item.log_id) is True
    assert await calendar_store.mark_work_log_purging(WS, OWNER, item.log_id) is True
    read = (await calendar_store.get_trashed_work_log(
        WS, item.log_id, owner_id=OWNER)).purging_at
    assert read is not None

    db.execute(
        "UPDATE padiem_calendar_work_log SET purging_at=? WHERE id=?",
        (NEW_MARKER, item.log_id))
    assert await calendar_store.unmark_work_log_purging(
        WS, OWNER, item.log_id, purging_at=read) is False
    assert _scalar(db, "SELECT purging_at FROM padiem_calendar_work_log WHERE id=?",
                   item.log_id) == NEW_MARKER

    assert await calendar_store.unmark_work_log_purging(
        WS, OWNER, item.log_id, purging_at=NEW_MARKER_DT) is True
    assert _scalar(db, "SELECT purging_at FROM padiem_calendar_work_log WHERE id=?",
                   item.log_id) is None

    assert await calendar_store.mark_work_log_purging(WS, OWNER, item.log_id) is True
    own = (await calendar_store.get_trashed_work_log(
        WS, item.log_id, owner_id=OWNER)).purging_at
    assert await calendar_store.unmark_work_log_purging(
        WS, OWNER, item.log_id, purging_at=own) is True
    assert _scalar(db, "SELECT purging_at FROM padiem_calendar_work_log WHERE id=?",
                   item.log_id) is None


async def test_memory_calendar_unmark_checks_the_read_marker():
    store = InMemoryCalendarStore()
    appointment = await _appointment(store)
    log = await _work_log(store)
    for item, key, mark, unmark in (
        (appointment, "appointment_id", store.mark_appointment_purging, store.unmark_appointment_purging),
        (log, "log_id", store.mark_work_log_purging, store.unmark_work_log_purging),
    ):
        item_id = getattr(item, key)
        if key == "appointment_id":
            assert await store.trash_appointment(WS, OWNER, item_id) is True
        else:
            assert await store.trash_work_log(WS, OWNER, item_id) is True
        assert await mark(WS, OWNER, item_id) is True
        store_map = store._appointments if key == "appointment_id" else store._work_logs
        read = store_map[WS][item_id].purging_at
        store_map[WS][item_id] = replace(store_map[WS][item_id], purging_at=NEW_MARKER_DT)
        assert await unmark(WS, OWNER, item_id, purging_at=read) is False
        assert store_map[WS][item_id].purging_at == NEW_MARKER_DT
        assert await unmark(WS, OWNER, item_id, purging_at=NEW_MARKER_DT) is True
        assert store_map[WS][item_id].purging_at is None
        assert await mark(WS, OWNER, item_id) is True
        own = store_map[WS][item_id].purging_at
        assert await unmark(WS, OWNER, item_id, purging_at=own) is True
        assert store_map[WS][item_id].purging_at is None


async def test_conversation_unmark_keeps_a_newer_marker_and_releases_its_own(history, db):
    cid = await history.append_exchange(
        OWNER, None, "제목", "답변", product_scope=PRODUCT_SCOPE_CHAT)
    assert await history.trash_conversation(
        OWNER, cid, product_scope=PRODUCT_SCOPE_CHAT) is True
    marked = await history.mark_conversation_purging(
        OWNER, cid, product_scope=PRODUCT_SCOPE_CHAT)
    assert marked

    db.execute("UPDATE conversations SET purging_at=? WHERE id=?", (NEW_MARKER, cid))
    assert await history.unmark_conversation_purging(
        OWNER, cid, product_scope=PRODUCT_SCOPE_CHAT, purging_at=marked) is False
    assert _scalar(db, "SELECT purging_at FROM conversations WHERE id=?", cid) == NEW_MARKER

    assert await history.unmark_conversation_purging(
        OWNER, cid, product_scope=PRODUCT_SCOPE_CHAT, purging_at=NEW_MARKER) is True
    assert _scalar(db, "SELECT purging_at FROM conversations WHERE id=?", cid) is None

    own = await history.mark_conversation_purging(
        OWNER, cid, product_scope=PRODUCT_SCOPE_CHAT)
    assert await history.unmark_conversation_purging(
        OWNER, cid, product_scope=PRODUCT_SCOPE_CHAT, purging_at=own) is True
    assert _scalar(db, "SELECT purging_at FROM conversations WHERE id=?", cid) is None


async def test_saved_output_unmark_keeps_a_newer_marker_and_releases_its_own(saved_store, db):
    output = await saved_store.create_output(
        OWNER, "저장한 답변", "본문", CONVERSATION, PROJECT)
    assert await saved_store.trash_output(OWNER, output.id) is True
    assert await saved_store.mark_output_purging(OWNER, output.id) is True
    read = (await saved_store.get_trashed_output(OWNER, output.id)).purging_at
    assert read

    db.execute("UPDATE saved_outputs SET purging_at=? WHERE id=?", (NEW_MARKER, output.id))
    assert await saved_store.unmark_output_purging(
        OWNER, output.id, purging_at=read) is False
    assert _scalar(db, "SELECT purging_at FROM saved_outputs WHERE id=?", output.id) == NEW_MARKER

    assert await saved_store.unmark_output_purging(
        OWNER, output.id, purging_at=NEW_MARKER) is True
    assert _scalar(db, "SELECT purging_at FROM saved_outputs WHERE id=?", output.id) is None

    assert await saved_store.mark_output_purging(OWNER, output.id) is True
    own = (await saved_store.get_trashed_output(OWNER, output.id)).purging_at
    assert await saved_store.unmark_output_purging(
        OWNER, output.id, purging_at=own) is True
    assert _scalar(db, "SELECT purging_at FROM saved_outputs WHERE id=?", output.id) is None


async def test_project_file_unmark_keeps_a_newer_marker_and_releases_its_own(project_store, db):
    record = await project_store.create_file(
        OWNER, PROJECT, "보고서.txt", "text/plain", "본문")
    assert await project_store.trash_file(OWNER, PROJECT, record.id) is True
    assert await project_store.mark_file_purging(OWNER, PROJECT, record.id) is True
    read = (await project_store.get_trashed_file(
        OWNER, PROJECT, record.id)).purging_at
    assert read

    db.execute("UPDATE project_files SET purging_at=? WHERE id=?", (NEW_MARKER, record.id))
    assert await project_store.unmark_file_purging(
        OWNER, PROJECT, record.id, purging_at=read) is False
    assert _scalar(db, "SELECT purging_at FROM project_files WHERE id=?", record.id) == NEW_MARKER

    assert await project_store.unmark_file_purging(
        OWNER, PROJECT, record.id, purging_at=NEW_MARKER) is True
    assert _scalar(db, "SELECT purging_at FROM project_files WHERE id=?", record.id) is None

    assert await project_store.mark_file_purging(OWNER, PROJECT, record.id) is True
    own = (await project_store.get_trashed_file(
        OWNER, PROJECT, record.id)).purging_at
    assert await project_store.unmark_file_purging(
        OWNER, PROJECT, record.id, purging_at=own) is True
    assert _scalar(db, "SELECT purging_at FROM project_files WHERE id=?", record.id) is None

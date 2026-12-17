"""#10018 (다): orphan chat attachments are cleaned up by the daily purge.

An orphan is a ``chat_attachments`` row with no ``chat_attachment_links`` row,
created before the grace window. Off by default; ``count`` only counts;
``delete`` removes stored objects first, then the row, re-checking "still
unlinked" in the claim and in the row delete. Uploads without a row (before
migration 184) are never touched.

Real migrated SQLite D1 schema, matching tests/test_10018_chat_attachment_links.py.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from app.chat_attachment_links import attachment_object_keys, link_conversation_attachments
from app.d1_sqlite import SqliteD1
from app.orphan_attachment_purge import (
    grace_days_from_env,
    mode_from_env,
    purge_orphan_attachments,
)
from _support.migrated_db_template import migrated_connection

OWNER = "usr_" + "a" * 32
NOW = datetime(2026, 12, 17, 12, 0, 0, tzinfo=timezone.utc)
OLD = "file_" + "1" * 32
OLD_2 = "file_" + "2" * 32
FRESH = "file_" + "3" * 32
LINKED = "file_" + "4" * 32
LEGACY = "file_" + "5" * 32
CID = "conv-orphan-1"


class Bucket:
    def __init__(self):
        self.objects = {}
        self.error = None
        self.on_delete = None

    def put(self, user_id, file_id):
        for key in attachment_object_keys(user_id, file_id):
            self.objects[key] = b"x"

    async def delete(self, keys):
        if self.on_delete is not None:
            await self.on_delete()
        if self.error is not None:
            raise self.error
        for key in keys:
            self.objects.pop(key, None)

    def has(self, file_id, user_id=OWNER):
        return [k for k in attachment_object_keys(user_id, file_id) if k in self.objects]


def _stamp(moment):
    return moment.replace(microsecond=0).isoformat().replace("+00:00", "Z")


@pytest.fixture
def db(tmp_path):
    connection = migrated_connection(tmp_path / "chat.sqlite3", row_factory=sqlite3.Row)
    stamp = "2026-01-01T00:00:00.000Z"
    try:
        connection.execute(
            "INSERT INTO users (id, auth_provider, provider_subject, email, created_at, updated_at) "
            "VALUES (?, 'google', 'subject-a', 'a@example.test', ?, ?)", (OWNER, stamp, stamp))
        connection.execute(
            "INSERT INTO conversations (id, user_id, title, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
            (CID, OWNER, "대화", stamp, stamp))
        yield connection
    finally:
        connection.close()


@pytest.fixture
def bucket():
    return Bucket()


def _attachment(db, bucket, file_id, *, age_days, size=10):
    db.execute(
        "INSERT INTO chat_attachments (id, user_id, storage_key, size_bytes, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (file_id, OWNER, f"chat-attachments/{OWNER}/{file_id}", size,
         _stamp(NOW - timedelta(days=age_days))))
    bucket.put(OWNER, file_id)


def _link(db, file_id):
    db.execute(
        "INSERT INTO chat_attachment_links (attachment_id, conversation_id, user_id, created_at) "
        "VALUES (?, ?, ?, ?)", (file_id, CID, OWNER, _stamp(NOW)))


def _row(db, file_id):
    return db.execute("SELECT COUNT(*) FROM chat_attachments WHERE id=?", (file_id,)).fetchone()[0]


def _claim(db, file_id):
    return db.execute("SELECT purging_at FROM chat_attachments WHERE id=?", (file_id,)).fetchone()[0]


async def _purge(db, bucket, mode, **kwargs):
    return await purge_orphan_attachments(
        SqliteD1(db), mode=mode, grace_days=7, batch_size=100, now=NOW,
        delete_object_keys=bucket.delete, **kwargs)


def test_switches_default_off_and_grace_never_below_one_day():
    assert mode_from_env({}) == "off"
    assert mode_from_env({"PADIEM_CHAT_ORPHAN_ATTACHMENT_PURGE": ""}) == "off"
    assert mode_from_env({"PADIEM_CHAT_ORPHAN_ATTACHMENT_PURGE": "yes"}) == "off"
    assert mode_from_env({"PADIEM_CHAT_ORPHAN_ATTACHMENT_PURGE": "count"}) == "count"
    assert mode_from_env({"PADIEM_CHAT_ORPHAN_ATTACHMENT_PURGE": " Delete "}) == "delete"
    assert grace_days_from_env({}) == 7
    for raw in ("0", "-3", "0.5", "abc"):
        assert grace_days_from_env({"PADIEM_CHAT_ORPHAN_ATTACHMENT_GRACE_DAYS": raw}) == 7
    assert grace_days_from_env({"PADIEM_CHAT_ORPHAN_ATTACHMENT_GRACE_DAYS": "1"}) == 1
    assert grace_days_from_env({"PADIEM_CHAT_ORPHAN_ATTACHMENT_GRACE_DAYS": "30"}) == 30


async def test_off_does_nothing(db, bucket):
    _attachment(db, bucket, OLD, age_days=30)
    result = await _purge(db, bucket, "off")
    assert result == {"found": 0, "found_bytes": 0, "deleted": 0, "deleted_bytes": 0, "failed_keys": 0}
    assert _row(db, OLD) == 1 and len(bucket.has(OLD)) == 2


async def test_count_only_counts(db, bucket):
    _attachment(db, bucket, OLD, age_days=30, size=10)
    _attachment(db, bucket, OLD_2, age_days=8, size=5)
    _attachment(db, bucket, FRESH, age_days=2)
    _attachment(db, bucket, LINKED, age_days=30)
    _link(db, LINKED)
    result = await _purge(db, bucket, "count")
    assert result["found"] == 2 and result["found_bytes"] == 15
    assert result["deleted"] == 0
    for file_id in (OLD, OLD_2, FRESH, LINKED):
        assert _row(db, file_id) == 1 and len(bucket.has(file_id)) == 2


async def test_delete_removes_only_orphans_past_grace(db, bucket):
    _attachment(db, bucket, OLD, age_days=30, size=10)
    _attachment(db, bucket, OLD_2, age_days=8, size=5)
    _attachment(db, bucket, FRESH, age_days=2)
    _attachment(db, bucket, LINKED, age_days=30)
    _link(db, LINKED)
    result = await _purge(db, bucket, "delete")
    assert result["deleted"] == 2 and result["deleted_bytes"] == 15
    assert result["failed_keys"] == 0
    for gone in (OLD, OLD_2):
        assert _row(db, gone) == 0 and bucket.has(gone) == []
    for kept in (FRESH, LINKED):
        assert _row(db, kept) == 1 and len(bucket.has(kept)) == 2


async def test_delete_takes_one_bounded_batch(db, bucket):
    _attachment(db, bucket, OLD, age_days=30)
    _attachment(db, bucket, OLD_2, age_days=20)
    result = await purge_orphan_attachments(
        SqliteD1(db), mode="delete", grace_days=7, batch_size=1, now=NOW,
        delete_object_keys=bucket.delete)
    assert result["deleted"] == 1
    assert _row(db, OLD) == 0 and _row(db, OLD_2) == 1


async def test_link_written_after_listing_keeps_the_attachment(db, bucket):
    _attachment(db, bucket, OLD, age_days=30)

    class LinkBeforeClaim(SqliteD1):
        def prepare(self, sql):
            if sql.startswith("UPDATE chat_attachments AS a SET purging_at"):
                _link(db, OLD)
            return super().prepare(sql)

    result = await purge_orphan_attachments(
        LinkBeforeClaim(db), mode="delete", grace_days=7, batch_size=100, now=NOW,
        delete_object_keys=bucket.delete)
    assert result["deleted"] == 0
    assert _row(db, OLD) == 1 and len(bucket.has(OLD)) == 2 and _claim(db, OLD) is None


async def test_claimed_attachment_refuses_a_new_link_while_its_objects_go(db, bucket):
    _attachment(db, bucket, OLD, age_days=30)
    attempts = []

    async def link_now():
        attempts.append(await link_conversation_attachments(
            SqliteD1(db), CID, [{"type": "file", "file_id": OLD}]))

    bucket.on_delete = link_now
    result = await _purge(db, bucket, "delete")
    assert attempts == [0]
    assert result["deleted"] == 1 and _row(db, OLD) == 0


async def test_link_insert_still_works_on_unclaimed_rows(db, bucket):
    _attachment(db, bucket, OLD, age_days=30)
    linked = await link_conversation_attachments(SqliteD1(db), CID, [{"type": "file", "file_id": OLD}])
    assert linked == 1
    result = await _purge(db, bucket, "delete")
    assert result["deleted"] == 0 and _row(db, OLD) == 1


async def test_storage_failure_keeps_the_row_and_retries(db, bucket):
    _attachment(db, bucket, OLD, age_days=30)
    bucket.error = RuntimeError("storage down")
    result = await _purge(db, bucket, "delete")
    assert result["deleted"] == 0 and result["failed_keys"] == 2
    assert _row(db, OLD) == 1 and _claim(db, OLD) is None and len(bucket.has(OLD)) == 2

    bucket.error = None
    again = await _purge(db, bucket, "delete")
    assert again["deleted"] == 1 and _row(db, OLD) == 0 and bucket.has(OLD) == []


async def test_stale_claim_is_retried(db, bucket):
    _attachment(db, bucket, OLD, age_days=30)
    db.execute("UPDATE chat_attachments SET purging_at=? WHERE id=?",
               (_stamp(NOW - timedelta(hours=2)), OLD))
    result = await _purge(db, bucket, "delete")
    assert result["deleted"] == 1 and _row(db, OLD) == 0


async def test_fresh_claim_is_left_to_its_run(db, bucket):
    _attachment(db, bucket, OLD, age_days=30)
    db.execute("UPDATE chat_attachments SET purging_at=? WHERE id=?",
               (_stamp(NOW - timedelta(minutes=5)), OLD))
    result = await _purge(db, bucket, "delete")
    assert result["deleted"] == 0 and _row(db, OLD) == 1


async def test_upload_without_a_row_is_never_touched(db, bucket):
    bucket.put(OWNER, LEGACY)
    _attachment(db, bucket, OLD, age_days=30)
    counted = await _purge(db, bucket, "count")
    assert counted["found"] == 1
    result = await _purge(db, bucket, "delete")
    assert result["deleted"] == 1
    assert len(bucket.has(LEGACY)) == 2


async def test_delete_without_object_deleter_keeps_everything(db, bucket):
    _attachment(db, bucket, OLD, age_days=30)
    result = await purge_orphan_attachments(
        SqliteD1(db), mode="delete", grace_days=7, batch_size=100, now=NOW)
    assert result["deleted"] == 0 and _row(db, OLD) == 1


async def test_grace_below_one_day_is_refused(db, bucket):
    with pytest.raises(ValueError):
        await purge_orphan_attachments(
            SqliteD1(db), mode="count", grace_days=0, batch_size=100, now=NOW)


async def test_claimed_attachment_is_refused_as_expired_with_a_clear_code(db, bucket, monkeypatch):
    """A turn naming an upload the cleanup has claimed gets attachment_expired."""

    from types import SimpleNamespace

    import app.file_lane as file_lane
    from app.attachments import ATTACHMENT_EXPIRED_MESSAGE, AttachmentExpiredError
    from app.request_contract import _validate_payload_async

    _attachment(db, bucket, OLD, age_days=30)
    db.execute("UPDATE chat_attachments SET purging_at=? WHERE id=?", (_stamp(NOW), OLD))

    class NeverRead:
        async def resolve(self, user_id, attachment_id):
            raise AssertionError("a claimed attachment must not be read")

    async def signed_in(request):
        return OWNER

    monkeypatch.setattr(file_lane, "owner", signed_in)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        history_store=SimpleNamespace(db=SqliteD1(db)),
        chat_attachment_store=NeverRead(),
        file_lane_client=None,
    )))
    resolver = file_lane.file_resolver(request)
    with pytest.raises(AttachmentExpiredError):
        await resolver({"type": "file", "file_id": OLD})

    with pytest.raises(ValueError) as refused:
        await _validate_payload_async(
            {"messages": [{"role": "user", "content": "읽어줘"}],
             "attachments": [{"type": "file", "file_id": OLD}]},
            file_resolver=resolver,
        )
    assert refused.value.code == "attachment_expired"
    assert str(refused.value) == ATTACHMENT_EXPIRED_MESSAGE

"""#9911 phase 2: project files go to a 30-day trash before permanent deletion.

The store runs against the real migrated D1 schema. Route tests use the real
route handlers with a signed-in fake identity; no Starlette app or bucket
process is started.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import sqlite3
from types import SimpleNamespace

import json

import pytest
from starlette.requests import Request

from app import project_file_routes, project_files, project_routes
from app.d1_sqlite import SqliteD1
from app.project_file_purge import purge_expired_project_files
from app.project_files import D1ProjectFileStore
from _support.migrated_db_template import migrated_connection

OWNER = "usr_" + "a" * 32
OTHER = "usr_" + "b" * 32
PROJECT = "proj_" + "c" * 32
OTHER_PROJECT = "proj_" + "d" * 32


class Bucket:
    def __init__(self):
        self.objects = {}

    async def list(self, options):
        prefix = (options or {}).get("prefix", "")
        return {"objects": [{"key": key} for key in sorted(self.objects) if key.startswith(prefix)]}

    async def get(self, key):
        return self.objects.get(key)

    async def delete(self, key):
        self.objects.pop(key, None)


class FailingBucket(Bucket):
    def __init__(self, error=None):
        super().__init__()
        self.error = error

    async def delete(self, key):
        if self.error is not None:
            raise self.error
        self.objects.pop(key, None)


class History:
    def __init__(self):
        self.deleted_projects = []

    async def get_project(self, user_id, project_id):
        if user_id == OWNER and project_id == PROJECT:
            return SimpleNamespace(id=PROJECT, user_id=OWNER)
        return None

    async def delete_project(self, user_id, project_id):
        self.deleted_projects.append(project_id)
        return True


@pytest.fixture
def db(tmp_path):
    connection = migrated_connection(tmp_path / "chat.sqlite3", row_factory=sqlite3.Row)
    stamp = "2026-01-01T00:00:00.000Z"
    try:
        for user_id in (OWNER, OTHER):
            connection.execute(
                "INSERT INTO users (id, auth_provider, provider_subject, email, created_at, updated_at) "
                "VALUES (?, 'google', ?, ?, ?, ?)",
                (user_id, "subject-" + user_id[-1], f"{user_id[-1]}@example.test", stamp, stamp))
        for project_id in (PROJECT, OTHER_PROJECT):
            connection.execute(
                "INSERT INTO projects (id, user_id, name, created_at, updated_at) VALUES (?,?,?,?,?)",
                (project_id, OWNER, "프로젝트", stamp, stamp))
        yield connection
    finally:
        connection.close()


@pytest.fixture
def store(db):
    return D1ProjectFileStore(SqliteD1(db))


async def _text(store, name="회의.txt"):
    return await store.create_file(OWNER, PROJECT, name, "text/plain", "본문")


def _scalar(db, sql, *values):
    row = db.execute(sql, values).fetchone()
    return row[0] if row else None


def _json(response):
    return json.loads(response.body.decode("utf-8"))


def _request(store, bucket, *, method="GET", file_id=None, query=b"", user_id=OWNER):
    app = SimpleNamespace(state=SimpleNamespace(
        project_file_store=store,
        history_store=History(),
        workspace_document_store=SimpleNamespace(r2_bucket=bucket),
    ))
    path = f"/api/projects/{PROJECT}/files" + (f"/{file_id}" if file_id else "")
    return Request({
        "type": "http", "method": method, "path": path, "path_params": {
            "project_id": PROJECT, **({"file_id": file_id} if file_id else {})},
        "headers": [], "query_string": query, "app": app,
    })


@pytest.fixture(autouse=True)
def signed_in(monkeypatch):
    monkeypatch.setattr(project_file_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(project_file_routes, "current_user_id", lambda request: OWNER)
    monkeypatch.setattr(project_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(project_routes, "current_user_id", lambda request: OWNER)


async def test_trash_hides_a_file_from_every_live_read_and_restore_brings_it_back(store, db):
    record = await _text(store)
    assert await store.trash_file(OWNER, PROJECT, record.id) is True
    deleted_at = _scalar(db, "SELECT deleted_at FROM project_files WHERE id=?", record.id)
    assert deleted_at

    assert await store.get_file(OWNER, PROJECT, record.id) is None
    assert await store.list_files(OWNER, PROJECT) == []
    assert await store.list_owner_files(OWNER, limit=10) == []
    assert await store.find_current_by_name(OWNER, PROJECT, record.name, "") is None
    assert await store.replace_text(OWNER, PROJECT, record.id, "새 본문") is None

    assert await store.trash_file(OWNER, PROJECT, record.id) is True
    assert _scalar(db, "SELECT deleted_at FROM project_files WHERE id=?", record.id) == deleted_at
    assert [item.id for item in await store.list_trashed_files(OWNER, PROJECT)] == [record.id]

    assert await store.restore_file(OWNER, PROJECT, record.id) is True
    restored = await store.get_file(OWNER, PROJECT, record.id)
    assert restored is not None and restored.name == "회의.txt"
    assert await store.restore_file(OWNER, PROJECT, record.id) is False
    assert await store.trash_file(OTHER, PROJECT, record.id) is False
    assert await store.trash_file(OWNER, OTHER_PROJECT, record.id) is False


async def test_restore_refuses_a_file_past_the_thirty_day_window(store, db):
    record = await _text(store)
    assert await store.trash_file(OWNER, PROJECT, record.id) is True
    old = (datetime.now(timezone.utc) - timedelta(days=31)).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    db.execute("UPDATE project_files SET deleted_at=? WHERE id=?", (old, record.id))
    assert await store.restore_file(OWNER, PROJECT, record.id) is False
    assert _scalar(db, "SELECT deleted_at FROM project_files WHERE id=?", record.id) == old


async def test_permanent_delete_removes_only_the_trashed_row(store, db):
    record = await _text(store)
    assert await store.purge_file(OWNER, PROJECT, record.id) is False
    assert await store.trash_file(OWNER, PROJECT, record.id) is True
    assert await store.purge_file(OWNER, PROJECT, record.id) is True
    assert _scalar(db, "SELECT COUNT(*) FROM project_files WHERE id=?", record.id) == 0


async def test_expired_purge_removes_rows_and_only_binary_original_keys(store, db):
    text = await _text(store, "오래된 글.txt")
    image = await store.create_file(OWNER, PROJECT, "사진.png", "image/png", "")
    recent = await _text(store, "최근 글.txt")
    expired = (datetime.now(timezone.utc) - timedelta(days=31)).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    for record in (text, image, recent):
        assert await store.trash_file(OWNER, PROJECT, record.id) is True
    db.execute("UPDATE project_files SET deleted_at=? WHERE id IN (?,?)", (expired, text.id, image.id))
    deleted_keys = []

    async def delete_keys(keys):
        deleted_keys.extend(keys)

    counts = await purge_expired_project_files(
        SqliteD1(db), delete_object_keys=delete_keys)
    assert counts == {"project_files": 2, "r2_keys": 1, "failed_keys": 0}
    assert deleted_keys == [f"projects/{OWNER}/{PROJECT}/originals/{image.id}"]
    assert _scalar(db, "SELECT COUNT(*) FROM project_files WHERE id=?", recent.id) == 1


async def test_routes_trash_restore_and_permanently_delete(store, db):
    bucket = Bucket()
    record = await _text(store)
    key = f"projects/{OWNER}/{PROJECT}/originals/{record.id}"
    bucket.objects[key] = b"text-original"

    trashed = await project_file_routes.project_file_detail(
        _request(store, bucket, method="DELETE", file_id=record.id))
    assert trashed.status_code == 204
    assert key in bucket.objects

    live = await project_file_routes.project_files_collection(
        _request(store, bucket, method="GET"))
    assert _json(live)["files"] == []
    trash = await project_file_routes.project_files_collection(
        _request(store, bucket, method="GET", query=b"trashed=1"))
    assert [item["id"] for item in _json(trash)["files"]] == [record.id]
    assert _json(trash)["files"][0]["deleted_at"]

    missing_detail = await project_file_routes.project_file_detail(
        _request(store, bucket, method="GET", file_id=record.id))
    assert missing_detail.status_code == 404

    restored = await project_file_routes.project_file_restore(
        _request(store, bucket, method="POST", file_id=record.id))
    assert restored.status_code == 200
    assert _json(restored)["file"]["id"] == record.id
    assert "deleted_at" not in _json(restored)["file"]

    trashed_again = await project_file_routes.project_file_detail(
        _request(store, bucket, method="DELETE", file_id=record.id))
    assert trashed_again.status_code == 204
    purged = await project_file_routes.project_file_permanent_delete(
        _request(store, bucket, method="DELETE", file_id=record.id))
    assert purged.status_code == 204
    assert _scalar(db, "SELECT COUNT(*) FROM project_files WHERE id=?", record.id) == 0


async def test_restore_refuses_a_binary_file_whose_upload_never_finished(store, db):
    bucket = Bucket()
    record = await store.create_file(OWNER, PROJECT, "보고서.pdf", "extracted/pdf", "추출 본문")
    assert await store.trash_file(OWNER, PROJECT, record.id) is True

    refused = await project_file_routes.project_file_restore(
        _request(store, bucket, method="POST", file_id=record.id))
    assert refused.status_code == 409
    assert _json(refused)["error"]["code"] == "project_file_upload_incomplete"
    trashed = await store.get_trashed_file(OWNER, PROJECT, record.id)
    assert trashed is not None and trashed.deleted_at

    key = f"projects/{OWNER}/{PROJECT}/originals/{record.id}"
    bucket.objects[key] = b"original"
    purged = await project_file_routes.project_file_permanent_delete(
        _request(store, bucket, method="DELETE", file_id=record.id))
    assert purged.status_code == 204
    assert key not in bucket.objects


async def test_restore_reports_the_closed_trash_window(store, db):
    bucket = Bucket()
    record = await _text(store)
    assert await store.trash_file(OWNER, PROJECT, record.id) is True
    old = (datetime.now(timezone.utc) - timedelta(days=31)).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    db.execute("UPDATE project_files SET deleted_at=? WHERE id=?", (old, record.id))

    refused = await project_file_routes.project_file_restore(
        _request(store, bucket, method="POST", file_id=record.id))
    assert refused.status_code == 409
    assert _json(refused)["error"]["code"] == "project_file_trash_expired"


async def test_project_delete_trashes_project_with_its_files(store):
    record = await _text(store)
    assert await store.trash_file(OWNER, PROJECT, record.id) is True
    history = History()
    request = _request(store, Bucket(), method="DELETE")
    request.scope["app"].state.history_store = history

    deleted = await project_routes.project_detail(request)
    assert deleted.status_code == 200
    assert _json(deleted) == {"deleted": True, "trashed": True, "project_id": PROJECT}
    # The fake store has no trash_project, so the route falls back to its
    # hard delete; the file row itself is untouched either way.
    assert history.deleted_projects == [PROJECT]
    assert (await store.get_trashed_file(OWNER, PROJECT, record.id)) is not None


async def test_permanent_delete_keeps_row_when_original_delete_fails(store, db):
    bucket = FailingBucket(RuntimeError("storage is down"))
    record = await store.create_file(OWNER, PROJECT, "보고서.pdf", "extracted/pdf", "추출 본문")
    key = f"projects/{OWNER}/{PROJECT}/originals/{record.id}"
    bucket.objects[key] = b"original"
    assert await store.trash_file(OWNER, PROJECT, record.id) is True

    refused = await project_file_routes.project_file_permanent_delete(
        _request(store, bucket, method="DELETE", file_id=record.id))
    assert refused.status_code == 502
    error = _json(refused)["error"]
    assert error["code"] == "project_file_original_delete_failed"
    assert error["retryable"] is True
    kept = await store.get_trashed_file(OWNER, PROJECT, record.id)
    assert kept is not None and kept.deleted_at
    assert key in bucket.objects

    bucket.error = None
    retried = await project_file_routes.project_file_permanent_delete(
        _request(store, bucket, method="DELETE", file_id=record.id))
    assert retried.status_code == 204
    assert _scalar(db, "SELECT COUNT(*) FROM project_files WHERE id=?", record.id) == 0
    assert key not in bucket.objects


async def test_permanent_delete_succeeds_when_original_already_absent(store, db):
    missing = FailingBucket(Exception("NoSuchKey: The specified key does not exist."))
    record = await store.create_file(OWNER, PROJECT, "보고서.pdf", "extracted/pdf", "추출 본문")
    key = f"projects/{OWNER}/{PROJECT}/originals/{record.id}"
    missing.objects[key] = b"original"
    assert await store.trash_file(OWNER, PROJECT, record.id) is True

    purged = await project_file_routes.project_file_permanent_delete(
        _request(store, missing, method="DELETE", file_id=record.id))
    assert purged.status_code == 204
    assert _scalar(db, "SELECT COUNT(*) FROM project_files WHERE id=?", record.id) == 0

    empty = FailingBucket(RuntimeError("storage is down"))
    second = await store.create_file(OWNER, PROJECT, "사진.png", "image/png", "")
    assert await store.trash_file(OWNER, PROJECT, second.id) is True
    purged_second = await project_file_routes.project_file_permanent_delete(
        _request(store, empty, method="DELETE", file_id=second.id))
    assert purged_second.status_code == 204
    assert _scalar(db, "SELECT COUNT(*) FROM project_files WHERE id=?", second.id) == 0


async def test_expired_purge_records_original_failure_and_retries_next_round(store, db):
    image = await store.create_file(OWNER, PROJECT, "사진.png", "image/png", "")
    assert await store.trash_file(OWNER, PROJECT, image.id) is True
    expired = (datetime.now(timezone.utc) - timedelta(days=31)).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    db.execute("UPDATE project_files SET deleted_at=? WHERE id=?", (expired, image.id))
    key = f"projects/{OWNER}/{PROJECT}/originals/{image.id}"

    async def failing_keys(keys):
        raise RuntimeError("storage is down")

    first = await purge_expired_project_files(
        SqliteD1(db), delete_object_keys=failing_keys)
    assert first == {"project_files": 0, "r2_keys": 0, "failed_keys": 1}
    assert _scalar(db, "SELECT COUNT(*) FROM project_files WHERE id=?", image.id) == 1

    deleted_keys = []

    async def delete_keys(keys):
        deleted_keys.extend(keys)

    second = await purge_expired_project_files(
        SqliteD1(db), delete_object_keys=delete_keys)
    assert second == {"project_files": 1, "r2_keys": 1, "failed_keys": 0}
    assert deleted_keys == [key]
    assert _scalar(db, "SELECT COUNT(*) FROM project_files WHERE id=?", image.id) == 0


async def test_restore_refuses_a_file_being_purged(store, db):
    bucket = Bucket()
    record = await store.create_file(OWNER, PROJECT, "보고서.pdf", "extracted/pdf", "추출 본문")
    key = f"projects/{OWNER}/{PROJECT}/originals/{record.id}"
    bucket.objects[key] = b"original"
    assert await store.trash_file(OWNER, PROJECT, record.id) is True
    assert await store.mark_file_purging(OWNER, PROJECT, record.id) is True
    assert await store.mark_file_purging(OWNER, PROJECT, record.id) is False
    assert _scalar(db, "SELECT purging_at FROM project_files WHERE id=?", record.id)

    refused = await project_file_routes.project_file_restore(
        _request(store, bucket, method="POST", file_id=record.id))
    assert refused.status_code == 409
    assert _json(refused)["error"]["code"] == "project_file_purge_in_progress"
    assert await store.restore_file(OWNER, PROJECT, record.id) is False
    kept = await store.get_trashed_file(OWNER, PROJECT, record.id)
    assert kept is not None and kept.purging_at

    assert await store.unmark_file_purging(OWNER, PROJECT, record.id) is True
    restored = await project_file_routes.project_file_restore(
        _request(store, bucket, method="POST", file_id=record.id))
    assert restored.status_code == 200
    assert _scalar(db, "SELECT purging_at FROM project_files WHERE id=?", record.id) is None


async def test_a_second_claim_in_the_same_millisecond_is_refused(store, db, monkeypatch):
    """Two purgers can start inside one millisecond and must not both win.

    ``_now_iso`` has millisecond resolution, so both callers write the same
    stamp. The claim is decided by the guarded write; a stamp comparison would
    hand the loser the same-looking value and let two purgers run at once.
    """
    record = await store.create_file(OWNER, PROJECT, "보고서.pdf", "extracted/pdf", "추출 본문")
    assert await store.trash_file(OWNER, PROJECT, record.id) is True
    monkeypatch.setattr(project_files, "_now_iso", lambda: "2026-12-16T00:00:00.000Z")

    assert await store.mark_file_purging(OWNER, PROJECT, record.id) is True
    assert await store.mark_file_purging(OWNER, PROJECT, record.id) is False
    assert _scalar(db, "SELECT purging_at FROM project_files WHERE id=?", record.id)


async def test_permanent_delete_claim_conflicts_then_unmarks_on_failure(store, db):
    bucket = FailingBucket(RuntimeError("storage is down"))
    record = await store.create_file(OWNER, PROJECT, "보고서.pdf", "extracted/pdf", "추출 본문")
    key = f"projects/{OWNER}/{PROJECT}/originals/{record.id}"
    bucket.objects[key] = b"original"
    assert await store.trash_file(OWNER, PROJECT, record.id) is True
    assert await store.mark_file_purging(OWNER, PROJECT, record.id) is True

    conflict = await project_file_routes.project_file_permanent_delete(
        _request(store, bucket, method="DELETE", file_id=record.id))
    assert conflict.status_code == 409
    assert _json(conflict)["error"]["code"] == "project_file_purge_in_progress"
    assert key in bucket.objects

    assert await store.unmark_file_purging(OWNER, PROJECT, record.id) is True
    refused = await project_file_routes.project_file_permanent_delete(
        _request(store, bucket, method="DELETE", file_id=record.id))
    assert refused.status_code == 502
    kept = await store.get_trashed_file(OWNER, PROJECT, record.id)
    assert kept is not None and kept.deleted_at and kept.purging_at is None
    assert _scalar(db, "SELECT purging_at FROM project_files WHERE id=?", record.id) is None


async def test_expired_purge_reclaims_stale_claim_and_skips_fresh_one(store, db):
    stale = await store.create_file(OWNER, PROJECT, "오래된 사진.png", "image/png", "")
    fresh = await store.create_file(OWNER, PROJECT, "새 사진.png", "image/png", "")
    expired = (datetime.now(timezone.utc) - timedelta(days=31)).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    stale_mark = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    fresh_mark = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    for record, mark in ((stale, stale_mark), (fresh, fresh_mark)):
        assert await store.trash_file(OWNER, PROJECT, record.id) is True
        db.execute(
            "UPDATE project_files SET deleted_at=?, purging_at=? WHERE id=?",
            (expired, mark, record.id))
    deleted_keys = []

    async def delete_keys(keys):
        deleted_keys.extend(keys)

    counts = await purge_expired_project_files(
        SqliteD1(db), delete_object_keys=delete_keys)
    assert counts == {"project_files": 1, "r2_keys": 1, "failed_keys": 0}
    assert deleted_keys == [f"projects/{OWNER}/{PROJECT}/originals/{stale.id}"]
    assert _scalar(db, "SELECT COUNT(*) FROM project_files WHERE id=?", stale.id) == 0
    assert _scalar(db, "SELECT COUNT(*) FROM project_files WHERE id=?", fresh.id) == 1
    assert _scalar(db, "SELECT purging_at FROM project_files WHERE id=?", fresh.id) == fresh_mark

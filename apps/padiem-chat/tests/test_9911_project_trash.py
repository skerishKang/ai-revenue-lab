"""#9911: deleting a project moves it (files and conversations) to trash.

Real migrated stores (history + project files share one SQLite database).
Route tests call the real handlers with a signed-in fake identity.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from starlette.requests import Request

from app import project_routes
from app import history_store_conversations
from app.d1_sqlite import SqliteD1
from app.history import D1HistoryStore, PRODUCT_SCOPE_CHAT
from app.project_file_purge import purge_expired_trashed_projects
from app.project_files import D1ProjectFileStore
from _support.migrated_db_template import migrated_connection


OWNER = "usr_" + "a" * 32
OTHER = "usr_" + "b" * 32
PROJECT = "proj_" + "c" * 32


class Bucket:
    def __init__(self, error=None):
        self.objects = {}
        self.error = error

    async def list(self, options):
        prefix = (options or {}).get("prefix", "")
        return {"objects": [{"key": key} for key in sorted(self.objects) if key.startswith(prefix)]}

    async def get(self, key):
        return self.objects.get(key)

    async def delete(self, key):
        if self.error is not None:
            raise self.error
        self.objects.pop(key, None)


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
        connection.execute(
            "INSERT INTO projects (id, user_id, name, created_at, updated_at) VALUES (?,?,?,?,?)",
            (PROJECT, OWNER, "논문 프로젝트", stamp, stamp))
        yield connection
    finally:
        connection.close()


@pytest.fixture
def history(db):
    return D1HistoryStore(SqliteD1(db))


@pytest.fixture
def files(db):
    return D1ProjectFileStore(SqliteD1(db))


@pytest.fixture
def current_user():
    return {"id": OWNER}


@pytest.fixture(autouse=True)
def signed_in(monkeypatch, current_user):
    monkeypatch.setattr(project_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(project_routes, "current_user_id", lambda request: current_user["id"])


def _request(history, files, bucket, *, method="GET", project_id=PROJECT, body=None):
    app = SimpleNamespace(state=SimpleNamespace(
        history_store=history,
        project_file_store=files,
        workspace_document_store=SimpleNamespace(r2_bucket=bucket),
    ))
    scope = {
        "type": "http", "method": method,
        "path": f"/api/projects/{project_id}",
        "path_params": {"project_id": project_id},
        "headers": [], "query_string": b"", "app": app,
    }
    if body is None:
        return Request(scope)
    payload = json.dumps(body).encode("utf-8")

    async def receive():
        return {"type": "http.request", "body": payload, "more_body": False}

    return Request(scope, receive)


def _json(response):
    return json.loads(response.body.decode("utf-8"))


def _scalar(db, sql, *values):
    row = db.execute(sql, values).fetchone()
    return row[0] if row else None


async def _seed(history, files):
    text = await files.create_file(OWNER, PROJECT, "회의.txt", "text/plain", "본문")
    pdf = await files.create_file(OWNER, PROJECT, "보고서.pdf", "extracted/pdf", "추출 본문")
    cid = await history.append_exchange(
        OWNER, None, "질문", "답", project_id=PROJECT, product_scope=PRODUCT_SCOPE_CHAT)
    return text, pdf, cid


async def test_trash_hides_project_files_and_conversations_then_restore_brings_them_back(
        history, files, db):
    _text, _pdf, cid = await _seed(history, files)
    bucket = Bucket()

    deleted = await project_routes.project_detail(
        _request(history, files, bucket, method="DELETE"))
    assert deleted.status_code == 200
    assert _json(deleted)["trashed"] is True

    assert await history.get_project(OWNER, PROJECT) is None
    assert all(item.id != PROJECT for item in await history.list_projects(OWNER))
    assert all(row["id"] != cid for row in await history.list_conversations(
        OWNER, product_scope=PRODUCT_SCOPE_CHAT))
    assert await history.get_conversation(OWNER, cid, product_scope=PRODUCT_SCOPE_CHAT) is None
    owner_files = await files.list_owner_files(OWNER, limit=50)
    assert all(item.id != _text.id for item in owner_files)
    trashed = await history.list_trashed_projects(OWNER)
    assert [item.id for item in trashed] == [PROJECT]
    assert trashed[0].deleted_at

    restored = await project_routes.project_restore(_request(history, files, bucket, method="POST"))
    assert restored.status_code == 200
    assert _json(restored)["restored"] is True
    assert await history.get_project(OWNER, PROJECT) is not None
    assert _text.id in [item.id for item in await files.list_files(OWNER, PROJECT)]
    assert cid in [row["id"] for row in await history.list_conversations(
        OWNER, product_scope=PRODUCT_SCOPE_CHAT)]
    assert cid in [row["id"] for row in await history.list_project_conversations(
        OWNER, PROJECT, product_scope=PRODUCT_SCOPE_CHAT)]


async def test_permanent_delete_requires_name_and_erases_everything(history, files, db):
    _text, pdf, cid = await _seed(history, files)
    bucket = Bucket()
    key = f"projects/{OWNER}/{PROJECT}/originals/{pdf.id}"
    bucket.objects[key] = b"original"
    assert await history.trash_project(OWNER, PROJECT) is True

    refused = await project_routes.project_permanent_delete(
        _request(history, files, bucket, method="DELETE", body={"name": "다른 이름"}))
    assert refused.status_code == 400
    assert _json(refused)["error"]["code"] == "project_name_confirmation_failed"
    assert await history.get_trashed_project(OWNER, PROJECT) is not None

    purged = await project_routes.project_permanent_delete(
        _request(history, files, bucket, method="DELETE", body={"name": "논문 프로젝트"}))
    assert purged.status_code == 200
    assert _json(purged) == {"purged": True, "project_id": PROJECT}
    assert _scalar(db, "SELECT COUNT(*) FROM projects WHERE id=?", PROJECT) == 0
    assert _scalar(db, "SELECT COUNT(*) FROM project_files WHERE project_id=?", PROJECT) == 0
    assert _scalar(db, "SELECT COUNT(*) FROM conversations WHERE project_id=?", PROJECT) == 0
    assert _scalar(db, "SELECT COUNT(*) FROM messages WHERE conversation_id=?", cid) == 0
    assert key not in bucket.objects


async def test_permanent_delete_original_failure_unmarks_and_keeps_row(history, files, db):
    _text, pdf, _cid = await _seed(history, files)
    bucket = Bucket(error=RuntimeError("storage is down"))
    key = f"projects/{OWNER}/{PROJECT}/originals/{pdf.id}"
    bucket.objects[key] = b"original"
    assert await history.trash_project(OWNER, PROJECT) is True

    refused = await project_routes.project_permanent_delete(
        _request(history, files, bucket, method="DELETE", body={"name": "논문 프로젝트"}))
    assert refused.status_code == 502
    assert _json(refused)["error"]["retryable"] is True
    kept = await history.get_trashed_project(OWNER, PROJECT)
    assert kept is not None and kept.deleted_at and kept.purging_at is None
    assert _scalar(db, "SELECT purging_at FROM projects WHERE id=?", PROJECT) is None
    assert key in bucket.objects


async def test_restore_refused_while_purging_and_foreign_owner_gets_404(
        history, files, db, current_user):
    await _seed(history, files)
    bucket = Bucket()
    assert await history.trash_project(OWNER, PROJECT) is True
    assert await history.mark_project_purging(OWNER, PROJECT) is True

    refused = await project_routes.project_restore(_request(history, files, bucket, method="POST"))
    assert refused.status_code == 409
    assert _json(refused)["error"]["code"] == "project_purge_in_progress"
    conflict = await project_routes.project_permanent_delete(
        _request(history, files, bucket, method="DELETE", body={"name": "논문 프로젝트"}))
    assert conflict.status_code == 409
    assert await history.unmark_project_purging(OWNER, PROJECT) is True

    current_user["id"] = OTHER
    assert (await project_routes.project_restore(
        _request(history, files, bucket, method="POST"))).status_code == 404
    assert (await project_routes.project_permanent_delete(
        _request(history, files, bucket, method="DELETE", body={"name": "논문 프로젝트"}))).status_code == 404
    assert (await project_routes.project_detail(
        _request(history, files, bucket, method="DELETE"))).status_code == 404
    assert await history.get_trashed_project(OWNER, PROJECT) is not None


async def test_a_second_purge_claim_in_the_same_millisecond_is_refused(
    history, files, db, monkeypatch
):
    """The project purge claim is decided by the write, not by the stamp.

    Both callers can land in the same millisecond, so the second claim must be
    refused by the guarded UPDATE even though the stored value looks identical.
    """
    await _seed(history, files)
    assert await history.trash_project(OWNER, PROJECT) is True
    monkeypatch.setattr(
        history_store_conversations, "_now_iso", lambda: "2026-12-16T00:00:00.000Z"
    )

    assert await history.mark_project_purging(OWNER, PROJECT) is True
    assert await history.mark_project_purging(OWNER, PROJECT) is False
    assert _scalar(db, "SELECT purging_at FROM projects WHERE id=?", PROJECT)


async def test_expired_trash_purge_erases_contents_and_retries_after_failure(history, files, db):
    _text, pdf, cid = await _seed(history, files)
    assert await history.trash_project(OWNER, PROJECT) is True
    expired = (datetime.now(timezone.utc) - timedelta(days=31)).isoformat(
        timespec="milliseconds").replace("+00:00", "Z")
    db.execute("UPDATE projects SET deleted_at=? WHERE id=?", (expired, PROJECT))
    key = f"projects/{OWNER}/{PROJECT}/originals/{pdf.id}"

    async def failing_keys(keys):
        raise RuntimeError("storage is down")

    first = await purge_expired_trashed_projects(SqliteD1(db), delete_object_keys=failing_keys)
    # The text file (no original) already went in the failed round; the pdf
    # original failure stops the rest and releases the claim.
    assert first["projects"] == 0 and first["failed_keys"] == 1 and first["project_files"] == 1
    assert _scalar(db, "SELECT COUNT(*) FROM projects WHERE id=?", PROJECT) == 1
    assert _scalar(db, "SELECT purging_at FROM projects WHERE id=?", PROJECT) is None

    deleted_keys = []

    async def delete_keys(keys):
        deleted_keys.extend(keys)

    second = await purge_expired_trashed_projects(SqliteD1(db), delete_object_keys=delete_keys)
    assert second == {
        "projects": 1, "conversations": 1, "project_files": 1, "r2_keys": 1, "failed_keys": 0,
    }
    assert deleted_keys == [key]
    assert _scalar(db, "SELECT COUNT(*) FROM projects WHERE id=?", PROJECT) == 0
    assert _scalar(db, "SELECT COUNT(*) FROM project_files WHERE project_id=?", PROJECT) == 0
    assert _scalar(db, "SELECT COUNT(*) FROM conversations WHERE id=?", cid) == 0
    assert _scalar(db, "SELECT COUNT(*) FROM messages WHERE conversation_id=?", cid) == 0

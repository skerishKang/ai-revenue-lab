"""#9911: conversation trash — list, restore, permanent delete and R2 cleanup.

Real migrated SQLite D1 schema (migration 183), real D1HistoryStore and real
route handlers. Routes receive a signed-in fake identity, matching the project
and saved-output trash tests.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import sqlite3
from types import SimpleNamespace

import pytest
from starlette.requests import Request

from app import conversation_routes, project_routes
from app.conversation_purge import MAX_HISTORY_MESSAGE_CHARS, HISTORY_PREVIEW_SUFFIX, purge_deleted_conversations
from app.d1_sqlite import SqliteD1
from app.history import D1HistoryStore, PRODUCT_SCOPE_CHAT
from app.project_file_purge import purge_expired_trashed_projects
from _support.migrated_db_template import migrated_connection

OWNER = "usr_" + "a" * 32
OTHER = "usr_" + "b" * 32
NOW = datetime(2026, 12, 17, 12, 0, 0, tzinfo=timezone.utc)


class Bucket:
    def __init__(self):
        self.objects = {}
        self.deleted = []
        self.error = None

    def put(self, key, body, httpMetadata=None):
        self.objects[key] = bytes(body)

    def get(self, key):
        return self.objects.get(key)

    def delete(self, key):
        if self.error is not None:
            raise self.error
        self.deleted.append(key)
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
        yield connection
    finally:
        connection.close()


@pytest.fixture
def bucket():
    return Bucket()


@pytest.fixture
def history(db, bucket):
    return D1HistoryStore(SqliteD1(db), full_context_bucket=bucket)


@pytest.fixture
def current_user():
    return {"id": OWNER}


@pytest.fixture(autouse=True)
def signed_in(monkeypatch, current_user):
    monkeypatch.setattr(conversation_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(conversation_routes, "current_user_id", lambda request: current_user["id"])
    monkeypatch.setattr(project_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(project_routes, "current_user_id", lambda request: current_user["id"])


def _json(response):
    return json.loads(response.body.decode("utf-8"))


def _scalar(db, sql, *values):
    row = db.execute(sql, values).fetchone()
    return row[0] if row else None


def _request(history, *, method="GET", cid=None, query=b"", body=None):
    path = "/api/conversations" + (f"/{cid}" if cid else "")
    app = SimpleNamespace(state=SimpleNamespace(history_store=history))
    scope = {
        "type": "http", "method": method, "path": path,
        "path_params": ({"conversation_id": cid} if cid else {}),
        "headers": [], "query_string": query, "app": app,
    }
    if body is not None:
        raw = json.dumps(body).encode("utf-8")

        async def receive():
            return {"type": "http.request", "body": raw, "more_body": False}

        scope["headers"] = [(b"content-type", b"application/json")]
        return Request(scope, receive)
    return Request(scope)


def _project_request(history, bucket, *, project_id, body=None):
    app = SimpleNamespace(state=SimpleNamespace(
        history_store=history,
        project_file_store=None,
        workspace_document_store=SimpleNamespace(r2_bucket=bucket),
    ))
    scope = {
        "type": "http", "method": "DELETE",
        "path": f"/api/projects/{project_id}/permanent",
        "path_params": {"project_id": project_id},
        "headers": [], "query_string": b"", "app": app,
    }
    raw = json.dumps(body or {}).encode("utf-8")

    async def receive():
        return {"type": "http.request", "body": raw, "more_body": False}

    scope["headers"] = [(b"content-type", b"application/json")]
    return Request(scope, receive)


async def _conversation(history, *, user_id=OWNER, text="대화 제목", project_id=None):
    return await history.append_exchange(
        user_id, None, text, "답변", project_id, product_scope=PRODUCT_SCOPE_CHAT)


async def test_trash_list_restore_keeps_owner_scope(history, current_user):
    cid = await _conversation(history, text="분기 예산 정리")
    other_cid = await _conversation(history, user_id=OTHER, text="남의 대화")

    deleted = await conversation_routes.api_conversation_detail(
        _request(history, method="DELETE", cid=cid))
    assert deleted.status_code == 200
    assert _json(deleted) == {"deleted": True, "conversation_id": cid, "trashed": True}

    assert await history.list_conversations(OWNER, product_scope=PRODUCT_SCOPE_CHAT) == []
    assert await history.get_conversation(OWNER, cid, product_scope=PRODUCT_SCOPE_CHAT) is None

    listed = await conversation_routes.api_conversations(
        _request(history, query=b"trashed=1"))
    assert listed.status_code == 200
    trashed = _json(listed)["conversations"]
    assert [row["id"] for row in trashed] == [cid]
    assert trashed[0]["title"] == "분기 예산 정리"
    assert trashed[0]["deleted_at"]
    assert other_cid not in [row["id"] for row in trashed]

    current_user["id"] = OTHER
    foreign = await conversation_routes.api_conversation_restore(
        _request(history, method="POST", cid=cid))
    assert foreign.status_code == 404
    foreign_permanent = await conversation_routes.api_conversation_permanent_delete(
        _request(history, method="DELETE", cid=cid, body={"title": "분기 예산 정리"}))
    assert foreign_permanent.status_code == 404
    assert await history.get_trashed_conversation(
        OWNER, cid, product_scope=PRODUCT_SCOPE_CHAT) is not None

    current_user["id"] = OWNER
    restored = await conversation_routes.api_conversation_restore(
        _request(history, method="POST", cid=cid))
    assert restored.status_code == 200
    body = _json(restored)
    assert body["restored"] is True
    assert body["conversation_id"] == cid
    assert body["conversation"]["title"] == "분기 예산 정리"
    assert cid in [row["id"] for row in await history.list_conversations(
        OWNER, product_scope=PRODUCT_SCOPE_CHAT)]
    assert _json(await conversation_routes.api_conversations(
        _request(history, query=b"trashed=1")))["conversations"] == []

    second_restore = await conversation_routes.api_conversation_restore(
        _request(history, method="POST", cid=cid))
    assert second_restore.status_code == 404


async def test_permanent_delete_confirms_title_deletes_r2_keys_and_retries(
        history, db, bucket, current_user):
    cid = await _conversation(history, text="긴" * 9000 + " 제목")
    preview = _scalar(
        db, "SELECT content FROM messages WHERE conversation_id=? ORDER BY sequence_number LIMIT 1", cid)
    assert len(preview) == MAX_HISTORY_MESSAGE_CHARS
    assert preview.endswith(HISTORY_PREVIEW_SUFFIX)
    assert len(bucket.objects) == 1
    key = next(iter(bucket.objects))

    assert (await conversation_routes.api_conversation_detail(
        _request(history, method="DELETE", cid=cid))).status_code == 200

    refused = await conversation_routes.api_conversation_permanent_delete(
        _request(history, method="DELETE", cid=cid, body={"title": "다른 제목"}))
    assert refused.status_code == 400
    assert _json(refused)["error"]["code"] == "conversation_title_confirmation_failed"
    assert _scalar(db, "SELECT COUNT(*) FROM conversations WHERE id=?", cid) == 1

    bucket.error = RuntimeError("storage is down")
    stored_title = _scalar(db, "SELECT title FROM conversations WHERE id=?", cid)
    failed = await conversation_routes.api_conversation_permanent_delete(
        _request(history, method="DELETE", cid=cid, body={"title": stored_title}))
    assert failed.status_code == 503
    assert _json(failed)["error"]["code"] == "conversation_trash_unavailable"
    assert _scalar(db, "SELECT COUNT(*) FROM conversations WHERE id=?", cid) == 1
    assert _scalar(db, "SELECT COUNT(*) FROM messages WHERE conversation_id=?", cid) == 2
    assert _scalar(db, "SELECT purging_at FROM conversations WHERE id=?", cid) is None
    assert key in bucket.objects

    bucket.error = None
    retried = await conversation_routes.api_conversation_permanent_delete(
        _request(history, method="DELETE", cid=cid, body={"title": stored_title}))
    assert retried.status_code == 200
    assert _json(retried) == {"purged": True, "conversation_id": cid}
    assert _scalar(db, "SELECT COUNT(*) FROM conversations WHERE id=?", cid) == 0
    assert _scalar(db, "SELECT COUNT(*) FROM messages WHERE conversation_id=?", cid) == 0
    assert bucket.objects == {}
    assert bucket.deleted == [key]

    missing = await conversation_routes.api_conversation_permanent_delete(
        _request(history, method="DELETE", cid=cid, body={"title": stored_title}))
    assert missing.status_code == 404

    live = await _conversation(history, text="살아있는 대화")
    live_delete = await conversation_routes.api_conversation_permanent_delete(
        _request(history, method="DELETE", cid=live, body={"title": "살아있는 대화"}))
    assert live_delete.status_code == 404


async def test_routes_answer_503_when_trash_methods_are_missing():
    bare = SimpleNamespace()
    missing_list = await conversation_routes.api_conversations(
        _request(bare, query=b"trashed=1"))
    missing_delete = await conversation_routes.api_conversation_detail(
        _request(bare, method="DELETE", cid="chat_" + "a" * 32))
    missing_restore = await conversation_routes.api_conversation_restore(
        _request(bare, method="POST", cid="chat_" + "a" * 32))
    missing_permanent = await conversation_routes.api_conversation_permanent_delete(
        _request(bare, method="DELETE", cid="chat_" + "a" * 32, body={"title": "x"}))
    for response in (missing_list, missing_delete, missing_restore, missing_permanent):
        assert response.status_code == 503
        assert _json(response)["error"]["code"] == "conversation_trash_unavailable"


async def test_expired_purge_removes_conversation_full_keys_and_retries(history, db, bucket):
    cid = await _conversation(history, text="긴" * 9000)
    key = next(iter(bucket.objects))
    old = (NOW - timedelta(days=31)).strftime("%Y-%m-%dT%H:%M:%SZ")
    db.execute("UPDATE conversations SET deleted_at=? WHERE id=?", (old, cid))

    async def failing(keys):
        raise RuntimeError("storage is down")

    first = await purge_deleted_conversations(
        SqliteD1(db), now=NOW, delete_full_keys=failing)
    assert first == {"conversations": 0, "messages": 0, "r2_keys": 0, "failed_keys": 1}
    assert _scalar(db, "SELECT COUNT(*) FROM conversations WHERE id=?", cid) == 1
    assert _scalar(db, "SELECT COUNT(*) FROM messages WHERE conversation_id=?", cid) == 2
    assert _scalar(db, "SELECT purging_at FROM conversations WHERE id=?", cid) is None
    assert key in bucket.objects

    deleted = []

    async def deleting(keys):
        deleted.extend(keys)
        for item in keys:
            bucket.delete(item)

    second = await purge_deleted_conversations(
        SqliteD1(db), now=NOW, delete_full_keys=deleting)
    assert second == {"conversations": 1, "messages": 2, "r2_keys": 1, "failed_keys": 0}
    assert deleted == [key]
    assert bucket.objects == {}
    assert _scalar(db, "SELECT COUNT(*) FROM conversations WHERE id=?", cid) == 0
    assert _scalar(db, "SELECT COUNT(*) FROM messages WHERE conversation_id=?", cid) == 0


async def test_project_permanent_delete_removes_conversation_full_keys(history, db, bucket):
    project = await history.create_project(OWNER, "지울 프로젝트", "")
    cid = await _conversation(history, text="긴" * 9000, project_id=project.id)
    key = next(iter(bucket.objects))
    assert await history.trash_project(OWNER, project.id) is True

    bucket.error = RuntimeError("storage is down")
    failed = await project_routes.project_permanent_delete(
        _project_request(history, bucket, project_id=project.id, body={"name": "지울 프로젝트"}))
    assert failed.status_code == 503
    assert _scalar(db, "SELECT COUNT(*) FROM projects WHERE id=?", project.id) == 1
    assert _scalar(db, "SELECT COUNT(*) FROM conversations WHERE id=?", cid) == 1
    assert _scalar(db, "SELECT purging_at FROM projects WHERE id=?", project.id) is None
    assert key in bucket.objects

    bucket.error = None
    retry = await project_routes.project_permanent_delete(
        _project_request(history, bucket, project_id=project.id, body={"name": "지울 프로젝트"}))
    assert retry.status_code == 200
    assert _json(retry) == {"purged": True, "project_id": project.id}
    assert _scalar(db, "SELECT COUNT(*) FROM projects WHERE id=?", project.id) == 0
    assert _scalar(db, "SELECT COUNT(*) FROM conversations WHERE id=?", cid) == 0
    assert _scalar(db, "SELECT COUNT(*) FROM messages WHERE conversation_id=?", cid) == 0
    assert bucket.objects == {}
    assert bucket.deleted == [key]


async def test_expired_project_purge_removes_conversation_full_keys(history, db, bucket):
    project = await history.create_project(OWNER, "만료 프로젝트", "")
    cid = await _conversation(history, text="긴" * 9000, project_id=project.id)
    key = next(iter(bucket.objects))
    assert await history.trash_project(OWNER, project.id) is True
    old = (NOW - timedelta(days=31)).strftime("%Y-%m-%dT%H:%M:%SZ")
    db.execute("UPDATE projects SET deleted_at=? WHERE id=?", (old, project.id))

    deleted = []

    async def deleting(keys):
        deleted.extend(keys)
        for item in keys:
            bucket.delete(item)

    result = await purge_expired_trashed_projects(
        SqliteD1(db), now=NOW, delete_object_keys=deleting)
    assert result == {
        "projects": 1, "conversations": 1, "project_files": 0,
        "r2_keys": 1, "failed_keys": 0,
    }
    assert deleted == [key]
    assert bucket.objects == {}
    assert _scalar(db, "SELECT COUNT(*) FROM projects WHERE id=?", project.id) == 0
    assert _scalar(db, "SELECT COUNT(*) FROM conversations WHERE id=?", cid) == 0
    assert _scalar(db, "SELECT COUNT(*) FROM messages WHERE conversation_id=?", cid) == 0

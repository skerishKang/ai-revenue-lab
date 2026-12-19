"""#10018: a chat attachment follows the conversations it is attached to.

Trash keeps it (so restore gives it back). Permanent delete, the 30-day purge
and project purges cut the conversation's links, and only an attachment with no
link left loses its body, meta and row. Object-delete failure keeps every row
and releases the claim so the next run retries. Account deletion removes the
rows with the account (the objects go with the user prefix).

Real migrated SQLite D1 schema (migration 184), real D1HistoryStore and real
route handlers, matching tests/test_9911_conversation_trash.py.
"""
from __future__ import annotations

import json
import sqlite3
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.requests import Request

from app import conversation_routes, project_routes, tus_chat_attachment
from app.account_deletion import _delete_batch
from app.chat_attachment_links import (
    attachment_object_keys,
    link_conversation_attachments,
    link_saved_turn,
    record_attachment,
)
from app.conversation_purge import purge_deleted_conversations
from app.d1_sqlite import SqliteD1
from app.history import D1HistoryStore, PRODUCT_SCOPE_CHAT
from app.local_r2 import ThreadedLocalDiskR2
from app.project_file_purge import purge_expired_trashed_projects
from _support.migrated_db_template import migrated_connection

OWNER = "usr_" + "a" * 32
OTHER = "usr_" + "b" * 32
NOW = datetime(2026, 12, 17, 12, 0, 0, tzinfo=timezone.utc)
FILE_A = "file_" + "1" * 32
FILE_B = "file_" + "2" * 32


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


@pytest.fixture(autouse=True)
def signed_in(monkeypatch):
    monkeypatch.setattr(conversation_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(conversation_routes, "current_user_id", lambda request: OWNER)
    monkeypatch.setattr(project_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(project_routes, "current_user_id", lambda request: OWNER)


def _json(response):
    return json.loads(response.body.decode("utf-8"))


def _scalar(db, sql, *values):
    row = db.execute(sql, values).fetchone()
    return row[0] if row else None


def _body(raw):
    async def receive():
        return {"type": "http.request", "body": raw, "more_body": False}
    return receive


def _request(history, *, method, cid, body=None):
    app = SimpleNamespace(state=SimpleNamespace(history_store=history))
    scope = {
        "type": "http", "method": method, "path": f"/api/conversations/{cid}",
        "path_params": {"conversation_id": cid}, "headers": [], "query_string": b"", "app": app,
    }
    if body is None:
        return Request(scope)
    scope["headers"] = [(b"content-type", b"application/json")]
    return Request(scope, _body(json.dumps(body).encode("utf-8")))


def _project_request(history, bucket, *, project_id, name):
    app = SimpleNamespace(state=SimpleNamespace(
        history_store=history, project_file_store=None,
        workspace_document_store=SimpleNamespace(r2_bucket=bucket),
    ))
    scope = {
        "type": "http", "method": "DELETE", "path": f"/api/projects/{project_id}/permanent",
        "path_params": {"project_id": project_id},
        "headers": [(b"content-type", b"application/json")], "query_string": b"", "app": app,
    }
    return Request(scope, _body(json.dumps({"name": name}).encode("utf-8")))


async def _upload(history, bucket, file_id, *, user_id=OWNER):
    for key in attachment_object_keys(user_id, file_id):
        bucket.put(key, b"x")
    assert await record_attachment(history.db, attachment_id=file_id, user_id=user_id, size_bytes=1)


async def _conversation(history, *, title="대화", project_id=None, files=(), user_id=OWNER):
    cid = await history.append_exchange(
        user_id, None, title, "답변", project_id, product_scope=PRODUCT_SCOPE_CHAT)
    await link_saved_turn(history, cid, [SimpleNamespace(file_id=f) for f in files])
    return cid


def _objects(bucket, file_id, user_id=OWNER):
    return [key for key in attachment_object_keys(user_id, file_id) if key in bucket.objects]


def _rows(db, file_id):
    return _scalar(db, "SELECT COUNT(*) FROM chat_attachments WHERE id=?", file_id)


def _links(db, file_id):
    return _scalar(db, "SELECT COUNT(*) FROM chat_attachment_links WHERE attachment_id=?", file_id)


async def _trash(history, cid):
    response = await conversation_routes.api_conversation_detail(
        _request(history, method="DELETE", cid=cid))
    assert response.status_code == 200


async def _permanent(history, db, cid):
    title = _scalar(db, "SELECT title FROM conversations WHERE id=?", cid)
    return await conversation_routes.api_conversation_permanent_delete(
        _request(history, method="DELETE", cid=cid, body={"title": title}))


async def test_trash_keeps_attachment_restore_gives_it_back_permanent_delete_removes_it(
        history, db, bucket):
    await _upload(history, bucket, FILE_A)
    cid = await _conversation(history, title="첨부 대화", files=[FILE_A])
    assert _links(db, FILE_A) == 1

    await _trash(history, cid)
    assert len(_objects(bucket, FILE_A)) == 2
    assert _rows(db, FILE_A) == 1 and _links(db, FILE_A) == 1

    restored = await conversation_routes.api_conversation_restore(
        _request(history, method="POST", cid=cid))
    assert restored.status_code == 200
    assert len(_objects(bucket, FILE_A)) == 2
    assert _rows(db, FILE_A) == 1 and _links(db, FILE_A) == 1

    await _trash(history, cid)
    purged = await _permanent(history, db, cid)
    assert purged.status_code == 200
    assert _objects(bucket, FILE_A) == []
    assert set(attachment_object_keys(OWNER, FILE_A)) <= set(bucket.deleted)
    assert _rows(db, FILE_A) == 0 and _links(db, FILE_A) == 0
    assert _scalar(db, "SELECT COUNT(*) FROM conversations WHERE id=?", cid) == 0


async def test_shared_attachment_survives_until_its_last_conversation_goes(history, db, bucket):
    await _upload(history, bucket, FILE_A)
    first = await _conversation(history, title="첫째", files=[FILE_A])
    second = await _conversation(history, title="둘째", files=[FILE_A])
    assert _links(db, FILE_A) == 2

    await _trash(history, first)
    assert (await _permanent(history, db, first)).status_code == 200
    assert len(_objects(bucket, FILE_A)) == 2
    assert _rows(db, FILE_A) == 1 and _links(db, FILE_A) == 1

    await _trash(history, second)
    assert (await _permanent(history, db, second)).status_code == 200
    assert _objects(bucket, FILE_A) == []
    assert _rows(db, FILE_A) == 0 and _links(db, FILE_A) == 0


async def test_storage_failure_keeps_rows_releases_claim_and_retries(history, db, bucket):
    await _upload(history, bucket, FILE_A)
    cid = await _conversation(history, title="실패 대화", files=[FILE_A])
    await _trash(history, cid)

    bucket.error = RuntimeError("storage is down")
    failed = await _permanent(history, db, cid)
    assert failed.status_code == 503
    assert _scalar(db, "SELECT purging_at FROM conversations WHERE id=?", cid) is None
    assert _rows(db, FILE_A) == 1 and _links(db, FILE_A) == 1
    assert len(_objects(bucket, FILE_A)) == 2

    bucket.error = None
    retried = await _permanent(history, db, cid)
    assert retried.status_code == 200
    assert _objects(bucket, FILE_A) == []
    assert _rows(db, FILE_A) == 0 and _links(db, FILE_A) == 0


async def test_link_refuses_another_owner_and_a_trashed_conversation(history, db, bucket):
    await _upload(history, bucket, FILE_A, user_id=OTHER)
    mine = await _conversation(history, title="내 대화")
    assert await link_conversation_attachments(history.db, mine, [{"file_id": FILE_A}]) == 0
    assert _links(db, FILE_A) == 0

    await _upload(history, bucket, FILE_B)
    await _trash(history, mine)
    assert await link_conversation_attachments(history.db, mine, [{"file_id": FILE_B}]) == 0
    # Unknown ids, bad ids and no binding never raise.
    assert await link_conversation_attachments(history.db, mine, [{"file_id": "../x"}]) == 0
    assert await link_conversation_attachments(None, mine, [{"file_id": FILE_B}]) == 0


async def test_expired_purge_cuts_links_and_retries_after_failure(history, db, bucket):
    await _upload(history, bucket, FILE_A)
    await _upload(history, bucket, FILE_B)
    expired = await _conversation(history, title="만료", files=[FILE_A, FILE_B])
    kept = await _conversation(history, title="남는 대화", files=[FILE_B])
    old = (NOW - timedelta(days=31)).strftime("%Y-%m-%dT%H:%M:%SZ")
    db.execute("UPDATE conversations SET deleted_at=? WHERE id=?", (old, expired))

    async def failing(keys):
        raise RuntimeError("storage is down")

    first = await purge_deleted_conversations(SqliteD1(db), now=NOW, delete_full_keys=failing)
    assert first["conversations"] == 0 and first["failed_keys"] == 2
    assert _scalar(db, "SELECT purging_at FROM conversations WHERE id=?", expired) is None
    assert _rows(db, FILE_A) == 1 and _links(db, FILE_A) == 1
    assert len(_objects(bucket, FILE_A)) == 2

    deleted = []

    async def deleting(keys):
        deleted.extend(keys)
        for item in keys:
            bucket.delete(item)

    second = await purge_deleted_conversations(SqliteD1(db), now=NOW, delete_full_keys=deleting)
    assert second["conversations"] == 1 and second["failed_keys"] == 0
    assert sorted(deleted) == sorted(attachment_object_keys(OWNER, FILE_A))
    assert _rows(db, FILE_A) == 0 and _links(db, FILE_A) == 0
    # FILE_B is still used by a live conversation.
    assert len(_objects(bucket, FILE_B)) == 2
    assert _rows(db, FILE_B) == 1 and _links(db, FILE_B) == 1
    assert _scalar(db, "SELECT COUNT(*) FROM conversations WHERE id=?", kept) == 1


async def test_project_permanent_delete_removes_only_released_attachments(history, db, bucket):
    await _upload(history, bucket, FILE_A)
    await _upload(history, bucket, FILE_B)
    project = await history.create_project(OWNER, "지울 프로젝트", "")
    await _conversation(history, title="안쪽", project_id=project.id, files=[FILE_A, FILE_B])
    outside = await _conversation(history, title="바깥", files=[FILE_B])
    assert await history.trash_project(OWNER, project.id) is True

    bucket.error = RuntimeError("storage is down")
    failed = await project_routes.project_permanent_delete(
        _project_request(history, bucket, project_id=project.id, name="지울 프로젝트"))
    assert failed.status_code == 503
    assert _rows(db, FILE_A) == 1 and _links(db, FILE_A) == 1
    assert len(_objects(bucket, FILE_A)) == 2

    bucket.error = None
    retry = await project_routes.project_permanent_delete(
        _project_request(history, bucket, project_id=project.id, name="지울 프로젝트"))
    assert retry.status_code == 200
    assert _objects(bucket, FILE_A) == []
    assert _rows(db, FILE_A) == 0 and _links(db, FILE_A) == 0
    assert len(_objects(bucket, FILE_B)) == 2
    assert _rows(db, FILE_B) == 1 and _links(db, FILE_B) == 1
    assert _scalar(db, "SELECT COUNT(*) FROM conversations WHERE id=?", outside) == 1


async def test_expired_project_purge_removes_released_attachments(history, db, bucket):
    await _upload(history, bucket, FILE_A)
    project = await history.create_project(OWNER, "만료 프로젝트", "")
    await _conversation(history, title="안쪽", project_id=project.id, files=[FILE_A])
    assert await history.trash_project(OWNER, project.id) is True
    old = (NOW - timedelta(days=31)).strftime("%Y-%m-%dT%H:%M:%SZ")
    db.execute("UPDATE projects SET deleted_at=? WHERE id=?", (old, project.id))

    async def failing(keys):
        raise RuntimeError("storage is down")

    first = await purge_expired_trashed_projects(SqliteD1(db), now=NOW, delete_object_keys=failing)
    assert first["projects"] == 0
    assert _rows(db, FILE_A) == 1 and _links(db, FILE_A) == 1

    deleted = []

    async def deleting(keys):
        deleted.extend(keys)
        for item in keys:
            bucket.delete(item)

    second = await purge_expired_trashed_projects(SqliteD1(db), now=NOW, delete_object_keys=deleting)
    assert second["projects"] == 1 and second["conversations"] == 1
    assert set(attachment_object_keys(OWNER, FILE_A)) <= set(deleted)
    assert _objects(bucket, FILE_A) == []
    assert _rows(db, FILE_A) == 0 and _links(db, FILE_A) == 0


async def test_account_deletion_removes_attachment_rows(history, db, bucket):
    await _upload(history, bucket, FILE_A)
    await _upload(history, bucket, FILE_B, user_id=OTHER)
    await _conversation(history, title="내 대화", files=[FILE_A])
    await _conversation(history, title="남의 대화", files=[FILE_B], user_id=OTHER)

    binding = SqliteD1(db)
    await binding.batch(_delete_batch(binding, OWNER, include_pc_queue_data=False))
    assert _rows(db, FILE_A) == 0 and _links(db, FILE_A) == 0
    assert _rows(db, FILE_B) == 1 and _links(db, FILE_B) == 1


async def test_upload_finalize_records_the_row_and_cleans_up_when_it_cannot(history, db):
    disk = ThreadedLocalDiskR2(tempfile.mkdtemp(prefix="chat-attach-10018-"))

    def request(store):
        app = SimpleNamespace(state=SimpleNamespace(
            history_store=store, workspace_document_store=SimpleNamespace(r2_bucket=disk)))
        return SimpleNamespace(app=app)

    def chunk():
        path = Path(tempfile.mkdtemp(prefix="chat-attach-10018-chunk-")) / "data.bin"
        path.write_text("본문", encoding="utf-8")
        return str(path)

    meta = {"scope": {"user_id": OWNER}, "filename": "a.txt", "media_type": "text/plain"}
    done = await tus_chat_attachment._finalize(request(history), chunk(), meta)
    assert done["status"] == 201
    file_id = done["body"]["file"]["file_id"]
    assert _scalar(db, "SELECT user_id FROM chat_attachments WHERE id=?", file_id) == OWNER

    class Broken:
        async def run(self):
            raise RuntimeError("d1 is down")

    class BrokenBinding:
        def prepare(self, sql):
            return SimpleNamespace(bind=lambda *values: Broken())

    broken = await tus_chat_attachment._finalize(
        request(SimpleNamespace(db=BrokenBinding())), chunk(), meta)
    assert broken["status"] == 503
    listing = await disk.list({"prefix": f"chat-attachments/{OWNER}/"})
    assert sorted(item.key for item in listing.objects) == sorted(
        attachment_object_keys(OWNER, file_id))

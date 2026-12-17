"""#9911: deleting a saved output moves it to a 30-day trash first.

The store runs against the real migrated D1 schema (migration 180). Route
tests call the real handlers with a signed-in fake identity; no app or
server process is started. Saved output bodies live in the row itself, so
there is no external object store to clean.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import sqlite3
from types import SimpleNamespace

import pytest
from starlette.requests import Request

from app import saved_output_routes
from app.account_deletion import _USER_KEYED_TABLES, _delete_batch
from app.d1_sqlite import SqliteD1
from app.saved_output_purge import purge_expired_saved_outputs
from app.saved_outputs import D1SavedOutputStore, SavedOutputRecord
from _support.migrated_db_template import migrated_connection

OWNER = "usr_" + "a" * 32
OTHER = "usr_" + "b" * 32
PROJECT = "proj_" + "c" * 32
CONVERSATION = "chat_" + "d" * 32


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
            (PROJECT, OWNER, "프로젝트", stamp, stamp))
        connection.execute(
            "INSERT INTO conversations (id, user_id, title, created_at, updated_at) VALUES (?,?,?,?,?)",
            (CONVERSATION, OWNER, "대화", stamp, stamp))
        yield connection
    finally:
        connection.close()


@pytest.fixture
def store(db):
    return D1SavedOutputStore(SqliteD1(db))


@pytest.fixture(autouse=True)
def signed_in(monkeypatch):
    current = {"user": OWNER}
    monkeypatch.setattr(saved_output_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(saved_output_routes, "current_user_id", lambda request: current["user"])
    return current


async def _output(store, title="저장 답변", owner=OWNER):
    return await store.create_output(owner, title, "본문 내용", CONVERSATION, PROJECT)


def _scalar(db, sql, *values):
    row = db.execute(sql, values).fetchone()
    return row[0] if row else None


def _json(response):
    return json.loads(response.body.decode("utf-8"))


def _request(store, *, method="GET", output_id=None, query=b"", body=None):
    app = SimpleNamespace(state=SimpleNamespace(saved_output_store=store, history_store=SimpleNamespace()))
    path = "/api/outputs" + (f"/{output_id}" if output_id else "")
    scope = {
        "type": "http", "method": method, "path": path,
        "path_params": ({"output_id": output_id} if output_id else {}),
        "headers": [], "query_string": query, "app": app,
    }
    if body is None:
        return Request(scope)
    raw = json.dumps(body).encode("utf-8")

    async def receive():
        return {"type": "http.request", "body": raw, "more_body": False}

    scope["headers"] = [(b"content-type", b"application/json")]
    return Request(scope, receive)


def _old_stamp(days=31):
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(
        timespec="milliseconds").replace("+00:00", "Z")


async def test_delete_trashes_hides_and_restore_brings_back(store, db):
    saved = await _output(store, "지운 답변")

    deleted = await saved_output_routes.output_detail(
        _request(store, method="DELETE", output_id=saved.id))
    assert deleted.status_code == 200
    body = _json(deleted)
    assert body["deleted"] is True and body["trashed"] is True
    assert _scalar(db, "SELECT deleted_at FROM saved_outputs WHERE id=?", saved.id)

    assert await store.get_output(OWNER, saved.id) is None
    page, cursor = await store.list_outputs_page(OWNER)
    assert page == [] and cursor is None
    assert (await saved_output_routes.output_detail(
        _request(store, method="GET", output_id=saved.id))).status_code == 404
    live = await saved_output_routes.outputs_collection(_request(store))
    assert _json(live)["outputs"] == []

    trash = await saved_output_routes.outputs_collection(
        _request(store, query=b"trashed=1"))
    trashed_items = _json(trash)["outputs"]
    assert [item["id"] for item in trashed_items] == [saved.id]
    assert trashed_items[0]["deleted_at"]

    restored = await saved_output_routes.output_restore(
        _request(store, method="POST", output_id=saved.id))
    assert restored.status_code == 200
    assert _json(restored)["restored"] is True
    assert _json(restored)["output"]["title"] == "지운 답변"
    assert await store.get_output(OWNER, saved.id) is not None
    assert (await saved_output_routes.output_restore(
        _request(store, method="POST", output_id=saved.id))).status_code == 404


async def test_permanent_delete_requires_title_and_claim_refuses_restore(store, db):
    saved = await _output(store, "영구 삭제 답변")
    before = await saved_output_routes.output_permanent_delete(
        _request(store, method="DELETE", output_id=saved.id, body={"name": "영구 삭제 답변"}))
    assert before.status_code == 404

    assert await store.trash_output(OWNER, saved.id) is True
    wrong = await saved_output_routes.output_permanent_delete(
        _request(store, method="DELETE", output_id=saved.id, body={"name": "다른 이름"}))
    assert wrong.status_code == 400
    assert _json(wrong)["error"]["code"] == "saved_output_name_confirmation_failed"
    assert _scalar(db, "SELECT COUNT(*) FROM saved_outputs WHERE id=?", saved.id) == 1

    assert await store.mark_output_purging(OWNER, saved.id) is True
    assert (await saved_output_routes.output_restore(
        _request(store, method="POST", output_id=saved.id))).status_code == 409
    assert (await saved_output_routes.output_permanent_delete(
        _request(store, method="DELETE", output_id=saved.id,
                 body={"name": "영구 삭제 답변"}))).status_code == 409
    assert await store.unmark_output_purging(OWNER, saved.id) is True

    purged = await saved_output_routes.output_permanent_delete(
        _request(store, method="DELETE", output_id=saved.id, body={"name": "영구 삭제 답변"}))
    assert purged.status_code == 200
    assert _json(purged)["purged"] is True
    assert _scalar(db, "SELECT COUNT(*) FROM saved_outputs WHERE id=?", saved.id) == 0
    assert _scalar(db, "SELECT COUNT(*) FROM saved_outputs WHERE content_text LIKE ?", "%본문 내용%") == 0
    assert (await saved_output_routes.output_restore(
        _request(store, method="POST", output_id=saved.id))).status_code == 404


async def test_expired_trash_is_purged_and_fresh_kept(store, db):
    old = await _output(store, "오래된 답변")
    fresh = await _output(store, "최근 답변")
    assert await store.trash_output(OWNER, old.id) is True
    assert await store.trash_output(OWNER, fresh.id) is True
    db.execute("UPDATE saved_outputs SET deleted_at=? WHERE id=?", (_old_stamp(), old.id))

    expired = await saved_output_routes.output_restore(
        _request(store, method="POST", output_id=old.id))
    assert expired.status_code == 409
    assert _json(expired)["error"]["code"] == "saved_output_trash_expired"

    dry = await purge_expired_saved_outputs(SqliteD1(db), dry_run=True)
    assert dry == {"outputs": 1, "failed_keys": 0}
    assert _scalar(db, "SELECT COUNT(*) FROM saved_outputs WHERE id=?", old.id) == 1

    counts = await purge_expired_saved_outputs(SqliteD1(db))
    assert counts == {"outputs": 1, "failed_keys": 0}
    assert _scalar(db, "SELECT COUNT(*) FROM saved_outputs WHERE id=?", old.id) == 0
    assert _scalar(db, "SELECT COUNT(*) FROM saved_outputs WHERE id=?", fresh.id) == 1


async def test_other_owner_cannot_delete_restore_or_see(store, db, signed_in):
    saved = await _output(store, "내 답변")
    signed_in["user"] = OTHER
    listed = await saved_output_routes.outputs_collection(_request(store))
    assert _json(listed)["outputs"] == []
    assert (await saved_output_routes.output_detail(
        _request(store, method="GET", output_id=saved.id))).status_code == 404
    assert (await saved_output_routes.output_detail(
        _request(store, method="DELETE", output_id=saved.id))).status_code == 404
    assert await store.trash_output(OTHER, saved.id) is False

    signed_in["user"] = OWNER
    assert await store.trash_output(OWNER, saved.id) is True
    signed_in["user"] = OTHER
    other_trash = await saved_output_routes.outputs_collection(
        _request(store, query=b"trashed=1"))
    assert _json(other_trash)["outputs"] == []
    assert (await saved_output_routes.output_restore(
        _request(store, method="POST", output_id=saved.id))).status_code == 404
    assert (await saved_output_routes.output_permanent_delete(
        _request(store, method="DELETE", output_id=saved.id,
                 body={"name": "내 답변"}))).status_code == 404
    assert await store.restore_output(OTHER, saved.id) is False
    assert await store.purge_output(OTHER, saved.id) is False
    assert await store.get_trashed_output(OWNER, saved.id) is not None


async def test_trashed_output_leaves_list_and_conversation_stays(store, db):
    saved = await _output(store, "대화에 붙은 답변")
    assert await store.trash_output(OWNER, saved.id) is True
    assert await store.list_outputs(OWNER) == []
    assert await store.get_output(OWNER, saved.id) is None
    # The saved output is provenance only: trashing it never deletes the
    # conversation or project it came from.
    assert _scalar(db, "SELECT COUNT(*) FROM conversations WHERE id=?", CONVERSATION) == 1
    assert _scalar(db, "SELECT COUNT(*) FROM projects WHERE id=?", PROJECT) == 1


class _NoTrashStore:
    def __init__(self, record):
        self.record = record
        self.delete_calls = 0

    async def list_outputs(self, user_id, limit=100):
        return [self.record] if user_id == OWNER else []

    async def get_output(self, user_id, output_id):
        if user_id == OWNER and output_id == self.record.id:
            return self.record
        return None

    async def delete_output(self, user_id, output_id):
        self.delete_calls += 1
        return True


async def test_store_without_trash_methods_refuses_and_keeps_row():
    record = SavedOutputRecord(
        id="out_" + "e" * 32, title="휴지통 없는 저장소", content_text="본문",
        created_at="2026-01-01T00:00:00Z", updated_at="2026-01-01T00:00:00Z",
    )
    fake = _NoTrashStore(record)

    deleted = await saved_output_routes.output_detail(
        _request(fake, method="DELETE", output_id=record.id))
    assert deleted.status_code == 503
    assert _json(deleted)["error"]["code"] == "saved_output_trash_unavailable"
    assert fake.delete_calls == 0
    assert await fake.get_output(OWNER, record.id) is record

    trashed = await saved_output_routes.outputs_collection(
        _request(fake, query=b"trashed=1"))
    assert trashed.status_code == 503
    assert _json(trashed)["error"]["code"] == "saved_output_trash_unavailable"

    restored = await saved_output_routes.output_restore(
        _request(fake, method="POST", output_id=record.id))
    assert restored.status_code == 503
    assert _json(restored)["error"]["code"] == "saved_output_trash_unavailable"

    purged = await saved_output_routes.output_permanent_delete(
        _request(fake, method="DELETE", output_id=record.id, body={"name": record.title}))
    assert purged.status_code == 503
    assert _json(purged)["error"]["code"] == "saved_output_trash_unavailable"
    assert await fake.get_output(OWNER, record.id) is record


async def test_account_deletion_removes_trashed_outputs(store, db):
    owners = dict((table, where) for table, where in _USER_KEYED_TABLES)
    assert owners.get("saved_outputs") == "user_id = ?"
    mine = await _output(store, "내 휴지통 답변")
    other = await _output(store, "남의 답변", owner=OTHER)
    assert await store.trash_output(OWNER, mine.id) is True
    assert await store.trash_output(OTHER, other.id) is True

    for statement in _delete_batch(SqliteD1(db), OWNER, include_pc_queue_data=False):
        await statement.run()

    assert _scalar(db, "SELECT COUNT(*) FROM saved_outputs WHERE id=?", mine.id) == 0
    assert _scalar(db, "SELECT COUNT(*) FROM saved_outputs WHERE id=?", other.id) == 1

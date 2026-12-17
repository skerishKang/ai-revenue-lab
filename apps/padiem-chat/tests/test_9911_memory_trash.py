"""#9911: approved memories go to a 30-day trash before permanent deletion.

The store runs against the real migrated D1 schema (migration 174). Route
tests call the real handlers with a signed-in fake identity; no app or
server process is started.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import sqlite3
from types import SimpleNamespace

import pytest
from starlette.requests import Request

from app import claw_memory_routes
from app.approved_memory import D1ApprovedMemoryStore, canonicalize_proposal
from app.approved_memory_purge import purge_expired_approved_memories
from app.d1_sqlite import SqliteD1
from _support.migrated_db_template import migrated_connection

OWNER = "usr_" + "a" * 32
OTHER = "usr_" + "b" * 32
WS = "ws_1"
NAME = "회의 메모"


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
def store(db):
    return D1ApprovedMemoryStore(SqliteD1(db))


async def _memory(store, name=NAME, user_id=OWNER):
    proposal = canonicalize_proposal({
        "type": "organization_candidate", "name": name,
        "note": "본문 메모", "source_channel": "web",
    })
    created = await store.approve_memory(user_id=user_id, workspace_id=WS, proposal=proposal)
    return created["memory_id"]


def _scalar(db, sql, *values):
    row = db.execute(sql, values).fetchone()
    return row[0] if row else None


def _json(response):
    return json.loads(response.body.decode("utf-8"))


def _request(store, *, method="GET", memory_id=None, query=b"", body=None, user=OWNER):
    app = SimpleNamespace(state=SimpleNamespace(approved_memory_store=store))
    path = "/api/claw/memory" + (f"/{memory_id}" if memory_id else "")
    scope = {
        "type": "http", "method": method, "path": path,
        "path_params": ({"memory_id": memory_id} if memory_id else {}),
        "headers": [], "query_string": query, "app": app,
    }
    if body is not None:
        raw = json.dumps(body).encode("utf-8")

        async def receive():
            return {"type": "http.request", "body": raw, "more_body": False}

        scope["headers"] = [(b"content-type", b"application/json")]
        return Request(scope, receive)
    return Request(scope)


@pytest.fixture(autouse=True)
def signed_in(monkeypatch):
    monkeypatch.setattr(claw_memory_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(claw_memory_routes, "current_user_id", lambda request: OWNER)


async def test_trash_hides_memory_and_restore_brings_it_back(store, db):
    memory_id = await _memory(store)
    assert await store.trash_approved_memory(user_id=OWNER, workspace_id=WS, memory_id=memory_id) is True
    deleted_at = _scalar(db, "SELECT deleted_at FROM claw_approved_memory WHERE id=?", memory_id)
    assert deleted_at

    assert await store.get_approved_memory(user_id=OWNER, workspace_id=WS, memory_id=memory_id) is None
    assert await store.list_approved_memories(user_id=OWNER, workspace_id=WS) == []
    page, _ = await store.list_approved_memories_page(user_id=OWNER, workspace_id=WS)
    assert page == []

    assert await store.trash_approved_memory(user_id=OWNER, workspace_id=WS, memory_id=memory_id) is True
    assert _scalar(db, "SELECT deleted_at FROM claw_approved_memory WHERE id=?", memory_id) == deleted_at
    trashed = await store.list_trashed_approved_memories(user_id=OWNER, workspace_id=WS)
    assert [row["memory_id"] for row in trashed] == [memory_id]
    assert trashed[0]["deleted_at"] == deleted_at

    assert await store.restore_approved_memory(user_id=OWNER, workspace_id=WS, memory_id=memory_id) is True
    restored = await store.get_approved_memory(user_id=OWNER, workspace_id=WS, memory_id=memory_id)
    assert restored is not None and restored["name"] == NAME
    assert "deleted_at" not in restored
    assert await store.restore_approved_memory(user_id=OWNER, workspace_id=WS, memory_id=memory_id) is False
    assert await store.trash_approved_memory(user_id=OTHER, workspace_id=WS, memory_id=memory_id) is False


async def test_restore_refuses_expired_and_purging_rows(store, db):
    expired_id = await _memory(store, "오래된 메모")
    assert await store.trash_approved_memory(user_id=OWNER, workspace_id=WS, memory_id=expired_id) is True
    old = (datetime.now(timezone.utc) - timedelta(days=31)).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    db.execute("UPDATE claw_approved_memory SET deleted_at=? WHERE id=?", (old, expired_id))
    assert await store.restore_approved_memory(user_id=OWNER, workspace_id=WS, memory_id=expired_id) is False
    assert _scalar(db, "SELECT deleted_at FROM claw_approved_memory WHERE id=?", expired_id) == old

    purging_id = await _memory(store, "지우는 중 메모")
    assert await store.trash_approved_memory(user_id=OWNER, workspace_id=WS, memory_id=purging_id) is True
    assert await store.mark_approved_memory_purging(user_id=OWNER, workspace_id=WS, memory_id=purging_id) is True
    assert await store.restore_approved_memory(user_id=OWNER, workspace_id=WS, memory_id=purging_id) is False
    assert await store.unmark_approved_memory_purging(user_id=OWNER, workspace_id=WS, memory_id=purging_id) is True
    assert await store.restore_approved_memory(user_id=OWNER, workspace_id=WS, memory_id=purging_id) is True


async def test_permanent_delete_removes_only_the_trashed_row(store, db):
    memory_id = await _memory(store)
    assert await store.purge_approved_memory(user_id=OWNER, workspace_id=WS, memory_id=memory_id) is False
    assert await store.trash_approved_memory(user_id=OWNER, workspace_id=WS, memory_id=memory_id) is True
    assert await store.purge_approved_memory(user_id=OTHER, workspace_id=WS, memory_id=memory_id) is False
    assert await store.purge_approved_memory(user_id=OWNER, workspace_id=WS, memory_id=memory_id) is True
    assert _scalar(db, "SELECT COUNT(*) FROM claw_approved_memory WHERE id=?", memory_id) == 0


async def test_auto_purge_removes_expired_rows_and_reclaims_stale_claims(store, db):
    expired_id = await _memory(store, "만료 메모")
    stale_id = await _memory(store, "오래 지우는 중 메모")
    fresh_id = await _memory(store, "아직 안 지우는 중 메모")
    recent_id = await _memory(store, "최근 메모")
    for memory_id in (expired_id, stale_id, fresh_id, recent_id):
        assert await store.trash_approved_memory(user_id=OWNER, workspace_id=WS, memory_id=memory_id) is True
    old = (datetime.now(timezone.utc) - timedelta(days=31)).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    stale_mark = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    db.execute(
        "UPDATE claw_approved_memory SET deleted_at=? WHERE id IN (?,?,?)",
        (old, expired_id, stale_id, fresh_id))
    db.execute(
        "UPDATE claw_approved_memory SET purging_at=? WHERE id=?", (stale_mark, stale_id))
    db.execute(
        "UPDATE claw_approved_memory SET purging_at=? WHERE id=?",
        (datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"), fresh_id))

    counts = await purge_expired_approved_memories(SqliteD1(db))
    assert counts == {"memories": 2, "failed_keys": 0}
    assert _scalar(db, "SELECT COUNT(*) FROM claw_approved_memory WHERE id=?", expired_id) == 0
    assert _scalar(db, "SELECT COUNT(*) FROM claw_approved_memory WHERE id=?", stale_id) == 0
    assert _scalar(db, "SELECT COUNT(*) FROM claw_approved_memory WHERE id=?", fresh_id) == 1
    assert _scalar(db, "SELECT COUNT(*) FROM claw_approved_memory WHERE id=?", recent_id) == 1


async def test_routes_trash_list_restore_and_permanent_delete(store, db, monkeypatch):
    monkeypatch.setattr(claw_memory_routes, "_resolve_memory_workspace",
                        lambda request, uid: _ws())
    memory_id = await _memory(store)

    deleted = await claw_memory_routes.claw_memory_delete(
        _request(store, method="DELETE", memory_id=memory_id))
    assert deleted.status_code == 200
    assert _json(deleted)["trashed"] is True

    live = await claw_memory_routes.claw_memory_list(_request(store, method="GET"))
    assert _json(live)["memories"] == []
    trash = await claw_memory_routes.claw_memory_list(
        _request(store, method="GET", query=b"trashed=1"))
    assert [row["memory_id"] for row in _json(trash)["memories"]] == [memory_id]
    assert _json(trash)["memories"][0]["deleted_at"]

    wrong_name = await claw_memory_routes.claw_memory_permanent_delete(
        _request(store, method="DELETE", memory_id=memory_id, body={"name": "다른 이름"}))
    assert wrong_name.status_code == 400
    assert _json(wrong_name)["error"]["code"] == "approved_memory_name_confirmation_failed"
    assert _scalar(db, "SELECT COUNT(*) FROM claw_approved_memory WHERE id=?", memory_id) == 1

    restored = await claw_memory_routes.claw_memory_restore(
        _request(store, method="POST", memory_id=memory_id))
    assert restored.status_code == 200
    assert _json(restored)["restored"] is True
    assert _json(restored)["memory"]["memory_id"] == memory_id

    await claw_memory_routes.claw_memory_delete(
        _request(store, method="DELETE", memory_id=memory_id))
    purged = await claw_memory_routes.claw_memory_permanent_delete(
        _request(store, method="DELETE", memory_id=memory_id, body={"name": NAME}))
    assert purged.status_code == 200
    assert _json(purged)["purged"] is True
    assert _scalar(db, "SELECT COUNT(*) FROM claw_approved_memory WHERE id=?", memory_id) == 0


async def _ws():
    return WS


async def test_routes_refuse_restore_while_purging_and_foreign_trash(store, db, monkeypatch):
    monkeypatch.setattr(claw_memory_routes, "_resolve_memory_workspace",
                        lambda request, uid: _ws())
    memory_id = await _memory(store)
    assert await store.trash_approved_memory(user_id=OWNER, workspace_id=WS, memory_id=memory_id) is True
    assert await store.mark_approved_memory_purging(user_id=OWNER, workspace_id=WS, memory_id=memory_id) is True

    refused = await claw_memory_routes.claw_memory_restore(
        _request(store, method="POST", memory_id=memory_id))
    assert refused.status_code == 409
    assert _json(refused)["error"]["code"] == "approved_memory_purge_in_progress"

    monkeypatch.setattr(claw_memory_routes, "current_user_id", lambda request: OTHER)
    foreign = await claw_memory_routes.claw_memory_delete(
        _request(store, method="DELETE", memory_id=memory_id))
    assert foreign.status_code == 404

async def test_store_without_trash_method_answers_503_and_never_hard_deletes(store, db, monkeypatch):
    monkeypatch.setattr(claw_memory_routes, "_resolve_memory_workspace",
                        lambda request, uid: _ws())
    memory_id = await _memory(store)
    hard_deleted = []

    class LegacyStore:
        """A store that still offers the pre-#9911 hard delete and no trash move."""

        def __init__(self, inner):
            self._inner = inner

        def __getattr__(self, name):
            if name == "delete_approved_memory":
                async def _record(**kwargs):
                    hard_deleted.append(kwargs)
                    return True
                return _record
            if name in ("trash_approved_memory", "list_trashed_approved_memories",
                        "get_trashed_approved_memory", "restore_approved_memory",
                        "mark_approved_memory_purging", "unmark_approved_memory_purging",
                        "purge_approved_memory"):
                raise AttributeError(name)
            return getattr(self._inner, name)

    response = await claw_memory_routes.claw_memory_delete(
        _request(LegacyStore(store), method="DELETE", memory_id=memory_id))
    assert response.status_code == 503
    assert _json(response)["error"]["code"] == "memory_trash_unavailable"
    assert hard_deleted == []
    assert _scalar(db, "SELECT COUNT(*) FROM claw_approved_memory WHERE id=?", memory_id) == 1
    assert _scalar(db, "SELECT deleted_at FROM claw_approved_memory WHERE id=?", memory_id) is None

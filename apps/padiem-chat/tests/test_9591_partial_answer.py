"""#9591 1단계: 도중 끊긴 답을 부분 답으로 보존하고 화면에만 남긴다.

- 답을 받는 도중 끊기면 받은 내용 그대로 상태 partial로 저장한다.
- 받은 내용이 없으면 지금처럼 실패 문구와 상태 failed로 저장한다.
- 부분 답은 다시 열면 받은 내용으로 보이고, 다음 질문의 모델 맥락에는
  들어가지 않는다(질문은 남는다).
- 기존 행은 마이그레이션 뒤에도 complete이며, 예전 실패 문구 행은 내용
  대조로 여전히 실패로 보인다.
- 새 답이 오면 부분 답 행을 완성 답으로 바꿔 상태 complete가 된다.
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from padiem_ai_core.b14_execution import B14RouteMetadata
from padiem_ai_core.b14_streaming import B14StreamEvent

from app import chat_routes as chat_routes_module
from app import conversation_routes as conversation_routes_module
from app import history_reference
from app.chat_failed_turn import (
    COPY_INTERRUPTED,
    TurnSaveGuard,
    annotate_failed_messages,
    save_partial_exchange,
    save_success_exchange,
)
from app.config import Settings
from app.d1_sqlite import SqliteD1
from app.history import D1HistoryStore
from app.history_constants import PRODUCT_SCOPE_CHAT
from app.main import create_app

USER_ID = "usr_" + "9" * 32
Q1 = "표가 들어가는 긴 답 질문입니다"
Q2 = "후속 질문입니다"
PARTIAL = "앞부분 표의 첫 줄"
MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"


@pytest.fixture(autouse=True)
def _signed_in(monkeypatch):
    monkeypatch.setattr(chat_routes_module, "auth_ready", lambda request: True)
    monkeypatch.setattr(chat_routes_module, "current_user_id", lambda request: USER_ID)
    monkeypatch.setattr(conversation_routes_module, "auth_ready", lambda request: True)
    monkeypatch.setattr(conversation_routes_module, "current_user_id", lambda request: USER_ID)


def _event(content: str | None = None, *, done: bool = False) -> B14StreamEvent:
    return B14StreamEvent(
        model="test-model",
        delta_content=content,
        route=B14RouteMetadata(route_mode="auto"),
        done=done,
    )


class _DeltaThenStall:
    def __init__(self, parts):
        self.parts = parts
        self.closed = False

    async def stream_text_auto(self, messages, *, skill=None, additional_system_context=None):
        try:
            for part in self.parts:
                yield _event(part)
            await asyncio.Event().wait()
        finally:
            self.closed = True


class _StallImmediately:
    def __init__(self):
        self.closed = False

    async def stream_text_auto(self, messages, *, skill=None, additional_system_context=None):
        try:
            await asyncio.Event().wait()
            yield _event("never")  # pragma: no cover - unreachable on purpose
        finally:
            self.closed = True


class _DeltaThenError:
    async def stream_text_auto(self, messages, *, skill=None, additional_system_context=None):
        yield _event(PARTIAL)
        raise RuntimeError("upstream boom")


class _Finish:
    async def stream_text_auto(self, messages, *, skill=None, additional_system_context=None):
        yield _event("완성 답")
        yield _event(done=True)


def _migrated_conn(*, before_status_migration: bool = False) -> sqlite3.Connection:
    db = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
    db.row_factory = sqlite3.Row
    for path in sorted(MIGRATIONS.glob("*.sql")):
        if before_status_migration and path.name.startswith("165_"):
            continue
        db.executescript(path.read_text(encoding="utf-8"))
    db.execute("PRAGMA foreign_keys=OFF")
    return db


def _store(db=None):
    db = db or _migrated_conn()
    return D1HistoryStore(SqliteD1(db)), db


def _app(client, store):
    app = create_app(Settings(runtime_mode="mock"))
    app.state.b14_client = client
    app.state.history_store = store
    app.state.usage_gate_enforced = False
    return app


def _scope(body: bytes, spec_version: str) -> dict:
    return {
        "type": "http", "asgi": {"version": "3.0", "spec_version": spec_version},
        "http_version": "1.1", "method": "POST", "scheme": "http",
        "path": "/api/chat/stream", "raw_path": b"/api/chat/stream", "query_string": b"",
        "root_path": "", "client": ("127.0.0.1", 50000), "server": ("test", 80),
        "headers": [
            (b"host", b"test"), (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode()),
        ],
    }


def _payload(text: str = Q1) -> bytes:
    return json.dumps({"messages": [{"role": "user", "content": text}]}).encode()


def _rows(db) -> list[tuple[str, str, str]]:
    return [
        (row["role"], row["content"], row["status"])
        for row in db.execute(
            "SELECT role, content, status FROM messages ORDER BY sequence_number"
        )
    ]


async def _run_stream(app, *, leave_after: bytes) -> list[bytes]:
    """첫 프레임을 받은 뒤 브라우저가 떠나는 운영(spec 2.3) 모양."""
    body = _payload()
    bodies: list[bytes] = []
    left = asyncio.Event()
    asked = False

    async def receive():
        nonlocal asked
        if not asked:
            asked = True
            return {"type": "http.request", "body": body, "more_body": False}
        await left.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.body":
            chunk = message.get("body", b"")
            bodies.append(chunk)
            if leave_after in chunk:
                left.set()

    await asyncio.wait_for(app(_scope(body, "2.3"), receive, send), timeout=15)
    return bodies


async def _run_to_end(app) -> list[bytes]:
    body = _payload()
    bodies: list[bytes] = []
    asked = False

    async def receive():
        nonlocal asked
        if not asked:
            asked = True
            return {"type": "http.request", "body": body, "more_body": False}
        await asyncio.Event().wait()
        return {"type": "http.disconnect"}  # pragma: no cover - unreachable

    async def send(message):
        if message["type"] == "http.response.body":
            bodies.append(message.get("body", b""))

    await asyncio.wait_for(app(_scope(body, "2.3"), receive, send), timeout=15)
    return bodies


def test_migration_165_existing_rows_complete_legacy_failed_still_detected():
    db = _migrated_conn(before_status_migration=True)
    cols = [row[1] for row in db.execute("PRAGMA table_info(messages)")]
    assert "status" not in cols
    db.execute(
        "INSERT INTO conversations (id, user_id, title, created_at, updated_at) "
        "VALUES ('chat_legacy', ?, 't', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')",
        (USER_ID,),
    )
    for seq, role, content in (
        (0, "user", Q1),
        (1, "assistant", COPY_INTERRUPTED),
        (2, "assistant", "끝까지 받은 답"),
    ):
        db.execute(
            "INSERT INTO messages (id, conversation_id, sequence_number, role, content, created_at) "
            "VALUES (?, 'chat_legacy', ?, ?, ?, '2026-01-01T00:00:00Z')",
            (f"msg_{seq}", seq, role, content),
        )
    status_migration = next(MIGRATIONS.glob("165_*.sql"))
    db.executescript(status_migration.read_text(encoding="utf-8"))

    statuses = [row[0] for row in db.execute("SELECT status FROM messages ORDER BY sequence_number")]
    assert statuses == ["complete", "complete", "complete"]

    detail = annotate_failed_messages({"messages": [
        {"role": "user", "content": Q1, "status": "complete"},
        {"role": "assistant", "content": COPY_INTERRUPTED, "status": "complete"},
        {"role": "assistant", "content": "끝까지 받은 답", "status": "complete"},
    ]})
    assert detail["messages"][1]["failed"] is True
    assert detail["messages"][1]["error_code"] == "interrupted"
    assert "failed" not in detail["messages"][2]


def test_disconnect_after_deltas_saves_partial_with_status():
    store, db = _store()
    client = _DeltaThenStall([PARTIAL])
    app = _app(client, store)
    asyncio.run(_run_stream(app, leave_after=b"event: delta"))
    assert client.closed is True
    assert _rows(db) == [("user", Q1, "complete"), ("assistant", PARTIAL, "partial")]


def test_disconnect_before_any_delta_saves_failed_with_status():
    store, db = _store()
    client = _StallImmediately()
    app = _app(client, store)
    asyncio.run(_run_stream(app, leave_after=b"event: meta"))
    assert client.closed is True
    assert _rows(db) == [("user", Q1, "complete"), ("assistant", COPY_INTERRUPTED, "failed")]


def test_error_after_delta_saves_partial_with_status():
    store, db = _store()
    app = _app(_DeltaThenError(), store)
    asyncio.run(_run_to_end(app))
    assert _rows(db) == [("user", Q1, "complete"), ("assistant", PARTIAL, "partial")]


def test_partial_save_with_legacy_store_signature():
    """assistant_partial을 모르는 저장소에서도 부분 답이 실패 문구로 바뀌지 않는다."""

    class LegacyStore:
        def __init__(self):
            self.calls = []
            self.updates = []

        async def append_exchange(self, user_id, conversation_id, user_text, assistant_text, project_id=None, *, product_scope):
            self.calls.append(assistant_text)
            return conversation_id or "cid-legacy"

        async def _first(self, sql, cid):
            return {"id": "msg-legacy"}

        async def _run(self, sql, *params):
            self.updates.append(params)

    async def scenario():
        direct = LegacyStore()
        saved = await save_partial_exchange(direct, USER_ID, None, Q1, PARTIAL)
        interrupted = LegacyStore()
        guard = TurnSaveGuard(interrupted, USER_ID, None, Q1)
        await guard.interrupt(asyncio.CancelledError(), partial=PARTIAL)
        return saved, direct, interrupted

    saved, direct, interrupted = asyncio.run(scenario())
    assert saved == "cid-legacy"
    assert direct.calls == [PARTIAL]
    assert direct.updates and direct.updates[0][0] == "partial"
    assert interrupted.calls == [PARTIAL]


def test_finish_saves_complete_with_status():
    store, db = _store()
    app = _app(_Finish(), store)
    asyncio.run(_run_to_end(app))
    assert _rows(db) == [("user", Q1, "complete"), ("assistant", "완성 답", "complete")]


def test_partial_detail_and_model_context():
    store, _db = _store()

    async def scenario():
        cid = await save_partial_exchange(store, USER_ID, None, Q1, PARTIAL)
        assert cid
        await store.append_exchange(
            USER_ID, cid, Q2, "완성 답", product_scope=PRODUCT_SCOPE_CHAT,
        )
        detail = await store.get_conversation(
            USER_ID, cid, product_scope=PRODUCT_SCOPE_CHAT,
        )
        context = await store.get_conversation_model_context(
            USER_ID, cid, product_scope=PRODUCT_SCOPE_CHAT,
        )
        return detail, context

    detail, context = asyncio.run(scenario())
    assert [m.get("status", "complete") for m in detail["messages"]] == [
        "complete", "partial", "complete", "complete",
    ]
    annotated = annotate_failed_messages(detail)
    assert annotated["messages"][1]["partial"] is True
    assert "failed" not in annotated["messages"][1]
    assert [(m["role"], m["content"]) for m in context["messages"]] == [
        ("user", Q1), ("user", Q2), ("assistant", "완성 답"),
    ]


def test_success_replaces_partial_row_and_marks_complete():
    store, _db = _store()

    async def scenario():
        cid = await save_partial_exchange(store, USER_ID, None, Q1, PARTIAL)
        assert cid
        await save_success_exchange(store, USER_ID, cid, Q1, "새 완성 답")
        return await store.get_conversation(
            USER_ID, cid, product_scope=PRODUCT_SCOPE_CHAT,
        )

    detail = asyncio.run(scenario())
    assert [(m["role"], m["content"], m.get("status", "complete")) for m in detail["messages"]] == [
        ("user", Q1, "complete"), ("assistant", "새 완성 답", "complete"),
    ]


def test_partial_save_dedupes_same_turn():
    store, _db = _store()

    async def scenario():
        cid = await save_partial_exchange(store, USER_ID, None, Q1, PARTIAL)
        assert cid
        again = await save_partial_exchange(store, USER_ID, cid, Q1, PARTIAL)
        assert again == cid
        return await store.get_conversation(
            USER_ID, cid, product_scope=PRODUCT_SCOPE_CHAT,
        )

    detail = asyncio.run(scenario())
    assert len(detail["messages"]) == 2
    assert detail["messages"][1]["content"] == PARTIAL


def test_partial_status_is_present_when_the_answer_is_inserted():
    store, db = _store()
    db.executescript("""
        CREATE TABLE inserted_answer_status (status TEXT NOT NULL);
        CREATE TRIGGER observe_answer_insert AFTER INSERT ON messages
        WHEN NEW.role = 'assistant' BEGIN
            INSERT INTO inserted_answer_status VALUES (NEW.status);
        END;
    """)
    app = _app(_DeltaThenStall(["앞부분 ", "표의 첫 줄"]), store)
    asyncio.run(_run_stream(app, leave_after="표의 첫 줄".encode()))
    assert _rows(db) == [("user", Q1, "complete"), ("assistant", PARTIAL, "partial")]
    assert db.execute("SELECT status FROM inserted_answer_status").fetchone()[0] == "partial"


@pytest.mark.asyncio
@pytest.mark.parametrize("next_question", [Q1, Q2], ids=["retry", "follow-up"])
async def test_interrupted_stream_then_next_request_uses_saved_context(next_question):
    store, db = _store()
    app = _app(_DeltaThenStall([PARTIAL]), store)
    await _run_stream(app, leave_after=b"event: delta")
    cid = db.execute("SELECT id FROM conversations").fetchone()[0]
    assert _rows(db) == [("user", Q1, "complete"), ("assistant", PARTIAL, "partial")]

    observed = []

    class Finish(_Finish):
        async def stream_text_auto(self, messages, **kwargs):
            observed.extend(messages)
            async for event in super().stream_text_auto(messages, **kwargs):
                yield event

    app.state.b14_client = Finish()
    async with asyncio.timeout(15), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
    ) as client:
        response = await client.post("/api/chat/stream", json={
            "conversation_id": cid,
            "messages": [
                {"role": "user", "content": Q1},
                {"role": "assistant", "content": PARTIAL},
                {"role": "user", "content": next_question},
            ],
        })
    assert response.status_code == 200
    assert "event: done" in response.text
    assert observed[-1] == {"role": "user", "content": next_question}
    assert {"role": "user", "content": Q1} in observed
    assert all(PARTIAL not in row["content"] for row in observed)
    previous = [] if next_question == Q1 else [("user", Q1, "complete"), ("assistant", PARTIAL, "partial")]
    assert _rows(db) == [*previous, ("user", next_question, "complete"), ("assistant", "완성 답", "complete")]


@pytest.mark.asyncio
async def test_partial_answer_is_neither_a_search_hit_nor_a_search_snippet():
    store, db = _store()
    app = _app(_DeltaThenStall([PARTIAL]), store)
    await _run_stream(app, leave_after=b"event: delta")
    cid = db.execute("SELECT id FROM conversations").fetchone()[0]
    async with asyncio.timeout(15):
        assert await store.search_conversations(USER_ID, PARTIAL, product_scope=PRODUCT_SCOPE_CHAT) == []
        db.execute("UPDATE conversations SET title=? WHERE id=?", (PARTIAL, cid))
        hits = await store.search_conversations(USER_ID, PARTIAL, product_scope=PRODUCT_SCOPE_CHAT)
    assert [hit["id"] for hit in hits] == [cid]
    assert hits[0]["snippet"] == ""


@pytest.mark.asyncio
async def test_history_reference_keeps_the_question_but_omits_the_partial_answer(monkeypatch):
    store, db = _store()
    app = _app(_DeltaThenStall([PARTIAL]), store)
    await _run_stream(app, leave_after=b"event: delta")
    cid = db.execute("SELECT id FROM conversations").fetchone()[0]
    monkeypatch.setattr(history_reference, "auth_ready", lambda request: True)
    monkeypatch.setattr(history_reference, "current_user_id", lambda request: USER_ID)
    request = SimpleNamespace(app=app)
    async with asyncio.timeout(15):
        error, _, reference = await history_reference.maybe_history_reference(
            request, {"history_reference": cid}, None, "",
        )
    assert error is None
    assert Q1 in reference
    assert PARTIAL not in reference

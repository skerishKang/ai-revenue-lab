"""#9673: ASGI 앱 작업 자체가 취소돼도 부분 답이 저장돼야 한다.

운영 런타임은 브라우저가 떠나면 응답 생성기만이 아니라 앱 작업 자체를
취소한다. 취소 범위 뒤의 background 저장은 그 취소에 함께 죽어, 새 대화의
첫 턴에서는 대화 행조차 남지 않았다. 저장은 취소가 전달되는 그 자리에서
끝내야 한다.
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path

import pytest
from padiem_ai_core.b14_execution import B14RouteMetadata
from padiem_ai_core.b14_streaming import B14StreamEvent

from app import chat_routes as chat_routes_module
from app import conversation_routes as conversation_routes_module
from app.config import Settings
from app.d1_sqlite import SqliteD1
from app.history import D1HistoryStore
from app.history_constants import PRODUCT_SCOPE_CHAT
from app.main import create_app

USER_ID = "usr_" + "7" * 32
Q1 = "작업 취소 부분 저장 시험 질문"
PARTIAL = "작업 취소에도 남는 부분 답"
MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"


@pytest.fixture(autouse=True)
def _signed_in(monkeypatch):
    monkeypatch.setattr(chat_routes_module, "auth_ready", lambda request: True)
    monkeypatch.setattr(chat_routes_module, "current_user_id", lambda request: USER_ID)
    monkeypatch.setattr(conversation_routes_module, "auth_ready", lambda request: True)
    monkeypatch.setattr(conversation_routes_module, "current_user_id", lambda request: USER_ID)


def _event(content=None, *, done=False):
    return B14StreamEvent(
        model="test-model", delta_content=content,
        route=B14RouteMetadata(route_mode="auto"), done=done,
    )


class _DeltaThenStall:
    async def stream_text_auto(self, messages, *, skill=None, additional_system_context=None):
        yield _event(PARTIAL)
        await asyncio.Event().wait()


class SlowStore(D1HistoryStore):
    """문장마다 왕복 지연을 주는 저장소 대역(운영 저장소 모양)."""

    async def _first(self, sql, *values):
        await asyncio.sleep(0.05)
        return await super()._first(sql, *values)

    async def _run(self, sql, *values):
        await asyncio.sleep(0.05)
        return await super()._run(sql, *values)

    async def _put_full_message(self, *args, **kwargs):
        await asyncio.sleep(0.05)
        return await super()._put_full_message(*args, **kwargs)

    async def _history_message_limit(self, *args, **kwargs):
        await asyncio.sleep(0.05)
        return await super()._history_message_limit(*args, **kwargs)


def _store(store_cls=D1HistoryStore):
    db = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
    db.row_factory = sqlite3.Row
    for path in sorted(MIGRATIONS.glob("*.sql")):
        db.executescript(path.read_text(encoding="utf-8"))
    db.execute("PRAGMA foreign_keys=OFF")
    return store_cls(SqliteD1(db)), db


def _app(store):
    app = create_app(Settings(runtime_mode="mock"))
    app.state.b14_client = _DeltaThenStall()
    app.state.history_store = store
    app.state.usage_gate_enforced = False
    return app


def _rows(db):
    return [
        (row["role"], row["content"], row["status"])
        for row in db.execute(
            "SELECT role, content, status FROM messages ORDER BY sequence_number"
        )
    ]


async def _run_with_task_cancel(app, payload: dict):
    """첫 delta를 받은 뒤 ASGI 앱 작업 자체를 취소한다."""
    body = json.dumps(payload).encode()
    scope = {
        "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1", "method": "POST", "scheme": "http",
        "path": "/api/chat/stream", "raw_path": b"/api/chat/stream", "query_string": b"",
        "root_path": "", "client": ("127.0.0.1", 50000), "server": ("test", 80),
        "headers": [
            (b"host", b"test"), (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode()),
        ],
    }
    saw_delta = asyncio.Event()
    asked = False

    async def receive():
        nonlocal asked
        if not asked:
            asked = True
            return {"type": "http.request", "body": body, "more_body": False}
        await asyncio.Event().wait()
        return {"type": "http.disconnect"}  # pragma: no cover - unreachable

    async def send(message):
        if message["type"] == "http.response.body" and b"event: delta" in message.get("body", b""):
            saw_delta.set()

    task = asyncio.ensure_future(app(scope, receive, send))
    await asyncio.wait_for(saw_delta.wait(), timeout=10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


def test_task_cancel_after_delta_saves_partial_first_turn():
    store, db = _store(SlowStore)
    app = _app(store)

    async def scenario():
        await _run_with_task_cancel(app, {"messages": [{"role": "user", "content": Q1}]})

    asyncio.run(scenario())
    assert _rows(db) == [("user", Q1, "complete"), ("assistant", PARTIAL, "partial")]


def test_task_cancel_after_delta_saves_partial_second_turn():
    store, db = _store(SlowStore)

    async def scenario():
        cid = await store.append_exchange(
            USER_ID, None, "첫 질문", "첫 완성 답", product_scope=PRODUCT_SCOPE_CHAT,
        )
        app = _app(store)
        await _run_with_task_cancel(app, {
            "messages": [
                {"role": "user", "content": "첫 질문"},
                {"role": "assistant", "content": "첫 완성 답"},
                {"role": "user", "content": Q1},
            ],
            "conversation_id": cid,
        })
        return cid

    cid = asyncio.run(scenario())
    assert cid
    assert _rows(db) == [
        ("user", "첫 질문", "complete"),
        ("assistant", "첫 완성 답", "complete"),
        ("user", Q1, "complete"),
        ("assistant", PARTIAL, "partial"),
    ]

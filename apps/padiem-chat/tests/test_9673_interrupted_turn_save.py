"""#9673 1단계: 답을 받는 도중 연결이 끊긴 턴도 질문과 실패 표시가 남는다.

#9632 운영 확인에서 사용자가 240초를 기다리다 화면을 떠나면, 다시 열었을 때
질문까지 사라졌다. 오류 프레임으로 끝난 턴은 #9645 이후 저장되지만, 연결이
끊겨 스트림 생성기가 취소(CancelledError)되거나 닫히는(GeneratorExit) 경로는
실패 저장을 거치지 않았다.

* 운영 uvicorn 은 ASGI spec 2.3 이라 Starlette 가 끊김을 작업 취소로 전한다. 취소
  범위 안의 await 는 다시 취소되므로 저장은 응답의 background 에서 하고, 응답이
  끝나기 전에(요청 작업 안에서) 끝난다.
* 생성기가 닫히는 경로(spec 2.4·정리 단계)는 그 자리에서 저장한다.
* 저장 문구는 실패 턴으로 표시되고, 끝난 턴은 끊겨도 다시 저장되지 않는다.
"""
from __future__ import annotations

import asyncio
import json
import sqlite3

import pytest
from padiem_ai_core.b14_execution import B14RouteMetadata
from padiem_ai_core.b14_streaming import B14StreamEvent

from app import chat_routes as chat_routes_module
from app import conversation_routes as conversation_routes_module
from app.config import Settings
from app.d1_sqlite import SqliteD1
from app.history import D1HistoryStore
from app.main import create_app

USER_ID = "usr_" + "3" * 32
USER_TEXT = "끊긴 턴 저장 시험 질문"
INTERRUPTED = "답변을 끝까지 받지 못했습니다. 다시 시도해 주세요."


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


class _StallAfterFirstDelta:
    """첫 글자 한 조각을 보낸 뒤 새 글자 없이 멈춘 공급자."""

    def __init__(self, *, finish: bool = False):
        self.finish = finish
        self.closed = False

    async def stream_text_auto(self, messages, *, skill=None, additional_system_context=None):
        try:
            yield _event("부분 답변")
            if self.finish:
                yield _event(done=True)
                return
            await asyncio.Event().wait()
        finally:
            self.closed = True


def _store():
    db = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
    db.row_factory = sqlite3.Row
    db.executescript(
        "CREATE TABLE conversations (id TEXT PRIMARY KEY, user_id TEXT, "
        "project_id TEXT, title TEXT, product_scope TEXT NOT NULL DEFAULT 'b62-chat', created_at TEXT, updated_at TEXT, "
        "deleted_at TEXT);"
        "CREATE TABLE messages (id TEXT PRIMARY KEY, conversation_id TEXT, "
        "sequence_number INTEGER, role TEXT, content TEXT, created_at TEXT, "
        "status TEXT NOT NULL DEFAULT 'complete');"
    )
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


def _payload() -> bytes:
    return json.dumps({"messages": [{"role": "user", "content": USER_TEXT}]}).encode()


def _rows(db) -> list[tuple[str, str]]:
    """응답이 끝난 직후의 저장 상태. 기다리지 않는다: 저장은 요청 작업 안에서 끝나야 한다."""
    return [
        (row["role"], row["content"])
        for row in db.execute("SELECT role, content FROM messages ORDER BY sequence_number")
    ]


async def _disconnect_after_first_delta(app) -> list[bytes]:
    """운영 uvicorn(spec 2.3)처럼 첫 글자를 받은 뒤 브라우저가 떠난다."""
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
            bodies.append(message.get("body", b""))
            if b"event: delta" in message.get("body", b""):
                left.set()

    await asyncio.wait_for(app(_scope(body, "2.3"), receive, send), timeout=10)
    return bodies


def test_disconnect_while_stalled_saves_partial_answer():
    store, db = _store()
    client = _StallAfterFirstDelta()
    app = _app(client, store)

    async def scenario():
        bodies = await _disconnect_after_first_delta(app)
        return bodies, _rows(db)

    bodies, rows = asyncio.run(scenario())
    assert any(b"event: delta" in chunk for chunk in bodies)
    assert b"event: done" not in b"".join(bodies)
    assert client.closed is True
    assert rows == [("user", USER_TEXT), ("assistant", "부분 답변")]
    assert db.execute("SELECT status FROM messages WHERE role='assistant'").fetchone()[0] == "partial"


def test_closed_stream_generator_saves_partial_answer(monkeypatch):
    store, db = _store()
    app = _app(_StallAfterFirstDelta(), store)
    captured = []
    original = chat_routes_module._api_chat_stream_response

    def capture(body_iterator, *args, **kwargs):
        captured.append(body_iterator)
        async def empty_body():
            if False:
                yield b""
        # The request finishes its setup while the real stream generator stays pending.
        return original(empty_body(), None)

    monkeypatch.setattr(chat_routes_module, "_api_chat_stream_response", capture)

    async def scenario():
        body = _payload()
        asked = False

        async def receive():
            nonlocal asked
            if not asked:
                asked = True
                return {"type": "http.request", "body": body, "more_body": False}
            await asyncio.Event().wait()

        async def send(message):
            pass

        await asyncio.wait_for(app(_scope(body, "2.4"), receive, send), timeout=10)
        # 서버의 비동기 생성기 정리 훅이 하는 일을 같은 Context 안에서 재현한다.
        # (Starlette 0.41 은 spec 2.4 도 별도 task 의 Context 에서 생성기를 돌려
        # 바깥 task 에서 aclose 하면 제품 코드가 아니라 시험 쪽 Context 가 어긋난다.)
        iterator = captured[0]
        seen_delta = False
        while not seen_delta:
            chunk = await iterator.__anext__()
            seen_delta = b"event: delta" in (chunk if isinstance(chunk, bytes) else chunk.encode())
        await iterator.aclose()
        return _rows(db)

    rows = asyncio.run(scenario())
    assert rows == [("user", USER_TEXT), ("assistant", "부분 답변")]
    assert db.execute("SELECT status FROM messages WHERE role='assistant'").fetchone()[0] == "partial"


def test_reopened_interrupted_turn_is_failed_and_kept_out_of_context():
    from app.chat_failed_turn import FAILED_CONTENTS, annotate_failed_messages, category_for_copy

    assert category_for_copy(INTERRUPTED) == "interrupted"
    assert INTERRUPTED in FAILED_CONTENTS
    detail = annotate_failed_messages({"messages": [
        {"role": "user", "content": USER_TEXT},
        {"role": "assistant", "content": INTERRUPTED},
    ]})
    assert detail["messages"][1] == {
        "role": "assistant", "content": INTERRUPTED, "failed": True, "error_code": "interrupted",
    }


def test_finished_turn_is_not_saved_again_when_generator_closes(monkeypatch):
    store, db = _store()
    app = _app(_StallAfterFirstDelta(finish=True), store)
    captured = []
    original = chat_routes_module._api_chat_stream_response

    def capture(body_iterator, *args, **kwargs):
        captured.append(body_iterator)
        return original(body_iterator, *args, **kwargs)

    monkeypatch.setattr(chat_routes_module, "_api_chat_stream_response", capture)

    async def scenario():
        body = _payload()
        sent: list[bytes] = []
        asked = False

        async def receive():
            nonlocal asked
            if not asked:
                asked = True
                return {"type": "http.request", "body": body, "more_body": False}
            await asyncio.Event().wait()

        async def send(message):
            if message["type"] == "http.response.body":
                sent.append(message.get("body", b""))

        await asyncio.wait_for(app(_scope(body, "2.4"), receive, send), timeout=10)
        await captured[0].aclose()
        return sent, _rows(db)

    sent, rows = asyncio.run(scenario())
    assert any(b"event: done" in chunk for chunk in sent)
    assert rows == [("user", USER_TEXT), ("assistant", "부분 답변")]

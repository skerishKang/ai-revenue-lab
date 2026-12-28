"""#9673 채팅 도중 끊긴 턴의 부분 답·실패 상태와 이어받기 출처를 확인한다."""
from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from app import chat_continue_routes as chat_continue_routes_module
from app import chat_routes as chat_routes_module
from app import conversation_routes as conversation_routes_module
from _support.pc_http_boundary import chat_request, sse_frames
from app.chat_failed_turn import (
    annotate_failed_messages,
    continuation_capable,
    save_partial_exchange,
)
from app.b14_client import ChatStreamEvent, ChatRuntimeError
from app.config import Settings
from app.d1_sqlite import SqliteD1
from app.history import D1HistoryStore, PRODUCT_SCOPE_CHAT
from app.main import create_app

OWNER = "usr_" + "8" * 32
QUESTION = "부분 저장 시험 질문"
PARTIAL = "부분 답변의 첫 조각입니다"
RUN_ID = "chat_pcq_" + "a1" * 16
MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"
EXPECTED_SOURCES = [{
    "url": "https://example.com/meta-earnings",
    "title": "Meta Platforms earnings",
    "retrieved_at": "2026-10-22T00:00:00Z",
}]


def _store():
    db = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
    db.row_factory = sqlite3.Row
    for path in sorted(MIGRATIONS.glob("*.sql")):
        db.executescript(path.read_text(encoding="utf-8"))
    db.execute("PRAGMA foreign_keys=OFF")
    return D1HistoryStore(SqliteD1(db)), db


class _FakeAutoGrounding:
    def decide(self, messages, *, skill, explicit_search=False, util_scope=None):
        from _support.grounding_decision import decide
        return decide(messages, explicit_search=explicit_search, util_scope=util_scope)

    def can_search(self, messages):
        return True

    async def prepare(self, messages, *, skill, additional_system_context=None,
                      explicit_search=False, util_scope=None):
        from padiem_ai_core.contracts import Evidence

        prepared = SimpleNamespace(
            context="웹 근거 사용 규칙\n[1] example",
            evidence=[Evidence(
                id="ev_1", title="Meta Platforms earnings",
                url="https://example.com/meta-earnings",
                snippet="reported revenue",
                retrieved_at="2026-10-22T00:00:00Z",
                provider="tinyfish", source_type="search")],
        )
        return SimpleNamespace(prepared=prepared)


class _FailingModel:
    def __init__(self, *, partial, timeout):
        self.partial, self.timeout = partial, timeout

    async def stream_text_auto(self, messages, **options):
        if self.partial:
            yield ChatStreamEvent(delta_content=PARTIAL)
        if self.timeout:
            raise ChatRuntimeError(504, "upstream_timeout", "시간이 초과했습니다.")
        raise ChatRuntimeError(502, "provider_server_error", "상류 오류")


async def _response(monkeypatch, store, model, grounding=None):
    monkeypatch.setattr(chat_routes_module, "auth_ready", lambda request: True)
    monkeypatch.setattr(chat_routes_module, "current_user_id", lambda request: OWNER)
    request = chat_request({"messages": [{"role": "user", "content": QUESTION}]}, store, model)
    if grounding is not None:
        request.app.state.auto_grounding = grounding
    response = await chat_routes_module.api_chat_stream(request)
    assert response.status_code == 200
    return response


async def _detail_for(db, store):
    row = db.execute(
        "SELECT conversation_id FROM messages WHERE role='user' AND content=? "
        "ORDER BY sequence_number DESC LIMIT 1", (QUESTION,),
    ).fetchone()
    assert row is not None, "user turn was not saved"
    detail = await store.get_conversation(
        OWNER, row["conversation_id"], product_scope=PRODUCT_SCOPE_CHAT)
    assert detail is not None
    return annotate_failed_messages(detail, continuable=continuation_capable(store))


async def _cancel_response(response, reached: asyncio.Event):
    async def collect():
        async for chunk in response.body_iterator:
            if isinstance(chunk, str):
                chunk = chunk.encode()
            yield chunk

    chunks: list[bytes] = []

    async def consume():
        async for chunk in collect():
            chunks.append(chunk)

    task = asyncio.create_task(consume())
    await asyncio.wait_for(reached.wait(), timeout=10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    return chunks


@pytest.mark.asyncio
async def test_stream_stop_saves_partial_with_sources(monkeypatch):
    store, db = _store()
    try:
        model = _HoldB14()
        response = await _response(monkeypatch, store, model, _FakeAutoGrounding())
        await _cancel_response(response, model.reached)
        detail = await _detail_for(db, store)
        last = detail["messages"][-1]
        assert last["role"] == "assistant"
        assert last["content"] == PARTIAL
        assert last["status"] == "partial"
        assert last.get("partial") is True
        assert last.get("continuable") is True
        assert last.get("sources") == EXPECTED_SOURCES
    finally:
        db.close()


@pytest.mark.asyncio
async def test_stream_error_after_text_saves_partial(monkeypatch):
    store, db = _store()
    try:
        model = _FailingModel(partial=True, timeout=False)
        response = await _response(monkeypatch, store, model)
        raw = b"".join([bytes(chunk) async for chunk in getattr(response, "body_iterator")])
        name, data = sse_frames(raw)[-1]
        assert name == "error"
        assert data["error"]["code"] == "provider_server_error"
        detail = await _detail_for(db, store)
        last = detail["messages"][-1]
        assert last["content"] == PARTIAL
        assert last["status"] == "partial"
    finally:
        db.close()


@pytest.mark.asyncio
async def test_stream_fail_before_first_token_saves_failed_turn(monkeypatch):
    store, db = _store()
    try:
        model = _FailingModel(partial=False, timeout=False)
        response = await _response(monkeypatch, store, model)
        raw = b"".join([bytes(chunk) async for chunk in getattr(response, "body_iterator")])
        name, data = sse_frames(raw)[-1]
        assert name == "error"
        assert data["error"]["code"] == "provider_server_error"
        detail = await _detail_for(db, store)
        last = detail["messages"][-1]
        assert last["status"] == "failed"
        assert last.get("failed") is True
        assert last["content"] == "답변을 불러오지 못했습니다. 다시 시도해 주세요."
    finally:
        db.close()


@pytest.mark.asyncio
async def test_direct_timeout_saves_failed_turn(monkeypatch):
    store, db = _store()
    try:
        model = _FailingModel(partial=False, timeout=True)
        response = await _response(monkeypatch, store, model)
        raw = b"".join([bytes(chunk) async for chunk in getattr(response, "body_iterator")])
        name, data = sse_frames(raw)[-1]
        assert name == "error"
        assert data["error"]["code"] == "upstream_timeout"
        detail = await _detail_for(db, store)
        last = detail["messages"][-1]
        assert last["status"] == "failed"
        assert last["content"] == "응답이 늦어 답변을 만들지 못했습니다. 다시 시도해 주세요."
    finally:
        db.close()


@pytest.mark.asyncio
async def test_direct_cancel_saves_interrupted_failed_turn(monkeypatch):
    store, db = _store()
    try:
        model = _HoldB14(before_text=True)
        response = await _response(monkeypatch, store, model)
        await _cancel_response(response, model.reached)
        detail = await _detail_for(db, store)
        last = detail["messages"][-1]
        assert last["status"] == "failed"
        assert last["content"] == "답변을 끝까지 받지 못했습니다. 다시 시도해 주세요."
    finally:
        db.close()


class _HoldB14:
    """채팅용 가짜 클라이언트: 첫 조각 뒤 멈춘다."""

    def __init__(self, before_text=False):
        self.before_text = before_text
        self.reached = asyncio.Event()

    async def stream_text_auto(self, messages, *, skill=None,
                               additional_system_context=None, **kwargs):
        from padiem_ai_core.b14_execution import B14RouteMetadata
        from padiem_ai_core.b14_streaming import B14StreamEvent

        if self.before_text:
            self.reached.set()
            await asyncio.Event().wait()
        yield B14StreamEvent(
            model="test-model", delta_content=PARTIAL,
            route=B14RouteMetadata(route_mode="auto"))
        self.reached.set()
        await asyncio.Event().wait()


@pytest.mark.asyncio
async def test_plain_stream_stop_saves_partial(monkeypatch):
    store, db = _store()
    try:
        b14 = _HoldB14()
        response = await _response(monkeypatch, store, b14)
        await _cancel_response(response, b14.reached)
        detail = await _detail_for(db, store)
        last = detail["messages"][-1]
        assert last["content"] == PARTIAL
        assert last["status"] == "partial"
        assert last.get("continuable") is True
    finally:
        db.close()


@pytest.mark.asyncio
async def test_finish_stream_turn_stamps_partial_and_sources():
    store, db = _store()
    try:
        cid = await store.begin_chat_stream_turn(
            user_id=OWNER, run_id=RUN_ID, workspace_id="ws_" + "e" * 12,
            user_text=QUESTION, conversation_id=None)
        saved = await store.finish_chat_stream_turn(
            user_id=OWNER, run_id=RUN_ID, answer=PARTIAL,
            sources=EXPECTED_SOURCES, assistant_status="partial")
        assert saved == cid
        detail = await store.get_conversation(
            OWNER, cid, product_scope=PRODUCT_SCOPE_CHAT)
        last = detail["messages"][-1]
        assert last["content"] == PARTIAL
        assert last["status"] == "partial"
        assert last.get("sources") == EXPECTED_SOURCES
    finally:
        db.close()


class _ContinueFinish:
    async def stream_text_auto(self, messages, *, skill=None,
                               additional_system_context=None, continuation=None,
                               **kwargs):
        from padiem_ai_core.b14_execution import B14RouteMetadata
        from padiem_ai_core.b14_streaming import B14StreamEvent

        yield B14StreamEvent(
            model="test-model", delta_content=" 이어지는 글입니다",
            route=B14RouteMetadata(route_mode="auto"))
        yield B14StreamEvent(
            model="test-model", done=True,
            route=B14RouteMetadata(route_mode="auto"))


@pytest.mark.asyncio
async def test_continue_preserves_partial_sources(monkeypatch):
    for module in (chat_routes_module, conversation_routes_module,
                   chat_continue_routes_module):
        monkeypatch.setattr(module, "auth_ready", lambda request: True)
        monkeypatch.setattr(module, "current_user_id", lambda request: OWNER)
    store, db = _store()
    try:
        cid = await save_partial_exchange(
            store, OWNER, None, QUESTION, PARTIAL, sources=EXPECTED_SOURCES)
        assert cid
        app = create_app(Settings(runtime_mode="mock"))
        app.state.b14_client = _ContinueFinish()
        app.state.history_store = store
        app.state.usage_gate_enforced = False

        def call():
            with TestClient(app) as client:
                return client.post(
                    "/api/chat/continue",
                    json={"conversation_id": cid, "tier": "free"})

        response = await asyncio.to_thread(call)
        assert response.status_code == 200
        assert '"done": true' in response.text or '"done":true' in response.text
        detail = await store.get_conversation(
            OWNER, cid, product_scope=PRODUCT_SCOPE_CHAT)
        messages = detail["messages"]
        assert len(messages) == 2
        last = messages[-1]
        assert last["content"] == PARTIAL + " 이어지는 글입니다"
        assert last.get("status") in (None, "complete")
        assert last.get("sources") == EXPECTED_SOURCES
    finally:
        db.close()

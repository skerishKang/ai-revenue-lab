"""#9673 후속: orchestration 경로에서 끊긴 턴도 부분 답·실패 턴으로 저장되는지.

Chat 화면은 /api/orchestration으로 보내는데, 끊긴 턴 저장·부분 답·이어서
받기(#9591·#9632·#9673)는 chat_routes 경로에만 있었다. 계약:

- 답을 받다 중지하거나 연결이 끊기면, 받은 글까지 부분 답(status=partial,
  출처 포함)으로 저장되고 대화 상세에서 continuable=true가 된다.
- 공급자 오류·시간 초과로 첫 글자 뒤에 끝나면 부분 답이, 첫 글자 전에
  끝나면 실패 턴이 chat_routes와 같은 문구·상태로 저장된다.
- PC 스트림 종료(finish_chat_stream_turn)도 부분 상태와 출처를 찍을 수 있고,
  PC SSE 릴레이는 끊긴 자리에서 받은 글을 건네준다.
- 이어서 받기(/api/chat/continue)로 완성하면 부분 답의 출처가 완성본에 남는다.
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.requests import Request
from starlette.testclient import TestClient

from app import chat_continue_routes as chat_continue_routes_module
from app import chat_routes as chat_routes_module
from app import conversation_routes as conversation_routes_module
from app import orchestration_routes as routes
from app.chat_failed_turn import (
    annotate_failed_messages,
    continuation_capable,
    save_partial_exchange,
)
from app.claw_live_events import chat_pc_orchestration_sse
from app.config import Settings
from app.d1_sqlite import SqliteD1
from app.history import D1HistoryStore, PRODUCT_SCOPE_CHAT
from app.main import create_app
from app.orchestration_bridge import B62OrchestrationError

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


class _Result:
    def __init__(self, answer="완성 답변", user_text=QUESTION):
        self.answer = answer
        self.conversation_id = None
        self.orchestration = {"status": "completed"}
        self.decision_status = "completed"
        self.user_text = user_text


class _HoldBridge:
    """첫 조각을 내보낸 뒤 시험이 풀어 줄 때까지 멈추는 스트림 브리지."""

    def __init__(self, first_text=PARTIAL):
        self.first_text = first_text
        self.reached = asyncio.Event()

    async def start_stream(self, **kwargs):
        yield {"text_delta": {"delta": self.first_text}}
        self.reached.set()
        await asyncio.Event().wait()

    async def start(self, **kwargs):
        raise AssertionError("buffered fallback must not run after a cancel")


class _ErrorAfterBridge:
    async def start_stream(self, **kwargs):
        yield {"text_delta": {"delta": PARTIAL}}
        raise RuntimeError("engine boom")

    async def start(self, **kwargs):
        raise AssertionError("buffered fallback must not run after text")


class _FailBeforeBridge:
    async def start_stream(self, **kwargs):
        raise RuntimeError("engine down")
        yield  # pragma: no cover - async generator shape

    async def start(self, **kwargs):
        raise RuntimeError("engine still down")


class _DirectBridge:
    def __init__(self, exc=None, *, hold=False):
        self.exc = exc
        self.hold = hold

    async def start(self, **kwargs):
        if self.hold:
            await asyncio.Event().wait()
        raise self.exc


class _FakeAutoGrounding:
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


async def _no_pc_lane(*args, **kwargs):
    return None


def _install(monkeypatch, bridge):
    import app.chat_pc_drive as lane

    monkeypatch.setattr(routes, "_bridge", lambda request: bridge)
    monkeypatch.setattr(routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(routes, "current_user_id", lambda request: OWNER)
    monkeypatch.setattr(lane, "auth_ready", lambda request: True)
    monkeypatch.setattr(lane, "current_user_id", lambda request: OWNER)
    monkeypatch.setattr(lane, "execute_chat_pc_drive_lane", _no_pc_lane)

    async def _pc_context(request, *, uid, requested_device_id=None, user_text=None):
        return None

    monkeypatch.setattr(lane, "resolve_chat_pc_stream_context", _pc_context)


def _request(store, bridge, *, ndjson=False, model_first=False, b14_client=None,
             grounding=None):
    headers = [(b"content-type", b"application/json")]
    if ndjson:
        headers.append((b"accept", b"application/x-ndjson"))
    request = Request({
        "type": "http", "method": "POST", "path": "/api/orchestration",
        "headers": headers,
    })
    request.scope["app"] = SimpleNamespace(state=SimpleNamespace(
        orchestration_bridge=bridge,
        orchestration_stream_enabled=ndjson,
        model_first_enabled=model_first,
        history_store=store,
        usage_gate_enforced=False,
        usage_gate=None,
        b14_client=b14_client,
        b66_member_admin_store=SimpleNamespace(is_admin=False, runtime_access=None),
        settings=SimpleNamespace(runtime_mode="mock"),
        auto_grounding=grounding,
        central_model_policy_store=None,
        b14_catalog_source=None,
    ))
    request._body = json.dumps(
        {"messages": [{"role": "user", "content": QUESTION}]}).encode("utf-8")
    return request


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
async def test_ndjson_stop_saves_partial_with_sources(monkeypatch):
    store, db = _store()
    try:
        bridge = _HoldBridge()
        _install(monkeypatch, bridge)
        response = await routes.api_orchestration(_request(
            store, bridge, ndjson=True, grounding=_FakeAutoGrounding()))
        await _cancel_response(response, bridge.reached)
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
async def test_ndjson_error_after_text_saves_partial(monkeypatch):
    store, db = _store()
    try:
        bridge = _ErrorAfterBridge()
        _install(monkeypatch, bridge)
        response = await routes.api_orchestration(_request(store, bridge, ndjson=True))
        frames = []
        async for chunk in response.body_iterator:
            frames.append(json.loads(chunk.decode("utf-8")))
        assert frames[-1]["type"] == "error"
        detail = await _detail_for(db, store)
        last = detail["messages"][-1]
        assert last["content"] == PARTIAL
        assert last["status"] == "partial"
    finally:
        db.close()


@pytest.mark.asyncio
async def test_ndjson_fail_before_first_token_saves_failed_turn(monkeypatch):
    store, db = _store()
    try:
        bridge = _FailBeforeBridge()
        _install(monkeypatch, bridge)
        response = await routes.api_orchestration(_request(store, bridge, ndjson=True))
        frames = []
        async for chunk in response.body_iterator:
            frames.append(json.loads(chunk.decode("utf-8")))
        assert frames[-1]["type"] == "error"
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
        bridge = _DirectBridge(B62OrchestrationError(
            "upstream_timeout", "시간이 초과했습니다.", status_code=504))
        _install(monkeypatch, bridge)
        response = await routes.api_orchestration(_request(store, bridge))
        assert response.status_code == 504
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
        bridge = _DirectBridge(hold=True)
        _install(monkeypatch, bridge)
        task = asyncio.create_task(
            routes.api_orchestration(_request(store, bridge)))
        await asyncio.sleep(0.3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        detail = await _detail_for(db, store)
        last = detail["messages"][-1]
        assert last["status"] == "failed"
        assert last["content"] == "답변을 끝까지 받지 못했습니다. 다시 시도해 주세요."
    finally:
        db.close()


class _HoldB14:
    """model-first용 가짜 클라이언트: 첫 조각 뒤 멈춘다."""

    def __init__(self):
        self.reached = asyncio.Event()

    async def stream_text_auto(self, messages, *, skill=None,
                               additional_system_context=None, **kwargs):
        from padiem_ai_core.b14_execution import B14RouteMetadata
        from padiem_ai_core.b14_streaming import B14StreamEvent

        yield B14StreamEvent(
            model="test-model", delta_content=PARTIAL,
            route=B14RouteMetadata(route_mode="auto"))
        self.reached.set()
        await asyncio.Event().wait()


@pytest.mark.asyncio
async def test_model_first_ndjson_stop_saves_partial(monkeypatch):
    store, db = _store()
    try:
        bridge = _DirectBridge(hold=True)
        b14 = _HoldB14()
        _install(monkeypatch, bridge)
        response = await routes.api_orchestration(_request(
            store, bridge, ndjson=True, model_first=True, b14_client=b14))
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


@pytest.mark.asyncio
async def test_pc_sse_interrupt_receives_partial_text():
    started = asyncio.Event()
    interrupted: list[str] = []

    async def stream():
        yield {"text_delta": {"delta": PARTIAL}}
        started.set()
        await asyncio.Event().wait()

    async def on_interrupted(partial_text, *, failed=False):
        interrupted.append(partial_text)

    async def on_completed(result):
        raise AssertionError("must not complete")

    response = chat_pc_orchestration_sse(
        stream(), pc_run_id=RUN_ID, on_completed=on_completed,
        on_interrupted=on_interrupted)

    async def consume():
        async for _chunk in response.body_iterator:
            pass

    task = asyncio.create_task(consume())
    await asyncio.wait_for(started.wait(), timeout=10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert interrupted == [PARTIAL]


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

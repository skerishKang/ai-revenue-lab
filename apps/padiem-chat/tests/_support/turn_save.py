"""질문과 답 저장 시험의 공용 도구: 세 길을 같은 저장소(실제 표 구조)로 돌린다."""
from __future__ import annotations

import asyncio
import json
import sqlite3
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from padiem_ai_core.b14_execution import B14RouteMetadata
from padiem_ai_core.b14_streaming import B14StreamEvent
from starlette.requests import Request
from starlette.testclient import TestClient

from _support.claw_general_routing import SIGNED_IN_USER_ID, _payload, _settings
from _support.live_sse_relay import SUBJECT
from _support.migrated_db_template import apply_copied_migrations
from app import chat_routes, orchestration_routes
from app.app_factory import create_app
from app.auth import SESSION_COOKIE, create_session_token
from app.config import Settings
from app.d1_sqlite import SqliteD1
from app.history import D1HistoryStore
from app.queue_store_proxy import QueueForwardingHistoryStore

OWNER = SIGNED_IN_USER_ID
QUESTION = "처음 보낸 질문입니다"
ANSWER = "끝까지 만든 답입니다"
PART = "먼저 받은 앞부분"


class _NoQueueCalls:
    async def call(self, method, **_arguments):
        raise AssertionError("대화 저장이 PC 큐를 부르면 안 된다: " + method)


class HeldStore(D1HistoryStore):
    """답이 들어가는 순간을 시험이 붙잡을 수 있는 저장소."""

    saving: asyncio.Event | None = None
    release: asyncio.Event | None = None
    held_text = ANSWER

    async def _run(self, sql, *values):
        if self.saving is not None and self.held_text in values:
            self.saving.set()
            await self.release.wait()
        return await super()._run(sql, *values)


class BrokenStore(D1HistoryStore):
    """대화 저장만 실패하는 저장소."""

    async def append_exchange(self, *args, **kwargs):
        raise RuntimeError("store is down")


def open_store(store_cls=D1HistoryStore, *, queue_host: bool = False):
    db = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
    db.row_factory = sqlite3.Row
    apply_copied_migrations(db)
    db.execute("PRAGMA foreign_keys = OFF")
    store = store_cls(SqliteD1(db))
    return (QueueForwardingHistoryStore(store, _NoQueueCalls()) if queue_host else store), db


def saved_turns(db) -> list[list[tuple[str, str, str]]]:
    """대화마다 (역할, 내용, 상태)를 순서대로 돌려준다."""
    found = []
    for row in db.execute("SELECT id FROM conversations WHERE deleted_at IS NULL ORDER BY rowid"):
        found.append([
            (item["role"], item["content"], item["status"]) for item in db.execute(
                "SELECT role, content, status FROM messages WHERE conversation_id=? "
                "ORDER BY sequence_number", (row["id"],))
        ])
    return found


def questions(db) -> list[str]:
    return [content for turn in saved_turns(db) for role, content, _ in turn if role == "user"]


def event(content=None, *, done=False):
    return B14StreamEvent(
        model="test-model", delta_content=content,
        route=B14RouteMetadata(route_mode="auto"), done=done,
    )


class ScriptedModel:
    """호출마다 준비한 순서를 따라 답한다. 조각은 글, 예외는 그 자리에서 난다."""

    def __init__(self, *turns):
        self.turns = list(turns)
        self.calls = 0

    async def stream_text_auto(self, messages, **_kwargs):
        self.calls += 1
        for item in self.turns.pop(0):
            if isinstance(item, BaseException):
                raise item
            if item == "hold":
                await asyncio.Event().wait()
            elif item == "done":
                yield event(done=True)
            else:
                yield event(item)

    async def complete(self, messages, **_kwargs):
        self.calls += 1
        text = ""
        for item in self.turns.pop(0):
            if isinstance(item, BaseException):
                raise item
            if item == "hold":
                await asyncio.Event().wait()
            elif item != "done":
                text += item
        return {"answer": text}


class ScriptedBridge:
    """작업 길의 엔진 대역. 조각을 흘리고 result로 끝난다."""

    ready = True

    def __init__(self, *turns):
        self.turns = list(turns)
        self.calls = 0

    @staticmethod
    def _result(text, fields):
        return SimpleNamespace(
            answer=text, conversation_id=fields.get("conversation_id"),
            orchestration={"status": "completed"}, decision_status="completed",
            user_text=fields["user_text"],
        )

    async def start_stream(self, **fields):
        self.calls += 1
        text = ""
        for item in self.turns.pop(0):
            if isinstance(item, BaseException):
                raise item
            if item == "hold":
                await asyncio.Event().wait()
            elif item == "done":
                yield {"result": self._result(text, fields)}
            else:
                text += item
                yield {"text_delta": {"delta": item}}

    async def start(self, **fields):
        self.calls += 1
        text = ""
        for item in self.turns.pop(0):
            if isinstance(item, BaseException):
                raise item
            if item == "hold":
                await asyncio.Event().wait()
            elif item != "done":
                text += item
        return self._result(text, fields)


def sign_in(monkeypatch) -> None:
    import app.chat_pc_drive as lane

    async def _no_pc(request, **_kwargs):
        return None

    for module in (chat_routes, orchestration_routes, lane):
        monkeypatch.setattr(module, "auth_ready", lambda request: True)
        monkeypatch.setattr(module, "current_user_id", lambda request: OWNER)
    monkeypatch.setattr(lane, "resolve_chat_pc_stream_context", _no_pc)
    monkeypatch.setattr(
        orchestration_routes, "_bridge",
        lambda request: request.app.state.orchestration_bridge)


def chat_app(store, model):
    app = create_app(Settings(runtime_mode="mock"))
    app.state.b14_client = model
    app.state.history_store = store
    app.state.usage_gate_enforced = False
    return app


def body(conversation_id=None, text=QUESTION, **extra) -> dict:
    payload = {"messages": [{"role": "user", "content": text}], **extra}
    if conversation_id:
        payload["conversation_id"] = conversation_id
    return payload


async def post(app, path: str, payload: dict, *, headers=()):
    """ASGI로 한 번 보내고 (상태 코드, 본문)을 돌려준다. 취소하면 앱 작업이 취소된다."""
    raw = json.dumps(payload).encode()
    sent = False
    status = 0
    chunks: list[bytes] = []

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": raw, "more_body": False}
        await asyncio.Event().wait()

    async def send(message):
        nonlocal status
        if message["type"] == "http.response.start":
            status = message["status"]
        elif message["type"] == "http.response.body":
            chunks.append(message.get("body", b""))

    await app({
        "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1", "method": "POST", "scheme": "http", "path": path,
        "raw_path": path.encode(), "query_string": b"", "root_path": "",
        "client": ("127.0.0.1", 50000), "server": ("test", 80),
        "headers": [(b"host", b"test"), (b"content-type", b"application/json"),
                    (b"content-length", str(len(raw)).encode()), *headers],
    }, receive, send)
    return status, b"".join(chunks).decode()


def orchestration_request(store, bridge, payload, *, ndjson=True, model=None, headers=()):
    fields = [(b"content-type", b"application/json"), *headers]
    if ndjson:
        fields.append((b"accept", b"application/x-ndjson"))
    request = Request({
        "type": "http", "method": "POST", "path": "/api/orchestration", "headers": fields})
    request.scope["app"] = SimpleNamespace(state=SimpleNamespace(
        orchestration_bridge=bridge, orchestration_stream_enabled=ndjson,
        model_first_enabled=model is not None, history_store=store,
        usage_gate_enforced=False, usage_gate=None, b14_client=model,
        b66_member_admin_store=SimpleNamespace(is_admin=False, runtime_access=None),
        settings=SimpleNamespace(runtime_mode="mock"), auto_grounding=None,
        central_model_policy_store=None, b14_catalog_source=None,
    ))
    request._body = json.dumps(payload).encode()
    return request


async def orchestrate(store, bridge, payload, **options) -> dict:
    """작업 길 한 번. 마지막 줄(또는 JSON 본문)을 돌려준다."""
    response = await orchestration_routes.api_orchestration(
        orchestration_request(store, bridge, payload, **options))
    if not hasattr(response, "body_iterator"):
        return json.loads(response.body)
    frames = [json.loads(chunk) async for chunk in response.body_iterator]
    return frames[-1]


def last_sse(text: str) -> tuple[str, dict]:
    frame = text.strip().split("\n\n")[-1]
    name = next(row[7:] for row in frame.split("\n") if row.startswith("event: "))
    data = next(row[6:] for row in frame.split("\n") if row.startswith("data: "))
    return name, json.loads(data)


@contextmanager
def claw_client(store, adapter):
    settings = _settings()
    app = create_app(settings=settings, history_store=store, claw_p01_adapter=adapter)
    app.state.claw_live_sse_enabled = True
    with patch("app.b54_canonical_session.resolve_current_b54_canonical_session",
               new=AsyncMock(return_value=SimpleNamespace(auth_session=SimpleNamespace(
                   subject=SimpleNamespace(subject_id=SUBJECT), tenant_id="ws_turn_save")))):
        with TestClient(app, base_url="https://chat.example.test") as client:
            client.cookies.set(
                SESSION_COOKIE,
                create_session_token(settings, OWNER, canonical_session_id="session_test_a"),
                domain="chat.example.test", path="/")
            yield client


def claw_headers(client, extra) -> list[tuple[bytes, bytes]]:
    """``post``로 Claw 길을 부를 때 쓰는 로그인 쿠키와 출처."""
    cookie = "; ".join(f"{item.name}={item.value}" for item in client.cookies.jar)
    fields = {"origin": "https://chat.example.test", "cookie": cookie, **extra}
    return [(name.lower().encode(), value.encode()) for name, value in fields.items()]


def claw_body(conversation_id=None, **extra) -> dict:
    payload = _payload(messages=[{"role": "user", "content": QUESTION}], **extra)
    if conversation_id:
        payload["conversation_id"] = conversation_id
    return payload

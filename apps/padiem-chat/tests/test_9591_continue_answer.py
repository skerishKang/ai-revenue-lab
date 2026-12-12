"""#9591 2단계: 끊긴 턴 이어서 받기.

- 이어서 받기 요청에는 저장된 일부 답의 끝(4,096자 이내)이 continuation으로 실린다.
- 다 받으면 한 턴으로 완성 답(complete)이 되고, 본문은 일부 답 + 이어 쓴 부분이다.
- 이어 받기 중 다시 끊기면 늘어난 일부 답으로 partial이 된다.
- 저장소가 부분 답 저장을 받지 못하면 이어서 받기를 제공하지 않는다.
"""
from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path

import httpx
import pytest
from padiem_ai_core.b14_execution import B14RouteMetadata, B14RoutingOptions
from padiem_ai_core.b14_streaming import B14StreamEvent

from app import chat_continue_routes as chat_continue_routes_module
from app import chat_routes as chat_routes_module
from app import conversation_routes as conversation_routes_module
from app.chat_failed_turn import annotate_failed_messages, save_partial_exchange
from app.config import Settings
from app.d1_sqlite import SqliteD1
from app.history import D1HistoryStore
from app.history_constants import PRODUCT_SCOPE_CHAT
from app.main import create_app

USER_ID = "usr_" + "8" * 32
Q1 = "표가 들어가는 긴 답 질문입니다"
PARTIAL = "앞부분 표의 첫 줄"
CONTINUED = " 이어지는 글입니다"
MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"


@pytest.fixture(autouse=True)
def _signed_in(monkeypatch):
    monkeypatch.setattr(chat_routes_module, "auth_ready", lambda request: True)
    monkeypatch.setattr(chat_routes_module, "current_user_id", lambda request: USER_ID)
    monkeypatch.setattr(chat_continue_routes_module, "auth_ready", lambda request: True)
    monkeypatch.setattr(chat_continue_routes_module, "current_user_id", lambda request: USER_ID)
    monkeypatch.setattr(conversation_routes_module, "auth_ready", lambda request: True)
    monkeypatch.setattr(conversation_routes_module, "current_user_id", lambda request: USER_ID)


def _event(content: str | None = None, *, done: bool = False) -> B14StreamEvent:
    return B14StreamEvent(
        model="test-model",
        delta_content=content,
        route=B14RouteMetadata(route_mode="auto"),
        done=done,
    )


class _ContinueFinish:
    def __init__(self):
        self.calls = []

    async def stream_text_auto(self, messages, *, skill=None, additional_system_context=None, continuation=None, **kwargs):
        self.calls.append({"messages": list(messages), "continuation": continuation})
        yield _event(CONTINUED)
        yield _event(done=True)


class _ContinueStall:
    def __init__(self):
        self.calls = []

    async def stream_text_auto(self, messages, *, skill=None, additional_system_context=None, continuation=None, **kwargs):
        self.calls.append({"messages": list(messages), "continuation": continuation})
        yield _event(" 늘어난 부분")
        raise RuntimeError("upstream boom")


def _store():
    db = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
    db.row_factory = sqlite3.Row
    for path in sorted(MIGRATIONS.glob("*.sql")):
        db.executescript(path.read_text(encoding="utf-8"))
    db.execute("PRAGMA foreign_keys=OFF")
    return D1HistoryStore(SqliteD1(db)), db


def _app(client, store):
    app = create_app(Settings(runtime_mode="mock"))
    app.state.b14_client = client
    app.state.history_store = store
    app.state.usage_gate_enforced = False
    return app


def _rows(db) -> list[tuple[str, str, str]]:
    return [
        (row["role"], row["content"], row["status"])
        for row in db.execute(
            "SELECT role, content, status FROM messages ORDER BY sequence_number"
        )
    ]


async def _seed_partial(store, text=PARTIAL):
    cid = await save_partial_exchange(store, USER_ID, None, Q1, text)
    assert cid
    return cid


@pytest.mark.asyncio
async def test_continue_completes_the_same_turn_with_appended_text():
    store, db = _store()
    client = _ContinueFinish()
    app = _app(client, store)
    cid = await _seed_partial(store)

    async with asyncio.timeout(15), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
    ) as http:
        response = await http.post("/api/chat/continue", json={"conversation_id": cid})

    assert response.status_code == 200
    assert "event: delta" in response.text
    assert f'"delta":"{CONTINUED}"' in response.text.replace(" ", "") or CONTINUED.strip() in response.text
    assert "event: done" in response.text
    assert len(client.calls) == 1
    assert client.calls[0]["continuation"] == PARTIAL
    assert client.calls[0]["messages"][-1] == {"role": "user", "content": Q1}
    assert _rows(db) == [
        ("user", Q1, "complete"),
        ("assistant", PARTIAL + CONTINUED, "complete"),
    ]

    context = await store.get_conversation_model_context(
        USER_ID, cid, product_scope=PRODUCT_SCOPE_CHAT,
    )
    assert ("assistant", PARTIAL + CONTINUED) in [
        (m["role"], m["content"]) for m in context["messages"]
    ]


@pytest.mark.asyncio
async def test_continue_interrupted_again_grows_partial():
    store, db = _store()
    client = _ContinueStall()
    app = _app(client, store)
    cid = await _seed_partial(store)

    async with asyncio.timeout(15), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
    ) as http:
        response = await http.post("/api/chat/continue", json={"conversation_id": cid})

    assert response.status_code == 200
    assert "event: error" in response.text
    assert client.calls[0]["continuation"] == PARTIAL
    assert _rows(db) == [
        ("user", Q1, "complete"),
        ("assistant", PARTIAL + " 늘어난 부분", "partial"),
    ]


@pytest.mark.asyncio
async def test_continue_sends_only_the_last_4096_chars():
    store, db = _store()
    client = _ContinueFinish()
    app = _app(client, store)
    long_partial = "앞" * 5000 + "끝부분"
    cid = await _seed_partial(store, text=long_partial)

    async with asyncio.timeout(15), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
    ) as http:
        response = await http.post("/api/chat/continue", json={"conversation_id": cid})

    assert response.status_code == 200
    sent = client.calls[0]["continuation"]
    assert len(sent) == 4096
    assert sent.endswith("끝부분")
    assert sent == long_partial[-4096:]
    assert _rows(db) == [
        ("user", Q1, "complete"),
        ("assistant", long_partial + CONTINUED, "complete"),
    ]


@pytest.mark.asyncio
async def test_continue_unavailable_when_store_cannot_mark_partial():
    store, db = _store()
    client = _ContinueFinish()
    app = _app(client, store)
    cid = await _seed_partial(store)

    async def legacy_append(user_id, conversation_id, user_text, assistant_text, project_id=None, *, product_scope):
        return conversation_id

    store.append_exchange = legacy_append

    async with asyncio.timeout(15), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
    ) as http:
        response = await http.post("/api/chat/continue", json={"conversation_id": cid})
        detail = await http.get(f"/api/conversations/{cid}")

    assert response.status_code == 409
    assert detail.status_code == 200
    assert detail.json()["conversation"]["messages"][-1] == {
        "role": "assistant", "content": PARTIAL, "status": "partial", "partial": True,
    }
    assert client.calls == []
    assert _rows(db) == [("user", Q1, "complete"), ("assistant", PARTIAL, "partial")]


def test_continuable_flag_follows_store_capability():
    detail = {"messages": [
        {"role": "user", "content": Q1, "status": "complete"},
        {"role": "assistant", "content": PARTIAL, "status": "partial"},
    ]}
    capable = annotate_failed_messages(detail, continuable=True)
    assert capable["messages"][1]["partial"] is True
    assert capable["messages"][1]["continuable"] is True

    plain = annotate_failed_messages({"messages": [
        {"role": "user", "content": Q1, "status": "complete"},
        {"role": "assistant", "content": PARTIAL, "status": "partial"},
    ]})
    assert "continuable" not in plain["messages"][1]


@pytest.mark.parametrize("messages", [
    [{"role": "user", "content": Q1}, {"role": "assistant", "content": PARTIAL, "status": "partial"},
     {"role": "user", "content": "다음 질문"}],
    [{"role": "assistant", "content": "이전 답"}, {"role": "assistant", "content": PARTIAL, "status": "partial"}],
    [{"role": "user", "content": " "}, {"role": "assistant", "content": PARTIAL, "status": "partial"}],
    [{"role": "user", "content": Q1}, {"role": "assistant", "content": " ", "status": "partial"}],
])
def test_continuable_requires_last_partial_after_nonempty_question(messages):
    annotated = annotate_failed_messages({"messages": messages}, continuable=True)
    partials = [m for m in annotated["messages"] if m.get("status") == "partial"]
    assert partials and all(m["partial"] is True and "continuable" not in m for m in partials)


def test_routing_continuation_bounds():
    routing = B14RoutingOptions(continuation="x" * 4096)
    assert routing.to_dict()["continuation"] == "x" * 4096
    assert B14RoutingOptions().to_dict() == {}
    with pytest.raises(ValueError):
        B14RoutingOptions(continuation="x" * 4097)
    with pytest.raises(ValueError):
        B14RoutingOptions(continuation="   ")

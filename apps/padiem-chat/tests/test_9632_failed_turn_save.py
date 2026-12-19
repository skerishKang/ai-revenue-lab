"""#9632 후속: 실패로 끝난 스트림 턴도 저장되고, 다시 시도 성공 시 교체된다.

* 멈춤(첫 답변 뒤 타임아웃)은 받은 부분 답으로, 늦음(첫 답변 전 타임아웃)은
  늦음 문구로, 모델 없음은 등급 기본 교체 문구로 저장된다 (#9591).
* 오류 프레임은 저장된 대화 ID를 실어 브라우저 재시도가 같은 대화에 닿는다.
* 같은 턴의 반복 실패는 중복 저장하지 않고, 재시도 성공은 실패 답변 자리를
  성공 답변으로 바꿔 질문이 두 번 남지 않는다.
* 공급사 원문은 프레임에도 저장 문구에도 나오지 않는다.
"""
from __future__ import annotations

import asyncio
import json
import sqlite3

import httpx
import pytest
from padiem_ai_core.b14_execution import B14RouteMetadata
from padiem_ai_core.b14_streaming import B14StreamEvent

from app import chat_routes as chat_routes_module
from app import conversation_routes as conversation_routes_module
from app.b14_client import ChatRuntimeError
from app.chat_failed_turn import (
    COPY_GENERIC,
    COPY_LATE,
    COPY_MODEL_GONE,
    COPY_STALLED,
    failure_copy_for,
)
from app.config import Settings
from app.d1_sqlite import SqliteD1
from app.history import D1HistoryStore
from app.main import create_app

USER_ID = "usr_" + "7" * 32
USER_TEXT = "실패 턴 저장 시험 질문"


@pytest.fixture(autouse=True)
def _signed_in(monkeypatch):
    monkeypatch.setattr(chat_routes_module, "auth_ready", lambda request: True)
    monkeypatch.setattr(chat_routes_module, "current_user_id", lambda request: USER_ID)
    monkeypatch.setattr(conversation_routes_module, "auth_ready", lambda request: True)
    monkeypatch.setattr(conversation_routes_module, "current_user_id", lambda request: USER_ID)


class _ScriptedClient:
    """호출마다 현재 script를 재생한다."""

    def __init__(self):
        self.script: list = []
        self.closed = False

    async def stream_text_auto(self, messages, *, skill=None, additional_system_context=None):
        try:
            for item in self.script:
                if isinstance(item, BaseException):
                    raise item
                yield item
        finally:
            self.closed = True


def _event(content: str | None = None, *, done: bool = False) -> B14StreamEvent:
    return B14StreamEvent(
        model="secret/free-model",
        delta_content=content,
        route=B14RouteMetadata(route_mode="auto"),
        done=done,
    )


def _store() -> D1HistoryStore:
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
    return D1HistoryStore(SqliteD1(db))


def _app(client: _ScriptedClient, store: D1HistoryStore):
    app = create_app(Settings(runtime_mode="mock"))
    app.state.b14_client = client
    app.state.history_store = store
    app.state.usage_gate_enforced = False
    return app


async def _post(app, payload: dict) -> httpx.Response:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
    ) as http:
        return await http.post("/api/chat/stream", json=payload)


async def _detail(app, conversation_id: str) -> dict:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
    ) as http:
        response = await http.get(f"/api/conversations/{conversation_id}")
    assert response.status_code == 200, response.text
    return response.json()["conversation"]


def _error_frame(response) -> dict:
    return json.loads(response.text.split("event: error\ndata: ", 1)[1].split("\n\n", 1)[0])


def _payload(**extra) -> dict:
    payload = {"messages": [{"role": "user", "content": USER_TEXT}]}
    payload.update(extra)
    return payload


def test_failure_copy_mapping():
    assert failure_copy_for("upstream_timeout", started=True) == ("upstream_timeout", COPY_STALLED, True)
    assert failure_copy_for("upstream_timeout", started=False) == ("upstream_timeout", COPY_LATE, True)
    assert failure_copy_for("empty_upstream_answer", started=False) == ("empty_upstream_answer", COPY_LATE, True)
    assert failure_copy_for("model_unavailable", started=False) == ("model_unavailable", COPY_MODEL_GONE, True)
    assert failure_copy_for("provider_server_error", started=True) == ("provider_server_error", COPY_GENERIC, False)


def test_stalled_turn_after_delta_is_saved_as_partial_with_conversation_id():
    client = _ScriptedClient()
    client.script = [
        _event("부분 답변"),
        ChatRuntimeError(504, "upstream_timeout", "provider-secret-detail"),
    ]
    app = _app(client, _store())
    response = asyncio.run(_post(app, _payload()))

    frame = _error_frame(response)
    assert frame["error"]["code"] == "upstream_timeout"
    assert frame["error"]["message"] == COPY_STALLED
    assert "provider-secret-detail" not in response.text
    conversation_id = frame.get("conversation_id")
    assert conversation_id

    detail = asyncio.run(_detail(app, conversation_id))
    assert detail["messages"] == [
        {"role": "user", "content": USER_TEXT},
        {"role": "assistant", "content": "부분 답변", "status": "partial", "partial": True, "continuable": True},
    ]


def test_late_and_model_gone_turns_are_saved_with_their_copies():
    store = _store()
    client = _ScriptedClient()
    app = _app(client, store)

    client.script = [ChatRuntimeError(504, "upstream_timeout", "provider-secret-detail")]
    late_frame = _error_frame(asyncio.run(_post(app, _payload())))
    assert late_frame["error"]["message"] == COPY_LATE
    late_detail = asyncio.run(_detail(app, late_frame["conversation_id"]))
    assert late_detail["messages"][1] == {
        "role": "assistant", "content": COPY_LATE, "status": "failed",
        "failed": True, "error_code": "response_late",
    }

    client.script = [ChatRuntimeError(502, "model_unavailable", "provider-secret-detail")]
    gone_frame = _error_frame(asyncio.run(_post(app, _payload())))
    assert gone_frame["error"]["code"] == "model_unavailable"
    assert gone_frame["error"]["message"] == COPY_MODEL_GONE
    gone_detail = asyncio.run(_detail(app, gone_frame["conversation_id"]))
    assert gone_detail["messages"][1] == {
        "role": "assistant", "content": COPY_MODEL_GONE, "status": "failed",
        "failed": True, "error_code": "model_unavailable",
    }
    assert "provider-secret-detail" not in gone_frame["error"]["message"]


def test_retry_success_replaces_failed_turn_without_duplicating_question():
    store = _store()
    client = _ScriptedClient()
    app = _app(client, store)

    client.script = [ChatRuntimeError(504, "upstream_timeout", "late")]
    failed = _error_frame(asyncio.run(_post(app, _payload())))
    conversation_id = failed["conversation_id"]

    client.script = [_event("정상 답변"), _event(done=True)]
    retried = asyncio.run(_post(app, _payload(conversation_id=conversation_id)))
    assert "event: done" in retried.text
    assert "정상 답변" in retried.text

    detail = asyncio.run(_detail(app, conversation_id))
    assert detail["messages"] == [
        {"role": "user", "content": USER_TEXT},
        {"role": "assistant", "content": "정상 답변"},
    ]


def test_repeated_failure_of_same_turn_is_not_duplicated():
    store = _store()
    client = _ScriptedClient()
    app = _app(client, store)

    client.script = [ChatRuntimeError(504, "upstream_timeout", "late")]
    first = _error_frame(asyncio.run(_post(app, _payload())))
    conversation_id = first["conversation_id"]
    second = _error_frame(asyncio.run(_post(app, _payload(conversation_id=conversation_id))))
    assert second.get("conversation_id") == conversation_id

    detail = asyncio.run(_detail(app, conversation_id))
    assert detail["messages"] == [
        {"role": "user", "content": USER_TEXT},
        {"role": "assistant", "content": COPY_LATE, "status": "failed",
         "failed": True, "error_code": "response_late"},
    ]

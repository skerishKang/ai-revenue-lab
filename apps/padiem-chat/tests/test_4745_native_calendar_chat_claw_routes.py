import asyncio
import json
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from contextlib import contextmanager
from starlette.testclient import TestClient

from app.app_factory import create_app
from app.calendar_store import InMemoryCalendarStore
from app import native_calendar_adapter as adapter
from _support.claw_general_routing import (
    _settings,
    _AuthStore,
    SESSION_COOKIE,
    SIGNED_IN_USER_ID,
    create_session_token,
    _make_adapter,
)


class _HistoryStore(_AuthStore):
    async def append_exchange(self, user_id, conversation_id, user_text, answer, product_scope=None):
        return "conv-4745"


@contextmanager
def client_factory():
    history = _HistoryStore()
    calendar = InMemoryCalendarStore()
    app = create_app(
        settings=_settings(),
        history_store=history,
        calendar_store=calendar,
        claw_p01_adapter=_make_adapter(),
    )
    app.state.usage_gate_enforced = False
    c = TestClient(app, base_url="https://chat.example.test")
    c.cookies.set(
        SESSION_COOKIE,
        create_session_token(_settings(), SIGNED_IN_USER_ID, canonical_session_id="session_test_a"),
        domain="chat.example.test",
        path="/",
    )
    with c:
        yield c


@pytest.fixture(autouse=True)
def _patch(monkeypatch):
    async def workspace(_request, uid):
        return "workspace-" + uid

    monkeypatch.setattr(adapter, "_require_owner", lambda request: SIGNED_IN_USER_ID)
    monkeypatch.setattr(adapter, "_resolve_memory_workspace", workspace)


async def _appointments(app):
    owner = SIGNED_IN_USER_ID
    store = app.state.calendar_store
    today = datetime.now(ZoneInfo("Asia/Seoul")).date()
    return await store.list_appointments(
        "workspace-" + owner,
        owner_id=owner,
        start_date=today - timedelta(days=1),
        end_date=today + timedelta(days=2),
        limit=100,
    )


def test_chat_native_create_json_calendar_store():
    with client_factory() as c:
        resp = c.post(
            "/api/chat",
            json={
                "messages": [{"role": "user", "content": "내일 오전 9시 회의 일정 등록해줘"}],
                "timezone": "Asia/Seoul",
            },
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert "native_calendar" in body or "일정을 등록" in str(body)
        # 기대값: 일정 작업 여부만 넘기고 내부 일정 자료는 노출하지 않는다.
        assert body["native_calendar"] is True


def test_chat_native_read_sse():
    with client_factory() as c:
        resp = c.post(
            "/api/chat/stream",
            json={"messages": [{"role": "user", "content": "이번 주 일정 보여줘"}], "timezone": "Asia/Seoul"},
        )
        assert resp.status_code == 200, resp.text
        assert "text/event-stream" in (resp.headers.get("content-type") or "")
        assert "event:" in resp.text
        frames = [json.loads(line.removeprefix("data: ")) for line in resp.text.splitlines()
                  if line.startswith("data: ")]
        (done,) = [frame for frame in frames if frame.get("done") is True]
        assert done["native_calendar"] is True


def test_duplicate_chat_create_replays_one():
    with client_factory() as c:
        payload = {
            "messages": [{"role": "user", "content": "내일 오전 9시 회의 일정 등록해줘"}],
            "timezone": "Asia/Seoul",
        }
        first = c.post("/api/chat", json=payload)
        second = c.post("/api/chat", json=payload)
        assert first.status_code == 200, first.text
        assert second.status_code == 200, second.text
        appointments = asyncio.run(_appointments(c.app))
        assert len(appointments) == 1, len(appointments)

def test_distinct_client_turn_ids_allow_distinct_identical_chat_creates():
    with client_factory() as c:
        base = {
            "messages": [{"role": "user", "content": "내일 오전 9시 회의 일정 등록해줘"}],
            "timezone": "Asia/Seoul",
        }
        first = c.post("/api/chat", json={**base, "calendar_turn_id": "test-turn-1"})
        retry = c.post("/api/chat", json={**base, "calendar_turn_id": "test-turn-1"})
        distinct = c.post("/api/chat", json={**base, "calendar_turn_id": "test-turn-2"})
        assert first.status_code == 200, first.text
        assert retry.status_code == 200, retry.text
        assert distinct.status_code == 200, distinct.text
        saved = asyncio.run(_appointments(c.app))
        assert len(saved) == 2, len(saved)

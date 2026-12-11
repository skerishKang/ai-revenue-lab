"""#9673: 중지 버튼으로 끊은 턴이 새로고침 뒤에도 남는지 (실제 브라우저·실서버).

운영 확인(12-11)에서 새 대화 첫 턴을 첫 글자 뒤 중지하면 부분 답은 화면에
떴지만 새로고침 뒤 대화가 목록에서 사라졌다. 이 시험은 취소 단추를 실제로
누르고, 새로고침한 뒤 대화를 다시 열어 질문·부분 답(status=partial)이
남았는지 확인한다. 두 번째 턴도 같은 흐름으로 본다.

저장소가 느린 경우(운영 D1처럼 왕복이 있는 저장소)도 같은 결과가 나와야 한다.
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("playwright.sync_api")
import uvicorn
from padiem_ai_core.b14_execution import B14RouteMetadata
from padiem_ai_core.b14_streaming import B14StreamEvent
from playwright.sync_api import sync_playwright

from app import chat_routes as chat_routes_module
from app import conversation_routes as conversation_routes_module
from app.config import Settings
from app.d1_sqlite import SqliteD1
from app.history import D1HistoryStore
from app.main import create_app

USER_ID = "usr_" + "8" * 32
Q1 = "부분 저장 시험 첫 질문"
Q2 = "부분 저장 시험 둘째 질문"
SIGNED_IN = {"ok": True, "ready": True, "authenticated": True,
             "user": {"name": "홍대표", "email": "rep@example.com"},
             "history_ready": True, "project_files_ready": True,
             "shared_login_enabled": True, "shared_session_present": True}
HOLD = object()
MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"


def _event(content=None, *, done=False):
    return B14StreamEvent(
        model="test-model", delta_content=content,
        route=B14RouteMetadata(route_mode="auto"), done=done,
    )


class ScriptedProvider:
    """계획한 조각을 내보내고 HOLD에서는 시험이 풀어 줄 때까지 멈춘다."""

    def __init__(self):
        self.plan = []
        self.loop = None
        self.gate = None
        self.reached = 0
        self.closed = False

    async def stream_text_auto(self, messages, *, skill=None, additional_system_context=None):
        self.loop = asyncio.get_running_loop()
        self.gate = asyncio.Event()
        try:
            for item in list(self.plan):
                if item is HOLD:
                    self.reached += 1
                    self.gate.clear()
                    await self.gate.wait()
                elif isinstance(item, BaseException):
                    raise item
                else:
                    yield _event(item)
            yield _event(done=True)
        finally:
            self.closed = True

    def release(self):
        self.loop.call_soon_threadsafe(self.gate.set)


class SlowStore(D1HistoryStore):
    """운영 저장소처럼 문장마다 왕복 지연을 주는 대역."""

    async def _first(self, sql, *values):
        await asyncio.sleep(0.08)
        return await super()._first(sql, *values)

    async def _run(self, sql, *values):
        await asyncio.sleep(0.08)
        return await super()._run(sql, *values)

    async def _put_full_message(self, *args, **kwargs):
        await asyncio.sleep(0.08)
        return await super()._put_full_message(*args, **kwargs)

    async def _history_message_limit(self, *args, **kwargs):
        await asyncio.sleep(0.08)
        return await super()._history_message_limit(*args, **kwargs)


class ContinuousProvider:
    """조각을 계속 흘려 답이 끝나기 전에 취소하는 모양."""

    def __init__(self, chunks=400):
        self.chunks = chunks
        self.closed = False

    async def stream_text_auto(self, messages, *, skill=None, additional_system_context=None):
        try:
            for i in range(self.chunks):
                yield _event(f"조각{i} ")
                await asyncio.sleep(0.01)
            yield _event(done=True)
        finally:
            self.closed = True


def _migrated_db():
    db = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
    db.row_factory = sqlite3.Row
    for path in sorted(MIGRATIONS.glob("*.sql")):
        db.executescript(path.read_text(encoding="utf-8"))
    db.execute("PRAGMA foreign_keys=OFF")
    return db


@pytest.fixture
def live(monkeypatch):
    for module in (chat_routes_module, conversation_routes_module):
        monkeypatch.setattr(module, "auth_ready", lambda request: True)
        monkeypatch.setattr(module, "current_user_id", lambda request: USER_ID)
    db = _migrated_db()
    provider = ScriptedProvider()
    app = create_app(Settings(runtime_mode="mock"))
    app.state.b14_client = provider
    store = D1HistoryStore(SqliteD1(db))
    app.state.history_store = store
    app.state.usage_gate_enforced = False
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while not server.started:
        assert time.monotonic() < deadline, "app server did not start"
        time.sleep(0.05)
    port = server.servers[0].sockets[0].getsockname()[1]
    try:
        yield SimpleNamespace(provider=provider, db=db, base=f"http://127.0.0.1:{port}", app=app)
    finally:
        server.should_exit = True
        thread.join(timeout=15)


def _route(route):
    path = route.request.url.split("?")[0]
    if path.endswith("/api/auth/status"):
        route.fulfill(status=200, content_type="application/json", body=json.dumps(SIGNED_IN))
    elif "/api/projects" in path:
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps({"ok": True, "projects": [], "has_more": False}))
    else:
        route.continue_()


class Session:
    def __init__(self, live):
        self.live = live
        self._playwright = sync_playwright().start()
        self.browser = self._playwright.chromium.launch()
        self.context = self.browser.new_context(viewport={"width": 1440, "height": 950})
        self.context.route("**/*", _route)
        self.page = self.context.new_page()
        self.errors = []
        self.page.on("pageerror", lambda err: self.errors.append(str(err)))

    def open(self):
        self.page.goto(self.live.base + "/")
        self.page.wait_for_selector("#messageInput")
        self.page.wait_for_timeout(1200)
        self.page.evaluate("async () => { await window.PadiemTierSelection?.ready?.(); }")

    def send(self, text):
        self.page.locator("#messageInput").fill(text)
        self.page.locator("#sendButton").click()

    def wait_reached(self, count, timeout=15.0):
        deadline = time.monotonic() + timeout
        while self.live.provider.reached < count:
            assert time.monotonic() < deadline, f"provider never reached hold #{count}"
            self.page.wait_for_timeout(50)

    def text(self):
        return self.page.locator("#messageList").inner_text()

    def wait_for_text(self, needle, timeout=15000):
        self.page.wait_for_function(
            "(needle) => (document.getElementById('messageList')?.innerText || '').includes(needle)",
            arg=needle, timeout=timeout,
        )

    def stop_stream(self):
        self.page.wait_for_selector("#cancelStreamButton:not([hidden])", timeout=15000)
        self.page.locator("#cancelStreamButton").click()
        self.page.wait_for_function(
            "() => (document.getElementById('messageList')?.innerText || '').includes('취소했습니다')",
            timeout=15000,
        )

    def reopen_after_reload(self, title_fragment):
        self.page.reload()
        self.page.wait_for_selector("#messageInput")
        self.page.wait_for_timeout(1500)
        self.page.evaluate(
            """(frag) => {
              const b = [...document.querySelectorAll('button')].find(
                (x) => (x.innerText || '').includes(frag));
              if (b) b.click();
            }""",
            title_fragment,
        )
        self.page.wait_for_timeout(1500)

    def close(self):
        self.browser.close()
        self._playwright.stop()


@pytest.fixture
def session(live):
    opened = Session(live)
    try:
        yield opened
    finally:
        opened.close()
    assert not opened.errors, opened.errors


def _rows(db):
    return [
        (row["role"], row["content"], row["status"])
        for row in db.execute(
            "SELECT role, content, status FROM messages ORDER BY sequence_number"
        )
    ]


def test_first_turn_stop_survives_reload(live, session):
    live.provider.plan = ["부분 답 첫 조각", HOLD]
    session.open()
    session.send(Q1)
    session.wait_for_text("부분 답 첫 조각")
    session.wait_reached(1)

    session.stop_stream()
    session.reopen_after_reload(Q1)

    assert "부분 답 첫 조각" in session.text()
    assert _rows(live.db) == [
        ("user", Q1, "complete"),
        ("assistant", "부분 답 첫 조각", "partial"),
    ]


def test_second_turn_stop_survives_reload(live, session):
    live.provider.plan = ["첫 완성 답"]
    session.open()
    session.send(Q1)
    session.wait_for_text("첫 완성 답")
    session.page.wait_for_selector('.assistant-message[data-lifecycle="completed"]', timeout=15000)

    live.provider.plan = ["둘째 부분 답", HOLD]
    session.send(Q2)
    session.wait_for_text("둘째 부분 답")
    session.wait_reached(1)

    session.stop_stream()
    session.reopen_after_reload(Q1)

    assert "첫 완성 답" in session.text()
    assert "둘째 부분 답" in session.text()
    assert _rows(live.db) == [
        ("user", Q1, "complete"),
        ("assistant", "첫 완성 답", "complete"),
        ("user", Q2, "complete"),
        ("assistant", "둘째 부분 답", "partial"),
    ]


def test_first_turn_stop_survives_reload_with_slow_store(live, session):
    live.app.state.history_store = SlowStore(SqliteD1(live.db))
    live.provider.plan = ["느린 저장 부분 답", HOLD]
    session.open()
    session.send(Q1)
    session.wait_for_text("느린 저장 부분 답")
    session.wait_reached(1)

    session.stop_stream()
    session.reopen_after_reload(Q1)

    assert "느린 저장 부분 답" in session.text()
    assert _rows(live.db) == [
        ("user", Q1, "complete"),
        ("assistant", "느린 저장 부분 답", "partial"),
    ]


def test_continuous_stream_stop_survives_reload_with_slow_store(live, session):
    live.app.state.history_store = SlowStore(SqliteD1(live.db))
    live.app.state.b14_client = ContinuousProvider()
    session.open()
    session.send(Q1)
    session.wait_for_text("조각3")
    session.stop_stream()

    deadline = time.monotonic() + 15
    rows = []
    while time.monotonic() < deadline:
        rows = _rows(live.db)
        if len(rows) >= 2 and rows[1][2] == "partial":
            break
        time.sleep(0.1)
    assert rows[0] == ("user", Q1, "complete")
    assert len(rows) == 2
    assert rows[1][0] == "assistant" and rows[1][2] == "partial"
    assert rows[1][1].startswith("조각0 ")

    session.reopen_after_reload(Q1)
    assert "조각0" in session.text()

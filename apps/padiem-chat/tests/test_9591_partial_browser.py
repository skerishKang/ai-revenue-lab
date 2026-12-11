"""#9591 1단계 (실제 브라우저): 부분 답이 저장되고 다시 열면 그대로 보인다.

실제 앱 서버(uvicorn)가 화면과 스트림을 내주고 공급자만 대역으로 바꿉니다.

* 답을 받는 도중 브라우저를 닫으면 받은 부분 답이 상태 partial로 저장된다.
* 다시 열면 받은 내용이 보이고 "답이 중간에 끊겼어요" 줄과 다시 받기 단추가 붙는다.
* 다시 받기를 누르면 기존 재생성 경로로 새 답이 오고 부분 답 행을 대체한다.
* 받은 글자가 하나도 없으면 부분 답이 아니라 실패 턴으로 보인다.
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

import uvicorn
from padiem_ai_core.b14_execution import B14RouteMetadata
from padiem_ai_core.b14_streaming import B14StreamEvent

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:
    sync_playwright = None

pytestmark = pytest.mark.skipif(sync_playwright is None, reason="Playwright not installed")

from app import chat_routes as chat_routes_module
from app import conversation_routes as conversation_routes_module
from app.config import Settings
from app.d1_sqlite import SqliteD1
from app.history import D1HistoryStore
from app.main import create_app

USER_ID = "usr_" + "7" * 32
USER_TEXT = "표가 들어가는 긴 답 질문입니다"
PARTIAL_TEXT = "표의 첫 줄입니다"
FULL_TEXT = "새 완성 답"
INTERRUPTED_COPY = "답변을 끝까지 받지 못했습니다. 다시 시도해 주세요."
PARTIAL_NOTICE = "답이 중간에 끊겼어요"
SIGNED_IN = {"ok": True, "ready": True, "authenticated": True,
             "user": {"name": "검증 사용자", "email": "verify@example.com"},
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
    """공급자 계획의 순서대로 내보내고, HOLD에서 시험이 재개할 때까지 멈춘다."""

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


@pytest.fixture
def live(monkeypatch):
    for module in (chat_routes_module, conversation_routes_module):
        monkeypatch.setattr(module, "auth_ready", lambda request: True)
        monkeypatch.setattr(module, "current_user_id", lambda request: USER_ID)
    db = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
    db.row_factory = sqlite3.Row
    for path in sorted(MIGRATIONS.glob("*.sql")):
        db.executescript(path.read_text(encoding="utf-8"))
    db.execute("PRAGMA foreign_keys=OFF")
    provider = ScriptedProvider()
    app = create_app(Settings(runtime_mode="mock"))
    app.state.b14_client = provider
    app.state.history_store = D1HistoryStore(SqliteD1(db))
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
        yield SimpleNamespace(provider=provider, db=db, base=f"http://127.0.0.1:{port}")
    finally:
        server.should_exit = True
        thread.join(timeout=15)


def _route(route):
    """로그인 상태와 프로젝트 목록만 대신하고, 대화 목록·상세와 스트림은 실제 서버로 보낸다."""
    path = route.request.url.split("?")[0]
    if path.endswith("/api/auth/status"):
        route.fulfill(status=200, content_type="application/json", body=json.dumps(SIGNED_IN))
    elif path.endswith("/api/chat/stream"):
        route.continue_()
    elif "/api/projects" in path:
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps({"ok": True, "projects": [], "has_more": False}))
    elif path.endswith("/api/conversations") or "/api/conversations/" in path:
        route.continue_()
    elif "/api/" in path:
        route.fulfill(status=200, content_type="application/json", body=json.dumps({"ok": True}))
    else:
        route.continue_()


class Session:
    def __init__(self, live, theme, width):
        self.live = live
        self.theme = theme
        self.width = width
        self.errors = []
        self._playwright = sync_playwright().start()
        self.browser = self._playwright.chromium.launch()
        self._new_page()

    def _new_page(self):
        self.context = self.browser.new_context(viewport={"width": self.width, "height": 844})
        self.context.add_init_script(
            "try { window.localStorage.setItem('padiem.chat.sidebar.historyExpanded', '1'); } catch (e) {}"
        )
        self.context.route("**/*", _route)
        self.page = self.context.new_page()
        self.page.on("pageerror", lambda err: self.errors.append(str(err)))

    def open_and_send(self, text=USER_TEXT):
        self.page.goto(f"{self.live.base}/?theme={self.theme}")
        self.page.wait_for_selector("#messageInput")
        self.page.wait_for_timeout(1200)
        self.page.evaluate("async () => { await window.PadiemTierSelection?.ready?.(); }")
        self.page.locator("#messageInput").fill(text)
        self.page.locator("#sendButton").click()

    def reopen_first_conversation(self, *, reload=False):
        if reload:
            self.page.reload()
        else:
            self._new_page()
            self.page.goto(f"{self.live.base}/?theme={self.theme}")
        self.page.wait_for_selector("#messageInput")
        self.page.wait_for_selector("#historyList .recent-item.history-item", state="attached", timeout=15000)
        self.page.evaluate("""() => {
          document.getElementById("historyList")
            .querySelector(".recent-item.history-item")?.click();
        }""")
        self.page.wait_for_selector(".assistant-message", timeout=15000)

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

    def wait_completed(self, timeout=15000):
        self.page.wait_for_selector('.assistant-message[data-lifecycle="completed"]', timeout=timeout)

    def close(self):
        self.browser.close()
        self._playwright.stop()


@pytest.fixture
def session(live, request):
    opened = Session(live, *getattr(request, "param", ("light", 1440)))
    try:
        yield opened
    finally:
        opened.close()
    assert not opened.errors, opened.errors


def _wait_rows(live, count=2, timeout=15.0, last_status=None):
    deadline = time.monotonic() + timeout
    rows = []
    while time.monotonic() < deadline:
        rows = [
            (row["role"], row["content"], row["status"])
            for row in live.db.execute(
                "SELECT role, content, status FROM messages ORDER BY sequence_number")
        ]
        if len(rows) >= count and (last_status is None or rows[-1][2] == last_status):
            break
        time.sleep(0.1)
    return rows


@pytest.mark.parametrize("session", [
    ("light", 390), ("light", 1440), ("padiem-glass", 390), ("padiem-glass", 1440),
], indirect=True)
def test_reopened_partial_shows_received_text_and_retry_replaces_it(live, session):
    live.provider.plan = ["표의 ", "첫 줄입니다", HOLD]
    session.open_and_send()
    session.wait_for_text(PARTIAL_TEXT)
    session.wait_reached(1)

    session.page.locator("#cancelStreamButton").click(timeout=15000)

    rows = _wait_rows(live, last_status="partial")
    assert rows == [("user", USER_TEXT, "complete"), ("assistant", PARTIAL_TEXT, "partial")]

    live.provider.plan = [FULL_TEXT]
    session.reopen_first_conversation(reload=True)
    expect(session.page.locator("html")).to_have_attribute("data-theme", session.theme)
    session.wait_for_text(PARTIAL_TEXT)
    article = session.page.locator(".assistant-message")
    expect(article.get_by_role("status", name="", exact=True).filter(has_text=PARTIAL_NOTICE)).to_be_visible()
    article.get_by_role("button", name="다시 시도", exact=True).click(timeout=5000)

    session.wait_for_text(FULL_TEXT)
    session.wait_completed()
    expect(session.page.get_by_text(PARTIAL_TEXT, exact=True)).to_have_count(0)
    rows = _wait_rows(live)
    assert rows == [("user", USER_TEXT, "complete"), ("assistant", FULL_TEXT, "complete")]


def test_reopened_turn_without_any_text_is_failed_not_partial(live, session):
    live.provider.plan = [HOLD]
    session.open_and_send()
    session.wait_reached(1)

    session.context.close()

    rows = _wait_rows(live, last_status="failed")
    assert rows == [("user", USER_TEXT, "complete"), ("assistant", INTERRUPTED_COPY, "failed")]

    session.reopen_first_conversation()
    session.wait_for_text(INTERRUPTED_COPY)
    assert PARTIAL_NOTICE not in session.text()
    session.page.wait_for_selector(".assistant-message .retry-button", timeout=15000)

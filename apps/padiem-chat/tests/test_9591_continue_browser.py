"""#9591 2단계 (실제 브라우저): 끊긴 턴을 이어서 받고 완성으로 남긴다.

실제 앱 서버(uvicorn)가 화면과 스트림을 내주고 공급자만 대역으로 바꿉니다.

* 답을 받는 도중 끊기면 부분 답이 저장되고 다시 열면 이어서 받기 단추가 보인다.
* 이어서 받기를 누르면 일부 답 뒤에 이어 쓴 글이 붙고 한 턴이 완성된다.
* 새로고침 뒤에도 이어 붙은 완성 답이 그대로 보인다.
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import time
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

from app import chat_continue_routes as chat_continue_routes_module
from app import chat_routes as chat_routes_module
from app import conversation_routes as conversation_routes_module
from app.config import Settings
from app.d1_sqlite import SqliteD1
from app.history import D1HistoryStore
from app.main import create_app

USER_ID = "usr_" + "6" * 32
USER_TEXT = "표가 들어가는 긴 답 질문입니다"
PARTIAL_TEXT = "### 표 제목\n\n표의 첫 줄입니다"
CONTINUED_TEXT = "\n\n이어 쓴 문단입니다"
PARTIAL_NOTICE = "답이 중간에 끊겼어요"
STOPPED_NOTICE = "멈췄어요 · 이어서 받기"
CONTINUE_LABEL = "이어서 받기"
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
        self.continuations = []

    async def stream_text_auto(self, messages, *, skill=None, additional_system_context=None, continuation=None, **kwargs):
        self.continuations.append(continuation)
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
    for module in (chat_routes_module, chat_continue_routes_module, conversation_routes_module):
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
    elif path.endswith("/api/chat/stream") or path.endswith("/api/chat/continue"):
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
def test_continue_button_finishes_partial_and_survives_reload(live, session):
    live.provider.plan = ["### 표 제목\n\n표의 ", "첫 줄입니다", HOLD]
    session.open_and_send()
    session.wait_for_text("표의 첫 줄입니다")
    session.wait_reached(1)

    session.page.locator("#cancelStreamButton").click(timeout=15000)
    stopped_article = session.page.locator(".assistant-message")
    expect(stopped_article.locator(".partial-answer-notice")).to_have_text(STOPPED_NOTICE)
    assert stopped_article.locator(".error-box").count() == 0
    assert stopped_article.locator(".rich-response-heading").inner_text() == "표 제목"
    assert "표의 첫 줄입니다" in stopped_article.locator(".rich-response-paragraph").first.inner_text()

    rows = _wait_rows(live, last_status="partial")
    assert rows == [("user", USER_TEXT, "complete"), ("assistant", PARTIAL_TEXT, "partial")]

    live.provider.plan = [CONTINUED_TEXT]
    live.provider.continuations.clear()
    session.reopen_first_conversation(reload=True)
    expect(session.page.locator("html")).to_have_attribute("data-theme", session.theme)
    session.wait_for_text("표의 첫 줄입니다")
    article = session.page.locator(".assistant-message")
    assert article.locator(".rich-response-heading").inner_text() == "표 제목"
    assert "표의 첫 줄입니다" in article.locator(".rich-response-paragraph").first.inner_text()
    expect(article.get_by_role("status", name="", exact=True).filter(has_text=PARTIAL_NOTICE)).to_be_visible()
    article.get_by_role("button", name=CONTINUE_LABEL, exact=True).click(timeout=5000)

    session.wait_for_text("이어 쓴 문단입니다")
    expect(article.get_by_role("status", name="", exact=True).filter(has_text=PARTIAL_NOTICE)).to_have_count(0)
    expect(article.get_by_role("button", name=CONTINUE_LABEL, exact=True)).to_have_count(0)
    assert article.locator(".error-box").count() == 0
    assert "다시 시도 중…" not in session.text()
    assert article.locator(".rich-response-paragraph").count() == 2
    assert "이어 쓴 문단입니다" in article.locator(".rich-response-paragraph").nth(1).inner_text()
    assert live.provider.continuations == [PARTIAL_TEXT]
    rows = _wait_rows(live, last_status="complete")
    assert rows == [
        ("user", USER_TEXT, "complete"),
        ("assistant", PARTIAL_TEXT + CONTINUED_TEXT, "complete"),
    ]

    session.reopen_first_conversation(reload=True)
    session.wait_for_text("이어 쓴 문단입니다")
    assert session.page.locator(".assistant-message .rich-response-heading").inner_text() == "표 제목"
    assert PARTIAL_NOTICE not in session.text()
    assert live.provider.continuations == [PARTIAL_TEXT]


def test_continue_failure_restores_button_and_shows_reason(live, session):
    live.provider.plan = ["### 표 제목\n\n표의 ", "첫 줄입니다", HOLD]
    session.open_and_send()
    session.wait_for_text("표의 첫 줄입니다")
    session.wait_reached(1)
    session.page.locator("#cancelStreamButton").click(timeout=15000)
    rows = _wait_rows(live, last_status="partial")
    assert rows == [("user", USER_TEXT, "complete"), ("assistant", PARTIAL_TEXT, "partial")]

    live.provider.plan = [CONTINUED_TEXT, RuntimeError("upstream boom")]
    live.provider.continuations.clear()
    session.reopen_first_conversation(reload=True)
    session.wait_for_text("표의 첫 줄입니다")
    article = session.page.locator(".assistant-message")
    button = article.get_by_role("button", name=CONTINUE_LABEL, exact=True)
    button.click(timeout=5000)

    expect(article.locator(".partial-answer-error")).to_be_visible()
    expect(article.locator(".partial-answer-error")).to_contain_text("요청을 처리하지 못했습니다")
    expect(button).to_be_enabled()
    expect(button).to_have_text(CONTINUE_LABEL)
    assert "다시 시도 중…" not in session.text()
    rows = _wait_rows(live, count=2, last_status="partial")
    assert rows == [
        ("user", USER_TEXT, "complete"),
        ("assistant", PARTIAL_TEXT + CONTINUED_TEXT, "partial"),
    ]

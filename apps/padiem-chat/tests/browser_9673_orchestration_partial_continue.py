"""#9673 후속: 채팅 스트림 길에서 중지한 턴이 이어받기로 완성되는지 (실제 브라우저·실서버).

Chat 화면은 /api/chat/stream(SSE)으로 답을 받는다. 답을 받다 중지하면
부분 답이 대화에 저장되고(status=partial), 새로고침해 다시 열면 "이어서 받기"
단추가 보이며, 누르면 이어 받아 완성본이 되고, 새로고침 뒤에도 완성본이 남는다.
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

import uvicorn
from padiem_ai_core.b14_execution import B14RouteMetadata
from padiem_ai_core.b14_streaming import B14StreamEvent

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

pytestmark = pytest.mark.skipif(sync_playwright is None, reason="Playwright not installed")

from app import chat_continue_routes as chat_continue_routes_module
from app import chat_routes as chat_routes_module
from app import conversation_routes as conversation_routes_module
from app import orchestration_routes as orchestration_routes_module
from app.config import Settings
from app.d1_sqlite import SqliteD1
from app.history import D1HistoryStore
from app.main import create_app

USER_ID = "usr_" + "8" * 32
QUESTION = "긴 답 이어받기 시험 질문"
PARTIAL = "### 부분 제목\n\n부분 답 첫 조각입니다"
CONTINUED = "\n\n이어지는 문단입니다"
SIGNED_IN = {"ok": True, "ready": True, "authenticated": True,
             "user": {"name": "홍대표", "email": "rep@example.com"},
             "history_ready": True, "project_files_ready": True,
             "shared_login_enabled": True, "shared_session_present": True}
MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"


def _event(content=None, *, done=False):
    return B14StreamEvent(
        model="test-model", delta_content=content,
        route=B14RouteMetadata(route_mode="auto"), done=done,
    )


class OrchBridge:
    """orchestration NDJSON용 가짜 브리지: 첫 조각 뒤 시험이 풀 때까지 멈춘다."""

    def __init__(self):
        self.loop = None
        self.gate = None
        self.reached = 0
        self.closed = False

    async def start_stream(self, **kwargs):
        self.loop = asyncio.get_running_loop()
        self.gate = asyncio.Event()
        try:
            yield {"text_delta": {"delta": PARTIAL}}
            self.reached += 1
            await self.gate.wait()
            yield {"result": SimpleNamespace(
                answer=PARTIAL + " 완성",
                conversation_id=kwargs.get("conversation_id"),
                orchestration={"status": "completed"},
                decision_status="completed",
                user_text=kwargs.get("user_text") or QUESTION,
            )}
        finally:
            self.closed = True

    async def start(self, **kwargs):
        raise AssertionError("buffered fallback must not run in this test")


class ContinueProvider:
    """채팅 스트림 가짜 클라이언트: 첫 조각 뒤 멈추고, 이어받기는 나머지를 보낸다."""

    def __init__(self):
        self.loop = None
        self.gate = None
        self.reached = 0
        self.closed = False

    async def stream_text_auto(self, messages, *, skill=None,
                               additional_system_context=None, continuation=None,
                               **kwargs):
        if continuation is not None:
            yield _event(CONTINUED)
            yield _event(done=True)
            return
        self.loop = asyncio.get_running_loop()
        self.gate = asyncio.Event()
        try:
            yield _event(PARTIAL)
            self.reached += 1
            await self.gate.wait()
            yield _event(CONTINUED)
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
    for module in (chat_routes_module, conversation_routes_module,
                   chat_continue_routes_module, orchestration_routes_module):
        monkeypatch.setattr(module, "auth_ready", lambda request: True)
        monkeypatch.setattr(module, "current_user_id", lambda request: USER_ID)
    db = _migrated_db()
    bridge = OrchBridge()
    monkeypatch.setattr(orchestration_routes_module, "_bridge", lambda request: bridge)
    app = create_app(Settings(runtime_mode="mock"))
    orchestration_routes_module.install_orchestration_routes(
        app, bridge, stream_enabled=True)
    provider = ContinueProvider()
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
        yield SimpleNamespace(bridge=provider, db=db, base=f"http://127.0.0.1:{port}")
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


@pytest.fixture
def page(live):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context(viewport={"width": 1440, "height": 950})
        context.route("**/*", _route)
        opened = context.new_page()
        errors: list[str] = []
        opened.on("pageerror", lambda err: errors.append(str(err)))
        try:
            yield opened
        finally:
            browser.close()
        assert not errors, errors


def _rows(db):
    return [
        (row["role"], row["content"], row["status"])
        for row in db.execute(
            "SELECT role, content, status FROM messages ORDER BY sequence_number"
        )
    ]


def test_orchestration_stop_then_continue_completes_and_survives_reload(live, page):
    page.goto(live.base + "/")
    page.wait_for_selector("#messageInput")
    page.wait_for_timeout(1200)
    page.evaluate("async () => { await window.PadiemTierSelection?.ready?.(); }")
    page.locator("#messageInput").fill(QUESTION)
    page.locator("#sendButton").click()
    page.wait_for_function(
        "(needle) => (document.getElementById('messageList')?.innerText || '').includes(needle)",
        arg="부분 답 첫 조각입니다", timeout=20000,
    )
    deadline = time.monotonic() + 15
    while live.bridge.reached < 1:
        assert time.monotonic() < deadline, "chat stream never reached hold"
        page.wait_for_timeout(50)

    page.wait_for_selector("#cancelStreamButton:not([hidden])", timeout=15000)
    page.locator("#cancelStreamButton").click()
    page.wait_for_function(
        "() => (document.getElementById('messageList')?.innerText || '').includes('멈췄어요')",
        timeout=15000,
    )
    stopped = page.locator(".assistant-message")
    assert stopped.locator(".error-box").count() == 0
    assert stopped.locator(".rich-response-heading").inner_text() == "부분 제목"
    assert "부분 답 첫 조각입니다" in stopped.locator(".rich-response-paragraph").first.inner_text()

    # 새로고침해 다시 열면 부분 답이 저장돼 있고 이어서 받기 단추가 보인다.
    page.reload()
    page.wait_for_selector("#messageInput")
    page.wait_for_timeout(1500)
    page.evaluate(
        """(frag) => {
          const b = [...document.querySelectorAll('button')].find(
            (x) => (x.innerText || '').includes(frag));
          if (b) b.click();
        }""",
        QUESTION,
    )
    page.wait_for_function(
        "(needle) => (document.getElementById('messageList')?.innerText || '').includes(needle)",
        arg="부분 답 첫 조각입니다", timeout=20000,
    )
    stored_article = page.locator(".assistant-message")
    assert stored_article.locator(".rich-response-heading").inner_text() == "부분 제목"
    assert "부분 답 첫 조각입니다" in stored_article.locator(".rich-response-paragraph").first.inner_text()
    page.wait_for_selector(
        "button.continue-button:has-text('이어서 받기')", timeout=20000)
    assert _rows(live.db) == [
        ("user", QUESTION, "complete"),
        ("assistant", PARTIAL, "partial"),
    ]

    # 이어서 받으면 완성본이 되고, 새로고침 뒤에도 완성본이 남는다.
    page.locator("button.continue-button:has-text('이어서 받기')").click()
    page.wait_for_function(
        "(needle) => (document.getElementById('messageList')?.innerText || '').includes(needle)",
        arg="이어지는 문단입니다", timeout=20000,
    )
    assert page.locator(".partial-answer-notice").count() == 0
    assert page.locator(".assistant-message .error-box").count() == 0
    assert "다시 시도 중…" not in page.locator("#messageList").inner_text()
    assert page.locator(".rich-response-heading").inner_text() == "부분 제목"
    assert page.locator(".rich-response-paragraph").count() == 2
    assert "이어지는 문단입니다" in page.locator(".rich-response-paragraph").nth(1).inner_text()
    page.reload()
    page.wait_for_selector("#messageInput")
    page.wait_for_timeout(1500)
    page.evaluate(
        """(frag) => {
          const b = [...document.querySelectorAll('button')].find(
            (x) => (x.innerText || '').includes(frag));
          if (b) b.click();
        }""",
        QUESTION,
    )
    page.wait_for_function(
        "(needle) => (document.getElementById('messageList')?.innerText || '').includes(needle)",
        arg="이어지는 문단입니다", timeout=20000,
    )
    assert page.locator(".rich-response-heading").inner_text() == "부분 제목"
    assert _rows(live.db) == [
        ("user", QUESTION, "complete"),
        ("assistant", PARTIAL + CONTINUED, "complete"),
    ]

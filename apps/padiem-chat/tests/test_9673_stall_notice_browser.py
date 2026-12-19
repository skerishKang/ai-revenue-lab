"""#9673 1단계 (실제 브라우저): 멈춤 안내가 화면에 뜨고, 끊긴 턴이 저장소에 남는다.

실제 앱 서버(uvicorn)가 화면과 /api/chat/stream 을 한 출처로 내주고, 공급자 쪽만
계획한 조각을 내보내다 멈추는 대역으로 바꾼다. Chromium 이 그 화면을 열어:

* 첫 글자 뒤 새 글자가 15초 오지 않으면 "답이 잠시 멈춘 것 같아요" 줄이 화면에 뜬다.
* 다음 글자가 오면 그 줄이 사라지고, 끝·오류에서도 남지 않는다.
* 아주 긴 침묵도 끊지 않고 기다린다(오류 카드가 뜨지 않는다).
* 첫 글자 전의 기존 15초 지연 문구는 그대로다.
* 답을 받는 도중 브라우저가 떠나면 질문과 실패 표시가 저장소에 남고, 다시 열면
  실패한 턴으로 보인다.

시간은 Playwright 의 page.clock 으로 흘린다(고정 대기 없음).
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import time
import urllib.request
from datetime import datetime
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

USER_ID = "usr_" + "5" * 32
USER_TEXT = "멈춤 안내 시험 질문"
STALL_NOTICE = "답이 잠시 멈춘 것 같아요"
DELAY_NOTICE = "응답이 평소보다 오래 걸리고 있어요"
INTERRUPTED_COPY = "답변을 끝까지 받지 못했습니다. 다시 시도해 주세요."
SIGNED_IN = {"ok": True, "ready": True, "authenticated": True,
             "user": {"name": "홍대표", "email": "rep@example.com"},
             "history_ready": True, "project_files_ready": True,
             "shared_login_enabled": True, "shared_session_present": True}
HOLD = object()


def _event(content=None, *, done=False):
    return B14StreamEvent(
        model="test-model", delta_content=content,
        route=B14RouteMetadata(route_mode="auto"), done=done,
    )


class ScriptedProvider:
    """공급자 대역: 계획한 조각을 내보내고, HOLD 에서는 시험이 풀어 줄 때까지 멈춘다."""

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


@pytest.fixture
def live(monkeypatch):
    for module in (chat_routes_module, conversation_routes_module):
        monkeypatch.setattr(module, "auth_ready", lambda request: True)
        monkeypatch.setattr(module, "current_user_id", lambda request: USER_ID)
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
    """로그인 상태와 목록 응답만 대신하고, 화면 파일과 /api/chat/stream 은 실제 서버로 보낸다."""
    path = route.request.url.split("?")[0]
    if path.endswith("/api/auth/status"):
        route.fulfill(status=200, content_type="application/json", body=json.dumps(SIGNED_IN))
    elif path.endswith("/api/chat/stream"):
        route.continue_()
    elif "/api/projects" in path:
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps({"ok": True, "projects": [], "has_more": False}))
    elif path.endswith("/api/conversations"):
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps({"ok": True, "conversations": [], "has_more": False}))
    elif "/api/" in path:
        route.fulfill(status=200, content_type="application/json", body=json.dumps({"ok": True}))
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

    def open_and_send(self, text=USER_TEXT):
        self.page.goto(self.live.base + "/")
        self.page.wait_for_selector("#messageInput")
        self.page.wait_for_timeout(1200)
        self.page.evaluate("async () => { await window.PadiemTierSelection?.ready?.(); }")
        # 이제부터 화면의 시간은 시험이 흘린다: 멈춰 두고 run_for 로만 간다.
        self.page.clock.install(time=datetime(2026, 12, 10, 12, 0, 0))
        self.page.clock.pause_at(datetime(2026, 12, 10, 12, 0, 5))
        self.page.locator("#messageInput").fill(text)
        self.page.locator("#sendButton").click()

    def wait_reached(self, count, timeout=15.0):
        """공급자가 count 번째 멈춤에 닿을 때까지 기다린다. 기다리는 동안에도 Playwright 를
        돌려야 브라우저가 낸 요청의 라우트 처리기가 실행된다(막고 있으면 교착)."""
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

    def wait_until_gone(self, needle, timeout=15000):
        self.page.wait_for_function(
            "(needle) => !(document.getElementById('messageList')?.innerText || '').includes(needle)",
            arg=needle, timeout=timeout,
        )

    def wait_completed(self, timeout=15000):
        self.page.wait_for_selector('.assistant-message[data-lifecycle="completed"]', timeout=timeout)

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


def test_notice_appears_after_fifteen_quiet_seconds_and_clears_on_next_character(live, session):
    live.provider.plan = ["안녕", HOLD, "하세요"]
    session.open_and_send()
    session.wait_for_text("안녕")
    session.wait_reached(1)

    session.page.clock.run_for(14900)
    assert STALL_NOTICE not in session.text()
    session.page.clock.run_for(100)
    session.wait_for_text(STALL_NOTICE)
    # 계속 기다린다: 20초 더 지나도 받은 글자는 그대로고 오류 카드는 없다.
    session.page.clock.fast_forward(20000)
    assert STALL_NOTICE in session.text()
    assert "안녕" in session.text()
    assert session.page.locator(".error-box").count() == 0

    live.provider.release()
    session.wait_for_text("안녕하세요")
    session.wait_until_gone(STALL_NOTICE)
    session.wait_completed()
    session.page.clock.fast_forward(60000)
    assert STALL_NOTICE not in session.text()


def test_steady_stream_never_shows_the_notice(live, session):
    live.provider.plan = ["a", HOLD, "b", HOLD, "c", HOLD, "d"]
    session.open_and_send()
    session.wait_for_text("a")
    for step, expected in enumerate(["ab", "abc", "abcd"], start=1):
        session.wait_reached(step)
        session.page.clock.fast_forward(10000)
        assert STALL_NOTICE not in session.text()
        live.provider.release()
        session.wait_for_text(expected)
    session.wait_completed()
    assert STALL_NOTICE not in session.text()


def test_a_very_long_silence_is_waited_for_not_cut(live, session):
    live.provider.plan = ["첫", HOLD, "끝"]
    session.open_and_send()
    session.wait_for_text("첫")
    session.wait_reached(1)

    session.page.clock.fast_forward(600000)
    session.wait_for_text(STALL_NOTICE)
    assert "첫" in session.text()
    assert session.page.locator(".error-box").count() == 0

    live.provider.release()
    session.wait_for_text("첫끝")
    session.wait_completed()


def test_error_after_the_notice_replaces_it_with_the_failure_card(live, session):
    live.provider.plan = ["첫", HOLD, RuntimeError("provider-detail")]
    session.open_and_send()
    session.wait_for_text("첫")
    session.wait_reached(1)
    session.page.clock.fast_forward(15000)
    session.wait_for_text(STALL_NOTICE)

    live.provider.release()
    session.page.wait_for_selector(".error-box .retry-button", timeout=15000)
    session.wait_until_gone(STALL_NOTICE)
    assert "첫" in session.text()
    assert "provider-detail" not in session.text()


def test_delay_notice_before_the_first_character_is_unchanged(live, session):
    live.provider.plan = [HOLD, "첫", HOLD, "끝"]
    session.open_and_send()
    session.wait_reached(1)

    session.page.clock.run_for(14900)
    assert DELAY_NOTICE not in session.text()
    session.page.clock.run_for(100)
    session.wait_for_text(DELAY_NOTICE)
    assert STALL_NOTICE not in session.text()

    live.provider.release()
    session.wait_for_text("첫")
    session.wait_until_gone(DELAY_NOTICE)
    session.wait_reached(2)
    # 첫 글자부터 새 15초가 시작된다.
    session.page.clock.run_for(14900)
    assert STALL_NOTICE not in session.text()
    session.page.clock.run_for(100)
    session.wait_for_text(STALL_NOTICE)


def test_leaving_mid_answer_saves_the_received_part_as_partial(live, session):
    live.provider.plan = ["부분", HOLD]
    session.open_and_send()
    session.wait_for_text("부분")
    session.wait_reached(1)

    session.context.close()

    deadline = time.monotonic() + 15
    rows = []
    while time.monotonic() < deadline:
        rows = [(row["role"], row["content"]) for row in live.db.execute(
            "SELECT role, content FROM messages ORDER BY sequence_number")]
        if len(rows) >= 2:
            break
        time.sleep(0.1)
    assert rows == [("user", USER_TEXT), ("assistant", "부분")]
    assert live.db.execute("SELECT status FROM messages WHERE role='assistant'").fetchone()[0] == "partial"

    conversation_id = live.db.execute("SELECT id FROM conversations").fetchone()["id"]
    with urllib.request.urlopen(f"{live.base}/api/conversations/{conversation_id}", timeout=10) as reply:
        detail = json.load(reply)["conversation"]
    assert detail["messages"][-1] == {
        "role": "assistant", "content": "부분", "status": "partial", "partial": True, "continuable": True,
    }

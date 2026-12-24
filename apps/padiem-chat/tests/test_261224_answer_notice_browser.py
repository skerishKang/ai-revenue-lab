"""잘린 답과 저장하지 못한 답이 실제 화면에서 어떻게 보이는지 본다.

실제 앱 서버(uvicorn)가 화면과 답을 내주고 모델만 대역으로 바꾼다.
"""
from __future__ import annotations

import json
import socket
import threading
import time

import pytest
import uvicorn

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:
    sync_playwright = None

from _support.turn_save import (
    ANSWER, BrokenStore, OWNER, PART, QUESTION, ScriptedModel, chat_app, open_store, saved_turns,
    sign_in,
)
from app import chat_continue_routes, conversation_routes
from app.b14_client import ChatStreamEvent
from app.history import D1HistoryStore

pytestmark = pytest.mark.skipif(sync_playwright is None, reason="Playwright not installed")

REST = " 그리고 나머지입니다"
SIGNED_IN = {
    "ok": True, "ready": True, "authenticated": True,
    "user": {"name": "검증 사용자", "email": "verify@example.com"},
    "history_ready": True, "project_files_ready": True,
    "shared_login_enabled": True, "shared_session_present": True,
}
COPY = {
    "ko": ("답이 끝까지 오지 않았습니다. 이어서 받기를 눌러 주세요.", "이어서 받기",
           "이 답은 저장되지 않았습니다. 복사해 두세요."),
    "en": ("The answer did not arrive in full. Press Continue receiving.", "Continue receiving",
           "This answer was not saved. Please copy it."),
}


class EndingModel(ScriptedModel):
    """(글, 끝 이유)를 차례로 답한다."""

    async def stream_text_auto(self, messages, **_kwargs):
        self.calls += 1
        text, reason = self.turns.pop(0)
        yield ChatStreamEvent(delta_content=text)
        if reason != "silent":
            yield ChatStreamEvent(done=True, finish_reason=reason)


@pytest.fixture
def screen(monkeypatch):
    sign_in(monkeypatch)
    for module in (chat_continue_routes, conversation_routes):
        monkeypatch.setattr(module, "auth_ready", lambda request: True)
        monkeypatch.setattr(module, "current_user_id", lambda request: OWNER)
    opened = []

    def show(model, *, store_cls=D1HistoryStore, width=1440, language="ko"):
        store, db = open_store(store_cls)
        listener = _listener()
        server = uvicorn.Server(uvicorn.Config(chat_app(store, model), log_level="warning"))
        thread = threading.Thread(target=server.run, args=([listener],), daemon=True)
        thread.start()
        deadline = time.monotonic() + 15
        while not server.started:
            assert time.monotonic() < deadline, "app server did not start"
            time.sleep(0.05)
        playwright = sync_playwright().start()
        browser = playwright.chromium.launch()
        opened.append((server, thread, playwright, browser))
        context = browser.new_context(viewport={"width": width, "height": 844}, locale=language)
        context.route("**/*", _route)
        page = context.new_page()
        page.goto(f"http://127.0.0.1:{listener.getsockname()[1]}/")
        page.wait_for_selector("#messageInput")
        page.wait_for_timeout(1000)
        page.evaluate("(language) => window.__padiemLocale.apply(language)", language)
        page.locator("#messageInput").fill(QUESTION)
        page.locator("#sendButton").click()
        return page, db

    yield show
    for server, thread, playwright, browser in opened:
        browser.close()
        playwright.stop()
        server.should_exit = True
        thread.join(timeout=15)


def _listener():
    """브라우저가 막는 낮은 포트(예: 6667)를 피해서 연다."""
    held = []
    while True:
        listener = socket.create_server(("127.0.0.1", 0))
        if listener.getsockname()[1] > 10080:
            for item in held:
                item.close()
            return listener
        held.append(listener)


def _route(route):
    path = route.request.url.split("?")[0]
    if path.endswith("/api/auth/status"):
        route.fulfill(status=200, content_type="application/json", body=json.dumps(SIGNED_IN))
    elif "/api/chat/" in path or "/api/conversations" in path or "/api/" not in path:
        route.continue_()
    else:
        route.fulfill(status=200, content_type="application/json", body=json.dumps({
            "ok": True, "projects": [], "has_more": False}))


@pytest.mark.parametrize(("width", "language", "ending"), [
    (390, "ko", "length"), (1440, "ko", "silent"), (1440, "en", "length")])
def test_a_cut_answer_says_so_and_the_existing_button_finishes_it(screen, width, language, ending):
    model = EndingModel((PART, ending), (REST, "length"), (ANSWER, "stop"))
    page, db = screen(model, width=width, language=language)
    notice, button_name, _ = COPY[language]
    article = page.locator(".assistant-message")
    button = article.get_by_role("button", name=button_name, exact=True)
    expect(article.get_by_text(notice, exact=True)).to_be_visible(timeout=15000)
    expect(article.get_by_text(PART)).to_be_visible()
    assert article.locator(".error-box").count() == 0
    done_copy = {"ko": "작업 완료", "en": "Completed"}[language]
    card = article.locator(".capability-kit-card, .capability-kit").first
    expect(card).not_to_contain_text(done_copy)
    expect(article.locator("[data-turn-status-chip]")).to_have_attribute("data-turn-status", "incomplete")
    assert saved_turns(db)[0][1] == ("assistant", PART, "partial")

    button.click()
    expect(article.get_by_text(PART + REST)).to_be_visible(timeout=15000)
    expect(button).to_be_enabled()
    expect(article.get_by_text(notice, exact=True)).to_have_count(1)
    assert article.locator(".partial-answer-error").count() == 0

    button.click()
    expect(article.get_by_text(PART + REST + ANSWER)).to_be_visible(timeout=15000)
    expect(button).to_have_count(0)
    expect(article.get_by_text(notice, exact=True)).to_have_count(0)
    expect(card).to_contain_text(done_copy)
    expect(article.locator("[data-turn-status-chip]")).to_have_attribute("data-turn-status", "complete")
    assert saved_turns(db) == [[
        ("user", QUESTION, "complete"), ("assistant", PART + REST + ANSWER, "complete")]]
    assert model.calls == 3


@pytest.mark.parametrize("language", ["ko", "en"])
def test_an_answer_that_was_not_saved_says_so_and_stays_readable(screen, language):
    page, _db = screen(EndingModel((ANSWER, "stop")), store_cls=BrokenStore, language=language)
    article = page.locator(".assistant-message")
    expect(article.get_by_text(COPY[language][2], exact=True)).to_be_visible(timeout=15000)
    expect(article.get_by_text(ANSWER, exact=True)).to_be_visible()
    assert article.locator(".error-box").count() == 0

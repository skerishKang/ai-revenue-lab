"""채팅 길의 답이 흐르는 동안에도, 끝난 뒤에도 상태 꼬리말이 화면에 보이지 않는다."""
from __future__ import annotations

import json
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:
    sync_playwright = None

pytestmark = pytest.mark.skipif(sync_playwright is None, reason="Playwright not installed")

STATIC = Path(__file__).resolve().parents[1] / "static"
SIGNED_IN = {
    "ok": True, "ready": True, "authenticated": True,
    "user": {"name": "검증 사용자", "email": "verify@example.com"},
    "history_ready": True, "project_files_ready": True,
    "shared_login_enabled": True, "shared_session_present": True,
}
WATCH = """() => {
  window.__seen = [];
  new MutationObserver(() => {
    const text = document.getElementById('messageList')?.innerText || '';
    if (/턴상태|turn-status/.test(text)) window.__seen.push(text.slice(-80));
  }).observe(document.body, { subtree: true, childList: true, characterData: true });
}"""


class _Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC), **kwargs)

    def log_message(self, *_args):
        pass


def _route(route):
    path = route.request.url.split("?")[0]
    if path.endswith("/api/auth/status"):
        body = SIGNED_IN
    elif path.endswith("/api/orchestration/status"):
        body = {"orchestration_ready": True, "authenticated": True}
    elif path.endswith("/api/orchestration"):
        route.fulfill(status=409, content_type="application/json", body=json.dumps(
            {"error": {"code": "orchestration_not_applicable", "message": "x"}}))
        return
    elif path.endswith("/api/chat/stream"):
        frames = [
            ("meta", {"stream": True}), ("delta", {"delta": "답입니다"}), ("delta", {"delta": "\n[턴상태: 완료]"}),
            ("done", {"done": True, "turn_status": "complete"}),
        ]
        route.fulfill(status=200, content_type="text/event-stream", body="".join(
            f"event: {name}\ndata: {json.dumps(value, ensure_ascii=False)}\n\n" for name, value in frames))
        return
    elif "/api/" in path:
        body = {"ok": True, "projects": [], "conversations": [], "has_more": False}
    else:
        route.continue_()
        return
    route.fulfill(status=200, content_type="application/json", body=json.dumps(body))


def _server():
    """브라우저가 막는 낮은 포트(예: 6667)를 피해서 연다."""
    refused = []
    while True:
        server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        if server.server_address[1] > 10080:
            for item in refused:
                item.server_close()
            return server
        refused.append(server)


def test_the_footer_is_never_on_the_screen():
    server = _server()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            context = browser.new_context(viewport={"width": 1440, "height": 900})
            context.route("**/*", _route)
            page = context.new_page()
            page.goto(f"http://127.0.0.1:{server.server_address[1]}/")
            page.wait_for_selector("#messageInput")
            page.wait_for_timeout(1000)
            page.evaluate(WATCH)
            page.locator("#messageInput").fill("질문")
            page.locator("#sendButton").click()
            article = page.locator(".assistant-message")
            expect(article).to_have_attribute("data-lifecycle", "completed", timeout=15000)
            expect(article.get_by_text("답입니다", exact=True)).to_be_visible()
            assert page.evaluate("window.__seen") == []
            assert "턴상태" not in page.locator("#messageList").inner_text()
            browser.close()
    finally:
        server.shutdown()

"""#9124 - the waiting task card in a real browser: the line, the button, and what takes them away.

The page is a bare harness that loads the shipped card scripts and styles. The browser part is
skipped where Playwright is not installed; the Node contract test of the same file pair always runs.
"""
from __future__ import annotations

import http.server
import threading
from pathlib import Path

import pytest

try:  # pragma: no cover - environment dependent
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover - environment dependent
    sync_playwright = None

requires_browser = pytest.mark.skipif(
    sync_playwright is None, reason="playwright is not installed in this environment"
)

STATIC = Path(__file__).resolve().parents[1] / "static"
HARNESS = b"""<!doctype html><html lang="ko"><head><meta charset="utf-8">
<link rel="stylesheet" href="/padiem-shared-ui.css"><link rel="stylesheet" href="/capability-presentation.css">
<link rel="stylesheet" href="/claw-queue-line.css"></head><body>
<article id="a" class="message assistant"><div class="assistant-body"><div class="assistant-content">work</div></div></article>
<script src="/claw-queue-line.js"></script><script src="/message-lifecycle.js"></script></body></html>"""


class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC), **kwargs)

    def log_message(self, *_args):
        pass

    def do_GET(self):
        if self.path.split("?", 1)[0] == "/__harness.html":
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(HARNESS)))
            self.end_headers()
            self.wfile.write(HARNESS)
            return
        return super().do_GET()


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True


@pytest.fixture(scope="module")
def page_url():
    with Server(("127.0.0.1", 0), Handler) as web:
        threading.Thread(target=web.serve_forever, daemon=True).start()
        yield f"http://127.0.0.1:{web.server_address[1]}/__harness.html"
        web.shutdown()


@pytest.fixture(scope="module")
def browser():
    if sync_playwright is None:
        pytest.skip("playwright is not installed in this environment")
    with sync_playwright() as pw:
        instance = pw.chromium.launch(headless=True)
        yield instance
        instance.close()


SHOW = """() => {
  const article = document.getElementById("a");
  const lifecycle = window.PadiemChatLifecycle;
  lifecycle.recordTaskEvent(article, "request_sent");
  lifecycle.renderTaskStatus(article);
  window.__stops = 0;
  lifecycle.recordQueueLine(article, {
    label: window.PadiemClawQueueLine.label({ state: "queued", ahead: 2, waited_seconds: 41, estimate_seconds: 240 }),
    cancel: () => { window.__stops += 1; },
  });
}"""


@requires_browser
def test_a_waiting_card_shows_the_line_and_one_cancel_button_that_does_not_fold_the_card(browser, page_url):
    page = browser.new_page(viewport={"width": 390, "height": 700})
    try:
        page.goto(page_url)
        page.evaluate(SHOW)
        assert page.locator(".capability-current").inner_text() == "대기 중 · 앞에 2개 · 41초째 · 예상 약 4분"
        buttons = page.locator(".capability-queue-cancel")
        assert buttons.count() == 1 and buttons.inner_text() == "취소"
        box = buttons.bounding_box()
        assert box["width"] >= 44 and box["height"] >= 44
        opened = page.evaluate("() => document.querySelector('details').open")
        buttons.click()
        assert page.evaluate("() => window.__stops") == 1
        assert page.evaluate("() => document.querySelector('details').open") == opened
        assert buttons.is_disabled()
    finally:
        page.close()


@requires_browser
@pytest.mark.parametrize("ending", ["clear", "completed"])
def test_the_line_and_the_button_go_away_when_the_run_is_no_longer_waiting(browser, page_url, ending):
    page = browser.new_page()
    try:
        page.goto(page_url)
        page.evaluate(SHOW)
        assert page.locator(".capability-queue-cancel").count() == 1
        if ending == "clear":
            page.evaluate("() => window.PadiemChatLifecycle.recordQueueLine(document.getElementById('a'), null)")
        else:
            page.evaluate("() => window.PadiemChatLifecycle.set(document.getElementById('a'), 'completed')")
        assert page.locator(".capability-queue-cancel").count() == 0
        assert "대기 중" not in (page.locator(".capability-current").first.inner_text()
                                if page.locator(".capability-current").count() else "")
    finally:
        page.close()

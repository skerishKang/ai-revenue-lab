"""#261223: a remembered English screen shows no Korean on the first paint."""
from __future__ import annotations

import json
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import sync_playwright  # noqa: E402

STATIC = Path(__file__).resolve().parents[1] / "static"
KEY = "padiem.chat.locale"
GUEST = {
    "ok": True, "ready": True, "authenticated": False,
    "member_grade": "free", "history_ready": False,
    "project_files_ready": False, "shared_login_enabled": True,
    "shared_session_present": False, "session_state": "guest",
}


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC), **kwargs)

    def log_message(self, *args) -> None:
        pass

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path.startswith("/api/") or path == "/health":
            body = json.dumps(GUEST if path == "/api/auth/status" else {
                "ok": True, "list": [], "items": []}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/app.js" and getattr(self.server, "delay_app", False):
            time.sleep(2.5)
        super().do_GET()


@pytest.fixture()
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    httpd.delay_app = False
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        yield httpd
    finally:
        httpd.shutdown()


def _page(browser, locale=None):
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    page.route("https://**/*", lambda route: route.abort())
    if locale is not None:
        page.add_init_script(
            "try{window.localStorage.setItem(%r,%r)}catch(e){}" % (KEY, locale))
    return page


def _url(httpd):
    return f"http://127.0.0.1:{httpd.server_address[1]}/index.html"


def _screen_state(page):
    return page.evaluate("""() => {
      const body = document.body;
      const button = document.getElementById('newChatButton');
      const box = button ? button.getBoundingClientRect() : null;
      const style = body ? getComputedStyle(body) : null;
      return {
        lang: document.documentElement.lang,
        text: body ? body.innerText : '',
        visible: !!(button && box && box.width > 0 && box.height > 0
          && style && style.display !== 'none' && style.visibility !== 'hidden'
          && parseFloat(style.opacity || '1') > 0),
        stored: Object.keys(localStorage),
      };
    }""")


def test_remembered_english_paints_english_before_the_later_boot_script(server):
    server.delay_app = True
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = _page(browser, "en")
        page.goto(_url(server), wait_until="commit", timeout=45000)
        page.wait_for_timeout(900)
        state = _screen_state(page)
        browser.close()
    assert state["visible"]
    assert state["lang"] == "en"
    assert "New chat" in state["text"]
    assert not any("\uac00" <= ch <= "\ud7a3" for ch in state["text"]), state["text"][:200]
    assert state["stored"] == [KEY]


def test_korean_and_first_visit_still_paint_korean(server):
    server.delay_app = True
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        for locale in (None, "ko"):
            page = _page(browser, locale)
            page.goto(_url(server), wait_until="commit", timeout=45000)
            page.wait_for_timeout(900)
            state = _screen_state(page)
            page.close()
            assert state["visible"]
            assert state["lang"] == "ko"
            assert "새 채팅" in state["text"]
            assert state["stored"] == ([] if locale is None else [KEY])
        browser.close()


def test_the_screen_stays_visible_when_the_language_file_does_not_load(server):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        for blocked in ("**/locale.js", "**/locale-common.js"):
            page = _page(browser, "en")
            page.route(blocked, lambda route: route.abort())
            page.goto(_url(server), wait_until="load", timeout=45000)
            page.wait_for_timeout(150)
            state = _screen_state(page)
            page.close()
            assert state["visible"], blocked
            assert state["text"].strip(), blocked
        browser.close()

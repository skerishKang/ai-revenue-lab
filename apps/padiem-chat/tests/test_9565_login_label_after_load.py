"""#9565: the sidebar sign-in label is localized no matter when the load event comes.

product-capabilities.js writes its own copy on the sign-in button ("Sign in" in English) and locale.js
localizes the same button ("Log in") after every padiem:capabilitychange. One path wrote the product's
copy without telling locale.js: the pass that runs when the page has loaded. When the account status
had already been answered by then, the English page kept the product's copy. The status answer came
after the load event until the boot requests were pulled forward (#9565), so nobody saw it; with the
answer first, the browser QA caught the wrong label.

The test makes the order deterministic: the status is answered at once and the load event is held back
by the last script of the page, which arrives later, so the load-time pass runs after the status answer.
A second test holds app.js back instead, the order the head-sent status read makes possible (#9565 3단계).
The tests end by themselves: waits have a 15s timeout.
"""
from __future__ import annotations

import json
import threading
import time
from http.server import SimpleHTTPRequestHandler

import pytest

from _support import boot_requests_9565_source as shipped

GUEST = {
    "ok": True, "ready": True, "authenticated": False, "member_grade": "free",
    "history_ready": False, "project_files_ready": False, "shared_login_enabled": True,
    "shared_session_present": False, "session_state": "guest",
}

#: The fixture server records each /api/auth/status answer it serves. The page's
#: performance resource list is not used as the signal: the first screen loads
#: far more resources than that list retains, so the status entry can be evicted
#: before it is ever observed, which used to time the second test out.
STATUS_HITS: list[float] = []


class _Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(shipped.static_dir()), **kwargs)

    def log_message(self, *args) -> None:
        pass

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path.startswith("/api/") or path == "/health":
            body = GUEST if path == "/api/auth/status" else {"ok": True, "list": [], "items": []}
            if path == "/api/auth/status":
                STATUS_HITS.append(time.monotonic())
            raw = json.dumps(body).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        super().do_GET()


def _label_after_release(held_script: str, wait_for_answer_first: bool) -> str:
    """Open the English first screen with one script held back, release it, return the sign-in label."""
    playwright = pytest.importorskip("playwright.sync_api")
    STATUS_HITS.clear()
    httpd = shipped.bind_local_server(_Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    held: list = []
    try:
        with playwright.sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            try:
                page = browser.new_page(viewport={"width": 900, "height": 720})
                page.route("https://fonts.googleapis.com/**", lambda route: route.abort())
                page.route("https://cdn.jsdelivr.net/**", lambda route: route.abort())
                page.route(f"**/{held_script}*", lambda route: held.append(route))
                page.goto(f"http://127.0.0.1:{httpd.server_address[1]}/?theme=light&lang=en",
                          wait_until="commit", timeout=30000)
                if wait_for_answer_first:
                    # The status is answered while the script that shows it has not even run:
                    # the fixture server itself saw the read. (The page resource list evicts
                    # this entry long before the run finishes, so it cannot be the signal.)
                    deadline = time.monotonic() + 15
                    while not STATUS_HITS and time.monotonic() < deadline:
                        time.sleep(0.1)
                    assert STATUS_HITS, (
                        "the head status read was not answered while app.js was held")
                    page.wait_for_timeout(800)
                else:
                    page.wait_for_function(
                        "() => document.querySelector('.sidebar-account')?.dataset.accountState === 'guest'",
                        timeout=15000)
                    assert page.evaluate("() => document.readyState") != "complete", "the load event came early"
                assert held, f"{held_script} was not requested, so the load order is not what the test needs"
                for route in held:
                    route.continue_()
                page.wait_for_function("() => document.readyState === 'complete'", timeout=15000)
                page.wait_for_function(
                    "() => document.querySelector('.sidebar-account')?.dataset.accountState === 'guest'",
                    timeout=15000)
                page.wait_for_timeout(300)
                return page.locator("#loginButton").inner_text().strip()
            finally:
                browser.close()
    finally:
        httpd.shutdown()


def test_the_english_sign_in_label_is_locale_copy_after_a_late_load_event() -> None:
    label = _label_after_release("claw-local-adapter.js", wait_for_answer_first=False)
    assert label == "Log in", f"the sign-in label is {label!r}, not the locale copy"


def test_the_english_sign_in_label_is_locale_copy_when_the_status_is_answered_before_app_js_runs() -> None:
    # The first status read leaves from the head now, so its answer can be in long before app.js
    # (which shows it) has run.
    label = _label_after_release("app.js", wait_for_answer_first=True)
    assert label == "Log in", f"the sign-in label is {label!r}, not the locale copy"

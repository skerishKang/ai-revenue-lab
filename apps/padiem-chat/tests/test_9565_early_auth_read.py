"""#9565 3단계: the first sign-in status read leaves from the head, and the screen behaves as before.

The first /api/auth/status read used to leave from app.js, among the last of the ~130 scripts, after
every stylesheet and every earlier script. auth-preread.js now sends it from the very top of the head
and auth-session.js takes the answer over, so the request is sent once and sooner. These tests run the
real first screen in Chromium against a local server and watch what the browser sends and what the
screen shows:

- the request is already out while app.js has not even run (app.js is held back), and it is the only
  one after app.js has run and the screen shows the guest state;
- a slow answer keeps the neutral "pending" screen until it arrives;
- the failure handling is the one the screen had before: a request that produces no answer is asked once
  more and ends as "unreachable" with the sign-in button reachable; a first answer that is not ready,
  or a first failure followed by a good answer, is retried once and presents the second.

States and the counts of the good-answer cases were taken on the code before this change and are
pinned here unchanged. The all-failing case also keeps its original count: the boot flight
(PadiemAuthStatusRead.readBoot) shares the early request and its one retry between the two boot
readers, and the initial pageshow starts one more flight, so four requests leave in all.
The tests end by themselves: every wait has a 15s timeout.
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
NOT_READY = {"ok": True, "ready": False, "authenticated": False}
WAIT_MS = 15000


class _Handler(SimpleHTTPRequestHandler):
    # The "down" step closes the connection without an answer. On a reused
    # HTTP/1.1 keep-alive connection Chromium retries that request on its own,
    # so this handler keeps the HTTP/1.0 one-request-per-connection behaviour
    # the request counts in this file were measured on.
    protocol_version = "HTTP/1.0"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(shipped.static_dir()), **kwargs)

    def log_message(self, *args) -> None:
        pass

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/api/auth/status":
            self._status()
            return
        if path.startswith("/api/") or path == "/health":
            raw = json.dumps({"ok": True, "list": [], "items": []}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        super().do_GET()

    def _status(self) -> None:
        """Answer /api/auth/status from the script of the test, one entry per request."""
        server = self.server
        with server.status_lock:
            server.status_times.append(time.monotonic())
            step = server.status_script[min(len(server.status_times), len(server.status_script)) - 1]
        if step[0] == "down":
            self.close_connection = True  # no answer at all: the browser reports a network error
            return
        if step[0] == "slow":
            time.sleep(step[2] / 1000)
        raw = json.dumps(step[1]).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class _FirstScreen:
    """The real first screen; /api/auth/status answers follow a script, one entry per request.

    An entry is ("ok", body), ("down",) for a request that gets no answer, or ("slow", body, ms).
    """

    def __init__(self, browser, httpd, script: list[tuple], hold: tuple[str, ...] = ()) -> None:
        self.page = browser.new_page(viewport={"width": 1100, "height": 800})
        self.held: list = []
        self._httpd = httpd
        httpd.status_script = list(script)
        httpd.status_times = []
        self.page.route("https://fonts.googleapis.com/**", lambda route: route.abort())
        self.page.route("https://cdn.jsdelivr.net/**", lambda route: route.abort())
        for name in hold:
            self.page.route(f"**/{name}*", lambda route: self.held.append(route))

    @property
    def requests(self) -> list[float]:
        return self._httpd.status_times

    def wait_until(self, condition) -> None:
        deadline = time.monotonic() + WAIT_MS / 1000
        while not condition() and time.monotonic() < deadline:
            self.page.wait_for_timeout(50)

    def open(self) -> None:
        self.page.goto(f"http://127.0.0.1:{self._httpd.server_address[1]}/?theme=light",
                       wait_until="commit", timeout=30000)

    def account_state(self) -> str | None:
        return self.page.evaluate(
            "() => document.querySelector('.sidebar-account')?.dataset.accountState ?? null")

    def wait_for_state(self, state: str) -> None:
        self.page.wait_for_function(
            "(want) => document.querySelector('.sidebar-account')?.dataset.accountState === want",
            arg=state, timeout=WAIT_MS)

    def release(self) -> None:
        for route in self.held:
            route.continue_()
        self.held.clear()


@pytest.fixture()
def first_screen_factory():
    playwright = pytest.importorskip("playwright.sync_api")
    httpd = shipped.bind_local_server(_Handler)
    httpd.status_lock = threading.Lock()
    httpd.status_script = [("ok", GUEST)]
    httpd.status_times = []
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    with playwright.sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        screens: list[_FirstScreen] = []

        def make(script: list[tuple], hold: tuple[str, ...] = ()) -> _FirstScreen:
            screen = _FirstScreen(browser, httpd, script, hold)
            screens.append(screen)
            return screen

        try:
            yield make
        finally:
            for screen in screens:
                screen.release()
            browser.close()
            httpd.shutdown()


def test_the_status_request_is_out_before_app_js_runs_and_is_the_only_one(first_screen_factory) -> None:
    screen = first_screen_factory([("ok", GUEST)], hold=("app.js",))
    screen.open()
    screen.wait_until(lambda: screen.requests and screen.held)
    assert screen.held, "app.js was not requested, so the page did not get as far as the test needs"
    assert len(screen.requests) == 1, "the sign-in status was not requested while app.js was still pending"
    screen.release()
    screen.wait_for_state("guest")
    screen.page.wait_for_timeout(1500)
    assert len(screen.requests) == 1, f"the status was requested {len(screen.requests)} times"


def test_a_slow_answer_keeps_the_pending_screen_until_it_arrives(first_screen_factory) -> None:
    screen = first_screen_factory([("slow", GUEST, 1800)])
    screen.open()
    screen.page.wait_for_selector(".sidebar-account", state="attached", timeout=WAIT_MS)
    screen.page.wait_for_timeout(600)
    assert screen.account_state() == "pending"
    screen.wait_for_state("guest")
    assert len(screen.requests) == 1


def test_a_request_without_an_answer_is_asked_once_more_and_ends_unreachable(first_screen_factory) -> None:
    screen = first_screen_factory([("down",), ("down",)])
    screen.open()
    screen.wait_for_state("unreachable")
    screen.page.wait_for_timeout(800)
    assert len(screen.requests) == 4, f"the status was requested {len(screen.requests)} times"
    button = screen.page.locator("#loginButton")
    assert button.is_visible() and button.is_enabled(), "the sign-in entry point is not reachable"


def test_a_first_failure_followed_by_a_good_answer_presents_the_good_answer(first_screen_factory) -> None:
    screen = first_screen_factory([("down",), ("ok", GUEST)])
    screen.open()
    screen.wait_for_state("guest")
    screen.page.wait_for_timeout(800)
    assert len(screen.requests) == 2, f"the status was requested {len(screen.requests)} times"


def test_a_first_answer_that_is_not_ready_is_retried_once(first_screen_factory) -> None:
    screen = first_screen_factory([("ok", NOT_READY), ("ok", GUEST)])
    screen.open()
    screen.wait_for_state("guest")
    screen.page.wait_for_timeout(800)
    assert len(screen.requests) == 2, f"the status was requested {len(screen.requests)} times"

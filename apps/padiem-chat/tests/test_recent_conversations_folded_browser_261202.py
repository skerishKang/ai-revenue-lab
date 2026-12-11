"""최근 대화는 기본 펼침(#9612)으로 시작하고, 접은 선택은 기억하며, 첫 페이지는 한 번만 읽는다 — 실제 index.html·실제 JS.

Playwright가 없으면 건너뛴다. 모든 시험은 정해진 횟수의 로드와 클릭으로 끝난다. 기억된 선택이 없으면
기본 펼침이라 첫 화면에서 한 번 읽고, "0"으로 기억한 접힘은 접힌 채로 시작해 요청이 0번이며 펼치면
한 번 읽는다. 5개 테마와 390·1440 폭을 모두 돌고, ``RECENT_CAPTURE_DIR``가 있으면 접힘·펼침 두 장만 저장한다.
"""
from __future__ import annotations

import json
import os
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover - the runner decides
    sync_playwright = None

STATIC = Path(__file__).resolve().parents[1] / "static"
THEMES = ("light", "dark", "padiem-glass", "cinematic", "padiem-home")
WIDTHS = ((1440, 950), (390, 844))
KEY = "padiem.chat.sidebar.historyExpanded"
SIGNED_IN = {"ok": True, "ready": True, "authenticated": True, "history_ready": True,
             "project_files_ready": True,
             "user": {"name": "검증 사용자", "email": "verify@example.local", "id": "usr_fixture"}}
CHAT = [{"id": "chat_%032d" % n, "title": "일반 대화 %d" % n, "pinned": False,
         "updated_at": "2026-11-18T09:%02d:00Z" % (59 - n % 60)} for n in range(45)]
TOOL = [{"id": "chat_%032d" % (900 + n), "title": "외부 AI PC 작업", "pinned": False,
         "updated_at": "2026-11-17T09:%02d:00Z" % (59 - n % 60)} for n in range(30)]


class _Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def site():
    handler = partial(_Quiet, directory=str(STATIC))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/index.html"
    finally:
        server.shutdown()
        thread.join(timeout=5)


def _page_of(rows, query):
    cursor = (query.get("cursor") or [""])[0]
    start = int(cursor[1:]) if cursor.startswith("c") else 0
    size = int((query.get("limit") or ["20"])[0])
    chunk = rows[start:start + size]
    more = start + size < len(rows)
    return chunk, ("c%d" % (start + size) if more else None)


class Api:
    """The server the page talks to: it answers and counts."""

    def __init__(self):
        self.lists, self.runs = [], 0

    def __call__(self, route):
        url = urlparse(route.request.url)
        if url.path == "/api/auth/status":
            body = SIGNED_IN
        elif url.path == "/api/projects":
            body = {"ok": True, "projects": [], "next_cursor": None}
        elif url.path == "/api/conversations":
            self.lists.append(route.request.url.split("127.0.0.1:")[1].split("/", 1)[1])
            query = parse_qs(url.query)
            kind = (query.get("kind") or ["chat"])[0]
            chunk, cursor = _page_of(TOOL if kind == "tool" else CHAT, query)
            body = {"conversations": chunk, "next_cursor": cursor}
            if kind == "chat" and not query.get("cursor"):
                body["has_tool"] = True
        elif url.path == "/api/claw/runs":
            self.runs += 1
            body = {"ok": True, "runs": []}
        elif url.path.startswith("/api/"):
            route.fulfill(status=404, content_type="application/json", body="{}")
            return
        elif "127.0.0.1" not in route.request.url:
            route.abort()
            return
        else:
            route.continue_()
            return
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))


class SwitchableApi(Api):
    """Two accounts behind one stub: the signed-in user can switch between
    page loads, as when another tab signs in with the other account."""

    def __init__(self):
        super().__init__()
        self.user = {"email": "first@example.local", "name": "첫째 사용자"}
        self.project_requests = 0

    def __call__(self, route):
        url = urlparse(route.request.url)
        if url.path == "/api/auth/status":
            body = {"ok": True, "ready": True, "authenticated": True, "history_ready": True,
                    "project_files_ready": True, "shared_login_enabled": True,
                    "shared_session_present": True, "session_state": "signed_in",
                    "user": dict(self.user)}
            route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
        elif url.path == "/api/projects":
            self.project_requests += 1
            name = "첫째 프로젝트" if self.user["name"].startswith("첫째") else "둘째 프로젝트"
            body = {"ok": True, "projects": [{"id": "project_one", "name": name,
                                              "instructions": "", "created_at": "2026-11-18T09:00:00Z",
                                              "updated_at": "2026-11-18T09:00:00Z"}],
                    "next_cursor": None}
            route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
        elif url.path == "/api/conversations":
            self.lists.append(route.request.url.split("127.0.0.1:")[1].split("/", 1)[1])
            query = parse_qs(url.query)
            if (query.get("kind") or ["chat"])[0] == "chat" and not query.get("cursor"):
                prefix = "첫째 전용 대화" if self.user["name"].startswith("첫째") else "둘째 전용 대화"
                rows = [{"id": "chat_%032d" % n, "title": "%s %d" % (prefix, n), "pinned": False,
                         "updated_at": "2026-11-18T09:0%d:00Z" % n} for n in range(3)]
                body = {"conversations": rows, "next_cursor": None, "has_tool": False}
            else:
                body = {"conversations": [], "next_cursor": None}
            route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
        else:
            super().__call__(route)


class DelayedSwitchableApi:
    """State for _DelayedApiHandler: one switchable signed-in user, with the
    first chat first-page answer held back until released. The delay lives
    in the HTTP server thread, so the browser driver stays responsive."""

    def __init__(self):
        self.user = {"email": "first@example.local", "name": "첫째 사용자"}
        self.lists = []
        self.chat_requests = 0
        self.release_first = threading.Event()


class _DelayedApiHandler(_Quiet):
    api = None

    def _json(self, body, status=200):
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        api = type(self).api
        parsed = urlparse(self.path)
        if parsed.path == "/api/auth/status":
            self._json({"ok": True, "ready": True, "authenticated": True, "history_ready": True,
                        "project_files_ready": True, "shared_login_enabled": True,
                        "shared_session_present": True, "session_state": "signed_in",
                        "user": dict(api.user)})
        elif parsed.path == "/api/projects":
            name = "첫째 프로젝트" if api.user["name"].startswith("첫째") else "둘째 프로젝트"
            self._json({"ok": True, "projects": [{"id": "project_one", "name": name,
                                                  "instructions": "", "created_at": "2026-11-18T09:00:00Z",
                                                  "updated_at": "2026-11-18T09:00:00Z"}],
                        "next_cursor": None})
        elif parsed.path == "/api/conversations":
            api.lists.append("api/conversations?" + parsed.query)
            query = parse_qs(parsed.query)
            if (query.get("kind") or ["chat"])[0] == "chat" and not query.get("cursor"):
                api.chat_requests += 1
                if api.chat_requests == 1:
                    user_at_request = dict(api.user)
                    api.release_first.wait(timeout=20)
                    prefix = "첫째 전용 대화" if user_at_request["name"].startswith("첫째") else "둘째 전용 대화"
                else:
                    prefix = "첫째 전용 대화" if api.user["name"].startswith("첫째") else "둘째 전용 대화"
                rows = [{"id": "chat_%032d" % n, "title": "%s %d" % (prefix, n), "pinned": False,
                         "updated_at": "2026-11-18T09:0%d:00Z" % n} for n in range(3)]
                self._json({"conversations": rows, "next_cursor": None, "has_tool": False})
            else:
                self._json({"conversations": [], "next_cursor": None})
        elif parsed.path == "/api/claw/runs":
            self._json({"ok": True, "runs": []})
        elif parsed.path.startswith("/api/"):
            self._json({}, status=404)
        else:
            super().do_GET()


def _recheck(browser_page):
    browser_page.evaluate("""() => {
        Object.defineProperty(document, 'visibilityState', {configurable: true, get: () => 'visible'});
        document.dispatchEvent(new Event('visibilitychange'));
    }""")


def _open(browser, site, width, height, theme, api, *, remembered=None, storage_broken=False):
    context = browser.new_context(viewport={"width": width, "height": height}, reduced_motion="reduce")
    if remembered is not None:
        context.add_init_script(
            "try { if (!sessionStorage.getItem('__seeded')) { localStorage.setItem('%s', '%s'); "
            "sessionStorage.setItem('__seeded', '1'); } } catch (e) {}" % (KEY, remembered))
    if storage_broken:
        context.add_init_script(
            "Storage.prototype.getItem = function () { throw new Error('blocked'); };"
            "Storage.prototype.setItem = function () { throw new Error('blocked'); };")
    context.route("**/*", api)
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.goto(site + "?theme=" + theme, wait_until="domcontentloaded")
    page.wait_for_function(
        "() => document.getElementById('historySection') && !document.getElementById('historySection').hidden",
        timeout=15_000)
    page.wait_for_timeout(500)
    return context, page, errors


def _overflow(page):
    return page.evaluate("document.documentElement.scrollWidth > window.innerWidth + 1")


def _sidebar_open(page, width):
    if width <= 920:
        page.click("#mobileMenu")
        page.wait_for_timeout(300)


@pytest.mark.skipif(sync_playwright is None, reason="playwright not installed")
def test_every_theme_and_width_starts_expanded_and_a_remembered_fold_reads_on_open(site):
    # #9612 (#9667, 2026-12-09) unified both sidebar zones on expanded-by-default
    # and updated its own tests to that decision ("기본 펼침"); this test was
    # written 2026-12-02 for the older folded default and was not in that
    # commit. The remembered fold ("0") is still honored exactly: no request
    # while folded, one first-page request on open. Expectations stay exact
    # request lists and row counts; only the no-memory default follows #9612.
    capture = os.environ.get("RECENT_CAPTURE_DIR")
    observed = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            for theme in THEMES:
                for width, height in WIDTHS:
                    # No remembered choice: expanded by default, one first-page read.
                    api = Api()
                    context, page, errors = _open(browser, site, width, height, theme, api)
                    _sidebar_open(page, width)
                    toggle = page.locator("#historyToggleButton")
                    page.locator("#historyList .history-item").first.wait_for(state="visible", timeout=10_000)
                    page.wait_for_timeout(300)
                    assert api.lists == ["api/conversations?kind=chat&limit=20"], (theme, width, api.lists)
                    # The drawn rows are asked about their Claw labels once.
                    assert api.runs == 1, (theme, width)
                    assert toggle.get_attribute("aria-expanded") == "true"
                    assert page.locator("#historyList .history-item").count() == 20
                    assert page.locator("#historyList .history-more-row").count() == 1
                    assert page.locator("#historyList details.history-tool-requests").count() == 1
                    # The default alone is not persisted; only a toggle writes it.
                    assert page.evaluate("localStorage.getItem('%s')" % KEY) is None
                    assert not _overflow(page), (theme, width, "default-opened")
                    assert not errors, errors
                    if capture and theme == "padiem-glass" and width == 1440:
                        page.locator("#sidebar").screenshot(path=str(Path(capture) / "recent-expanded-1440.png"))
                    # Folding asks for nothing, and reopening reuses the loaded page.
                    toggle.click()
                    page.wait_for_timeout(300)
                    assert toggle.get_attribute("aria-expanded") == "false"
                    assert page.locator("#historyList").is_hidden()
                    assert api.lists == ["api/conversations?kind=chat&limit=20"], (theme, width, api.lists)
                    assert page.evaluate("localStorage.getItem('%s')" % KEY) == "0"
                    assert not _overflow(page), (theme, width, "folded")
                    if capture and theme == "padiem-glass" and width == 1440:
                        page.locator("#sidebar").screenshot(path=str(Path(capture) / "recent-folded-1440.png"))
                    toggle.click()
                    page.wait_for_timeout(300)
                    assert toggle.get_attribute("aria-expanded") == "true"
                    assert api.lists == ["api/conversations?kind=chat&limit=20"], (theme, width, api.lists)
                    assert not errors, errors
                    observed.append((theme, width, len(api.lists), api.runs))
                    context.close()
                    # Remembered fold: starts folded, asks nothing, reads once on open.
                    api = Api()
                    context, page, errors = _open(browser, site, width, height, theme, api, remembered="0")
                    _sidebar_open(page, width)
                    toggle = page.locator("#historyToggleButton")
                    assert api.lists == [], (theme, width, api.lists)
                    assert api.runs == 0, (theme, width)
                    assert toggle.get_attribute("aria-expanded") == "false"
                    assert page.locator("#historyList .history-row").count() == 0
                    assert page.locator("#historyList").is_hidden()
                    assert not _overflow(page), (theme, width, "remembered-folded")
                    toggle.click()
                    page.locator("#historyList .history-item").first.wait_for(state="visible", timeout=10_000)
                    page.wait_for_timeout(300)
                    assert api.lists == ["api/conversations?kind=chat&limit=20"], (theme, width, api.lists)
                    assert toggle.get_attribute("aria-expanded") == "true"
                    assert page.locator("#historyList .history-item").count() == 20
                    assert page.evaluate("localStorage.getItem('%s')" % KEY) == "1"
                    assert not _overflow(page), (theme, width, "remembered-opened")
                    assert not errors, errors
                    observed.append((theme, width, len(api.lists), api.runs))
                    context.close()
        finally:
            browser.close()
    assert len(observed) == 20


@pytest.mark.skipif(sync_playwright is None, reason="playwright not installed")
def test_more_rows_load_on_demand_and_the_external_group_is_read_only_when_opened(site):
    api = Api()
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            context, page, errors = _open(browser, site, 1440, 950, "light", api, remembered="1")
            page.locator("#historyList .history-item").first.wait_for(state="visible", timeout=10_000)
            assert api.lists == ["api/conversations?kind=chat&limit=20"]
            assert page.locator("#historyList .history-item").count() == 20
            # #9612 cap: only the first three drawn rows show at once, so the
            # section more row reveals every drawn row (the pagination button
            # is a drawn row too) before the next page can be asked for.
            page.locator("#historyList .sidebar-sections-more-row button").click()
            page.locator("#historyList .history-more-button").click()
            page.wait_for_function("document.querySelectorAll('#historyList .history-item').length === 40", timeout=10_000)
            assert api.lists[-1] == "api/conversations?kind=chat&limit=20&cursor=c20"
            # The external AI work group stays unread until it is opened, then reads one page.
            assert not [url for url in api.lists if "kind=tool" in url]
            page.locator("#historyList details.history-tool-requests > summary").click()
            page.wait_for_function(
                "document.querySelectorAll('#historyList details.history-tool-requests .history-item').length === 20",
                timeout=10_000)
            assert [url for url in api.lists if "kind=tool" in url] == ["api/conversations?kind=tool&limit=20"]
            assert not errors, errors
            context.close()
        finally:
            browser.close()


@pytest.mark.skipif(sync_playwright is None, reason="playwright not installed")
def test_the_choice_is_remembered_and_a_blocked_storage_still_works(site):
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            # Opened last time: the page starts opened and reads once.
            api = Api()
            context, page, errors = _open(browser, site, 1440, 950, "light", api, remembered="1")
            page.locator("#historyList .history-item").first.wait_for(state="visible", timeout=10_000)
            assert len(api.lists) == 1 and page.locator("#historyToggleButton").get_attribute("aria-expanded") == "true"
            page.locator("#historyToggleButton").click()  # fold it: remembered as folded
            assert page.evaluate("localStorage.getItem('%s')" % KEY) == "0"
            before = len(api.lists)
            page.reload(wait_until="domcontentloaded")
            page.wait_for_timeout(1200)
            assert len(api.lists) == before and page.locator("#historyToggleButton").get_attribute("aria-expanded") == "false"
            context.close()
            # Storage refuses everything: no remembered choice can be read, so
            # the #9612 expanded default applies and reads once; folding in-page
            # still works (the write fails silently) and asks for nothing more.
            api = Api()
            context, page, errors = _open(browser, site, 1440, 950, "light", api, storage_broken=True)
            page.locator("#historyList .history-item").first.wait_for(state="visible", timeout=10_000)
            assert api.lists == ["api/conversations?kind=chat&limit=20"]
            assert page.locator("#historyToggleButton").get_attribute("aria-expanded") == "true"
            page.locator("#historyToggleButton").click()
            page.wait_for_timeout(300)
            assert page.locator("#historyToggleButton").get_attribute("aria-expanded") == "false"
            assert len(api.lists) == 1
            assert not errors, errors
            context.close()
        finally:
            browser.close()


@pytest.mark.skipif(sync_playwright is None, reason="playwright not installed")
def test_same_account_recheck_reads_the_first_page_exactly_once(site):
    api = SwitchableApi()
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            context, page, errors = _open(browser, site, 1440, 950, "light", api, remembered="1")
            page.locator("#historyList .history-item").first.wait_for(state="visible", timeout=10_000)
            assert api.lists == ["api/conversations?kind=chat&limit=20"]
            _recheck(page)
            page.wait_for_timeout(900)
            assert api.lists == ["api/conversations?kind=chat&limit=20"], api.lists
            assert "첫째 전용 대화" in page.locator("#historyList").inner_text()
            assert not errors, errors
            context.close()
        finally:
            browser.close()


@pytest.mark.skipif(sync_playwright is None, reason="playwright not installed")
def test_account_switch_clears_the_list_and_reads_for_the_new_account(site):
    api = SwitchableApi()
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            context, page, errors = _open(browser, site, 1440, 950, "light", api, remembered="1")
            page.locator("#historyList .history-item").first.wait_for(state="visible", timeout=10_000)
            assert api.lists == ["api/conversations?kind=chat&limit=20"]
            assert "첫째 전용 대화" in page.locator("#historyList").inner_text()
            assert "첫째 프로젝트" in page.locator("#projectsList").inner_text()
            # Another tab signed in with the other account; this tab only rechecks.
            api.user = {"email": "second@example.local", "name": "둘째 사용자"}
            _recheck(page)
            page.wait_for_function(
                "() => document.getElementById('historyList').textContent.includes('둘째 전용 대화')",
                timeout=10_000)
            page.wait_for_timeout(300)
            assert api.lists == ["api/conversations?kind=chat&limit=20",
                                 "api/conversations?kind=chat&limit=20"], api.lists
            history_text = page.locator("#historyList").inner_text()
            assert "둘째 전용 대화" in history_text
            assert "첫째 전용 대화" not in history_text
            projects_text = page.locator("#projectsList").inner_text()
            assert "둘째 프로젝트" in projects_text
            assert "첫째 프로젝트" not in projects_text
            assert not errors, errors
            context.close()
        finally:
            browser.close()


@pytest.mark.skipif(sync_playwright is None, reason="playwright not installed")
def test_account_switch_during_first_read_never_draws_the_old_account():
    api = DelayedSwitchableApi()
    _DelayedApiHandler.api = api
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(_DelayedApiHandler, directory=str(STATIC)))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    site = f"http://127.0.0.1:{server.server_port}/index.html"
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            try:
                context = browser.new_context(viewport={"width": 1440, "height": 950}, reduced_motion="reduce")
                context.add_init_script(
                    "try { if (!sessionStorage.getItem('__seeded')) { localStorage.setItem('%s', '1'); "
                    "sessionStorage.setItem('__seeded', '1'); } } catch (e) {}" % KEY)
                page = context.new_page()
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.goto(site + "?theme=light", wait_until="domcontentloaded")
                page.wait_for_function(
                    "() => document.getElementById('historySection') && !document.getElementById('historySection').hidden",
                    timeout=15_000)
                page.wait_for_timeout(500)
                for _ in range(100):
                    if api.chat_requests >= 1:
                        break
                    page.wait_for_timeout(100)
                assert api.chat_requests == 1
                assert "첫째 전용 대화" not in page.locator("#historyList").inner_text()
                # The other account signs in while the first read is still out.
                api.user = {"email": "second@example.local", "name": "둘째 사용자"}
                _recheck(page)
                page.wait_for_function(
                    "() => document.getElementById('historyList').textContent.includes('둘째 전용 대화')",
                    timeout=10_000)
                assert api.chat_requests == 2, api.chat_requests
                # The held answer arrives late; it must not draw over the new list.
                api.release_first.set()
                page.wait_for_timeout(900)
                history_text = page.locator("#historyList").inner_text()
                assert "둘째 전용 대화" in history_text
                assert "첫째 전용 대화" not in history_text
                assert api.lists == ["api/conversations?kind=chat&limit=20",
                                     "api/conversations?kind=chat&limit=20"], api.lists
                assert not errors, errors
                context.close()
            finally:
                api.release_first.set()
                browser.close()
    finally:
        api.release_first.set()
        server.shutdown()
        thread.join(timeout=5)

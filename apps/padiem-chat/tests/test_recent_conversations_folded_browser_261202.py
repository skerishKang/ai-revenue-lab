"""최근 대화는 접힌 채로 시작하고, 펼칠 때 한 페이지(20개)씩 읽는다 — 실제 index.html·실제 JS(2026-12-02).

Playwright가 없으면 건너뛴다. 모든 시험은 정해진 횟수의 로드와 클릭으로 끝난다. 접힌 첫 화면의 목록
요청은 0번, 펼치면 1번이다. 5개 테마와 390·1440 폭을 모두 돌고, ``RECENT_CAPTURE_DIR``가 있으면 접힘·펼침
두 장만 저장한다.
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
def test_every_theme_and_width_starts_folded_with_no_list_request_and_opens_with_one(site):
    capture = os.environ.get("RECENT_CAPTURE_DIR")
    observed = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            for theme in THEMES:
                for width, height in WIDTHS:
                    api = Api()
                    context, page, errors = _open(browser, site, width, height, theme, api)
                    _sidebar_open(page, width)
                    toggle = page.locator("#historyToggleButton")
                    # Folded first screen: the heading is there, nothing was asked, nothing is drawn.
                    assert api.lists == [], (theme, width, api.lists)
                    assert api.runs == 0, (theme, width)
                    assert toggle.get_attribute("aria-expanded") == "false"
                    assert page.locator("#historyList .history-row").count() == 0
                    assert page.locator("#historyList").is_hidden()
                    assert not _overflow(page), (theme, width, "folded")
                    if capture and theme == "padiem-glass" and width == 1440:
                        page.locator("#sidebar").screenshot(path=str(Path(capture) / "recent-folded-1440.png"))
                    # Opening reads one first page of twenty chat conversations.
                    toggle.click()
                    page.locator("#historyList .history-item").first.wait_for(state="visible", timeout=10_000)
                    page.wait_for_timeout(300)
                    assert api.lists == ["api/conversations?kind=chat&limit=20"], (theme, width, api.lists)
                    assert toggle.get_attribute("aria-expanded") == "true"
                    assert page.locator("#historyList .history-item").count() == 20
                    assert page.locator("#historyList .history-more-row").count() == 1
                    assert page.locator("#historyList details.history-tool-requests").count() == 1
                    assert page.evaluate("localStorage.getItem('%s')" % KEY) == "1"
                    assert not _overflow(page), (theme, width, "opened")
                    assert not errors, errors
                    if capture and theme == "padiem-glass" and width == 1440:
                        page.locator("#sidebar").screenshot(path=str(Path(capture) / "recent-expanded-1440.png"))
                    observed.append((theme, width, len(api.lists), api.runs))
                    context.close()
        finally:
            browser.close()
    assert len(observed) == 10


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
            # Storage refuses everything: starts folded, still opens and reads.
            api = Api()
            context, page, errors = _open(browser, site, 1440, 950, "light", api, storage_broken=True)
            assert api.lists == [] and page.locator("#historyToggleButton").get_attribute("aria-expanded") == "false"
            page.locator("#historyToggleButton").click()
            page.locator("#historyList .history-item").first.wait_for(state="visible", timeout=10_000)
            assert len(api.lists) == 1
            assert not errors, errors
            context.close()
        finally:
            browser.close()

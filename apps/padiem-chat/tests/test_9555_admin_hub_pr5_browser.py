"""#9555 PR-5 — 허브 페이지 중복 정리 계약 (실제 브라우저, 정적 서버 + API 대역).

1. 페이지 제목은 머리(h1)에 한 번만 있다. 본문에 같은 이름의 소제목이 없다.
2. 패널별 다시 읽기 단추는 없다(대표 결정 2026-12-11). 머리 새로고침
   아이콘 하나("새로고침")가 지금 보고 있는 탭·페이지를 다시 읽는다.
3. 알림 채널 페이지에서는 새로고침 아이콘이 알림 상태를 다시 읽는다.
4. 운영센터 받은함이 비면 빈 공간이 아니라 안내 한 줄 행을 보인다.
"""
from __future__ import annotations

import http.server
import json
import threading
from pathlib import Path

import pytest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

STATIC = Path(__file__).resolve().parents[1] / "static"
ADMIN_SESSION = {"ok": True, "authenticated": True, "role": "ADMIN",
                 "capabilities": {"admin_hub": True, "chat_admin": True}}
PAGE_TITLES = {"overview": "개요", "ops": "운영센터", "alerts": "알림 채널",
               "pc": "PC", "audit": "감사 기록"}
RELOAD_NAMES = {"refreshBtn": "새로고침"}
REMOVED_RELOAD_IDS = (
    "opsReload", "opsMembersReload", "opsScoresReload", "opsJournalReload",
    "opsNewsReload", "opsAlertReload", "opsAuditReload",
)
EMPTY_INBOX_TEXT = "아직 받은 의견이 없습니다."
LONG_BODY = "긴의견본문입니다" * 25 + " " + "token" * 40
LONG_CHAT_ITEM = {"id": "fb_0000000000000000000000000000aa01", "body": LONG_BODY,
                  "screen": None, "status": "new",
                  "created_at": "2026-11-19T03:00:00.000Z",
                  "updated_at": "2026-11-19T03:00:00.000Z", "fixed_version": 0,
                  "unread_fixed": False, "unread_ops_replies": 0, "replies": [],
                  "news": None, "sender_label": "••••9f3d", "is_ai_tester": True,
                  "sender_display": "QA 테스터", "sender_user_id": "u1"}
LONG_SITE_ITEM = {"id": "site_fb_0001", "body": LONG_BODY, "status": "new",
                  "created_at": "2026-11-19T03:00:00.000Z",
                  "updated_at": "2026-11-19T03:00:00.000Z",
                  "site": "homepage", "external_feedback_id": 12345,
                  "external_status": "접수됨", "external_is_ai_customer": False,
                  "external_title": "title" * 40,
                  "external_category": "category" * 25,
                  "external_append": "덧붙임" + LONG_BODY, "ops_memo": None}
LONG_SITES = ["lovetree", "chat", "homepage", "bookai", "cgi", "council", "narabid"]


class _Server:
    def __init__(self):
        class Handler(http.server.SimpleHTTPRequestHandler):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, directory=str(STATIC), **kwargs)

            def log_message(self, *args):
                pass

        self.web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.web.serve_forever, daemon=True).start()

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.web.server_address[1]}/admin.html"

    def shutdown(self):
        self.web.shutdown()

    def stub(self, page, long_items=False):
        self.calls = []

        def handle(route):
            self.calls.append(route.request.url)
            path = route.request.url.split("?")[0]

            def send(body, status=200):
                route.fulfill(status=status, content_type="application/json",
                              body=json.dumps(body))

            if path.endswith("/api/admin/session"):
                send(ADMIN_SESSION)
            elif path.endswith("/api/admin/feedback"):
                items = [LONG_CHAT_ITEM] if long_items else []
                send({"ok": True, "feedback": items, "next_cursor": None})
            elif path.endswith("/api/admin/site-feedback"):
                items = [LONG_SITE_ITEM] if long_items else []
                sites = LONG_SITES if long_items else []
                send({"ok": True, "feedback": items, "next_cursor": None, "sites": sites})
            else:
                send({"ok": True, "channels": [], "devices": [], "feedback": [],
                      "sites": [], "history": [], "items": [], "members": [],
                      "news": [], "journals": [], "scores": []})

        page.route("**/api/admin/**", handle)
        page.route("**/admin-config.js", lambda route: route.fulfill(
            status=200, content_type="application/javascript",
            body='window.PADIEM_ADMIN_CONFIG='
                 '{b66AdminOrigin:"https://b66.example.test"};'))


@pytest.mark.skipif(sync_playwright is None, reason="playwright is not installed")
def test_hub_pages_have_one_title_and_only_the_refresh_icon():
    server = _Server()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            server.stub(page)
            for page_id, title in PAGE_TITLES.items():
                page.goto(server.base + ("#" + page_id if page_id != "overview" else ""),
                          wait_until="domcontentloaded", timeout=30000)
                page.wait_for_selector("#adminContent:not([hidden])", timeout=15000)
                page.wait_for_timeout(400)
                seen = page.evaluate("""(title) => {
                  const headings = [...document.querySelectorAll('h1, h2')]
                    .map((el) => el.textContent.trim());
                  const names = {};
                  for (const id of %s) {
                    const el = document.getElementById(id);
                    names[id] = el ? (el.getAttribute('aria-label') || el.textContent.trim()) : null;
                  }
                  return {
                    h1: document.querySelector('h1')?.textContent.trim(),
                    titleCount: headings.filter((text) => text === title).length,
                    names,
                  };
                }""" % json.dumps(list(RELOAD_NAMES)), title)
                assert seen["h1"] == title, page_id
                assert seen["titleCount"] == 1, (page_id, seen)
                assert seen["names"] == RELOAD_NAMES, (page_id, seen["names"])
                removed = page.evaluate("""(ids) => ids.filter(
                    (id) => document.getElementById(id) !== null)""",
                    REMOVED_RELOAD_IDS)
                assert removed == [], (page_id, removed)
            browser.close()
    finally:
        server.shutdown()


@pytest.mark.skipif(sync_playwright is None, reason="playwright is not installed")
def test_empty_inbox_shows_one_line_notice_and_refresh_icon_reads_alerts():
    server = _Server()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            server.stub(page)
            page.goto(server.base + "#ops", wait_until="domcontentloaded", timeout=30000)
            page.wait_for_selector("#opsInboxList li", timeout=15000)
            rows = page.evaluate("""() => [...document.querySelectorAll('#opsInboxList li')]
              .map((el) => el.textContent.trim())""")
            assert rows == [EMPTY_INBOX_TEXT], rows
            page.goto(server.base + "#alerts", wait_until="domcontentloaded", timeout=30000)
            page.wait_for_selector("#alertsPanel:not([hidden])", timeout=15000)
            page.wait_for_timeout(400)
            before = sum(1 for url in server.calls if "/api/admin/ops-alerts" in url)
            page.locator("#refreshBtn").click()
            for _ in range(50):
                if sum(1 for url in server.calls
                       if "/api/admin/ops-alerts" in url) > before:
                    break
                page.wait_for_timeout(200)
            else:
                raise AssertionError("새로고침 아이콘이 알림 상태를 다시 읽지 않았다")
            browser.close()
    finally:
        server.shutdown()


@pytest.mark.skipif(sync_playwright is None, reason="playwright is not installed")
def test_hub_pages_do_not_overflow_at_390():
    server = _Server()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            for page_id in PAGE_TITLES:
                page = browser.new_page(viewport={"width": 390, "height": 844})
                server.stub(page)
                page.goto(server.base + ("#" + page_id if page_id != "overview" else ""),
                          wait_until="domcontentloaded", timeout=30000)
                page.wait_for_selector("#adminContent:not([hidden])", timeout=15000)
                page.wait_for_timeout(400)
                overflow = page.evaluate(
                    "document.documentElement.scrollWidth - document.documentElement.clientWidth")
                assert overflow <= 0, (page_id, overflow)
                page.close()
            browser.close()
    finally:
        server.shutdown()


MOBILE_FIT_JS = """() => {
  const rights = (sel) => [...document.querySelectorAll(sel)]
    .map((el) => Math.round(el.getBoundingClientRect().right * 10) / 10);
  return {
    docW: document.documentElement.scrollWidth,
    rows: rights('#opsInboxPane .ops-row'),
    selects: rights('#opsInboxPane .ops-status-select'),
    filters: rights('#opsCenterPanel .ops-filter-select'),
  };
}"""


@pytest.mark.skipif(sync_playwright is None, reason="playwright is not installed")
def test_inbox_cards_fit_mobile_widths_with_long_text():
    server = _Server()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            for width in (390, 360):
                page = browser.new_page(viewport={"width": width, "height": 844})
                server.stub(page, long_items=True)
                page.goto(server.base + "#ops", wait_until="domcontentloaded", timeout=30000)
                page.wait_for_selector("#opsInboxList .ops-row", timeout=15000)
                page.wait_for_timeout(400)
                for step in ("collapsed", "expanded"):
                    seen = page.evaluate(MOBILE_FIT_JS)
                    assert seen["docW"] <= width, (width, step, seen)
                    for group in ("rows", "selects", "filters"):
                        assert seen[group], (width, step, group, seen)
                        for right in seen[group]:
                            assert right <= width, (width, step, group, right, seen)
                    if step == "collapsed":
                        page.locator("#opsInboxList .ops-row-toggle").first.click()
                        page.wait_for_timeout(400)
                page.close()
            browser.close()
    finally:
        server.shutdown()

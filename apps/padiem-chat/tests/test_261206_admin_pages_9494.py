"""#9494 — 관리자 허브의 주제별 페이지 계약.

네 가지를 고정한다.

1. 해시(#overview·#ops·#alerts·#pc·#audit)로 해당 페이지만 열리고, 각 페이지의
   데이터는 그 페이지를 처음 열 때만 읽힌다(개요에서는 운영 호출 0건).
2. 로그인하지 않았거나 관리자가 아니면 왼쪽 관리 메뉴와 권한 상태 표시가 숨는다.
3. 받은함은 기본으로 목록만 보이고 메모·답글 입력칸은 펼쳤을 때만 보인다.
4. 기존 관리 버튼(답글·메모·상태·배포)은 같은 API를 같은 몸통으로 부른다.
"""
from __future__ import annotations

import http.server
import json
import re
import threading
from pathlib import Path

import pytest

from _support.pc_command_ops_route_source import admin_html

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

STATIC = Path(__file__).resolve().parents[1] / "static"
CHAT_ITEM = {
    "id": "fb_" + "a" * 32,
    "body": "채팅 의견 본문입니다.",
    "screen": None, "status": "new",
    "created_at": "2026-12-06T03:00:00.000Z",
    "updated_at": "2026-12-06T03:00:00.000Z",
    "fixed_version": 0, "unread_fixed": False, "unread_ops_replies": 0,
    "replies": [], "news": None,
    "sender_label": "••••9f3d", "sender_user_id": "usr_" + "b" * 32,
}
SITE_ITEM = {
    "id": "sf_" + "c" * 32, "site": "lovetree",
    "body": "사이트 의견 본문입니다.", "screen": None, "status": "new",
    "created_at": "2026-12-06T02:00:00.000Z",
    "updated_at": "2026-12-06T02:00:00.000Z", "ops_memo": "",
    "external_feedback_id": "101", "external_title": "제목",
    "external_category": "bug", "external_is_ai_customer": False,
    "external_status": "received", "external_append": None,
    "sender_label": "익명", "outbox": [],
}
ADMIN_SESSION = {"ok": True, "authenticated": True, "role": "ADMIN",
                 "capabilities": {"admin_hub": True, "chat_admin": True}}
GUEST_SESSION = {"ok": True, "authenticated": False, "role": None,
                 "capabilities": {}}
ROLLOUT = {"initialized": True, "revision": 7, "stage": "internal",
           "percent": 25, "stable": {"version": "0.3.0-rc1"},
           "target": {"version": "0.3.0-rc2", "sha256": "d" * 64},
           "groups": {name: {"total": 1, "updated": 0, "failed": 0, "rollback": 0}
                      for name in ("internal", "percentage", "remaining")}}


def test_markup_carries_the_pages_and_keeps_the_existing_menus():
    html = admin_html()
    for page in ("overview", "ops", "alerts", "pc", "audit"):
        assert f'data-admin-page="{page}"' in html, page
        assert f'href="#{page}"' in html, page
    # 기존 B14 모델 관리·키 슬롯 상태 메뉴는 그대로 남는다.
    assert 'href="./admin-models"' in html
    assert 'href="./credential-slots.html"' in html
    # 권한 확인 전에는 내용 칸이 숨은 채로 시작한다(첫 화면 깜빡임 방지).
    assert 'id="contentBody" hidden' in html
    assert 'id="adminNav" hidden' in html
    assert 'id="pcManagedPanel" hidden' in html


def _stub(page):
    page.route(re.compile(r".*/api/.*$"),
               lambda route, req: route.fulfill(
                   status=200, content_type="application/json", body="{}"))
    page.route(re.compile(r".*/api/admin/session$"),
               lambda route, req: route.fulfill(
                   status=200, content_type="application/json",
                   body=json.dumps(ADMIN_SESSION)))
    page.route(re.compile(r".*/api/admin/feedback(\?.*)?$"),
               lambda route, req: route.fulfill(
                   status=200, content_type="application/json",
                   body=json.dumps({"ok": True, "feedback": [CHAT_ITEM],
                                    "next_cursor": None})))
    page.route(re.compile(r".*/api/admin/feedback/.+$"),
               lambda route, req: route.fulfill(
                   status=200, content_type="application/json",
                   body=json.dumps({"ok": True, "feedback": CHAT_ITEM})))
    page.route(re.compile(r".*/api/admin/feedback/.+/replies$"),
               lambda route, req: route.fulfill(
                   status=201, content_type="application/json",
                   body=json.dumps({"ok": True, "feedback": CHAT_ITEM})))
    page.route(re.compile(r".*/api/admin/site-feedback(\?.*)?$"),
               lambda route, req: route.fulfill(
                   status=200, content_type="application/json",
                   body=json.dumps({"ok": True, "feedback": [SITE_ITEM],
                                    "next_cursor": None,
                                    "sites": ["lovetree"]})))
    page.route(re.compile(r".*/api/admin/site-feedback/.+$"),
               lambda route, req: route.fulfill(
                   status=200, content_type="application/json",
                   body=json.dumps({"ok": True, "feedback": SITE_ITEM})))
    page.route(re.compile(r".*/api/admin/ops-pc-versions$"),
               lambda route, req: route.fulfill(
                   status=200, content_type="application/json",
                   body=json.dumps({"ok": True, "rollout": ROLLOUT,
                                    "devices": []})))
    page.route(re.compile(r".*/api/admin/ops-pc-versions/.+$"),
               lambda route, req: route.fulfill(
                   status=200, content_type="application/json",
                   body=json.dumps({"ok": True})))
    page.route(re.compile(r".*/api/admin/ops-audit(\?.*)?$"),
               lambda route, req: route.fulfill(
                   status=200, content_type="application/json",
                   body=json.dumps({"ok": True, "audit": []})))
    page.route(re.compile(r".*/api/admin/ops-alerts$"),
               lambda route, req: route.fulfill(
                   status=200, content_type="application/json",
                   body=json.dumps({"ok": True, "configured": [],
                                    "pending": 0, "channels": []})))
    page.route(re.compile(r".*/api/pc/pairings$"),
               lambda route, req: route.fulfill(
                   status=200, content_type="application/json",
                   body=json.dumps({"ok": True, "links": []})))


def _guest_stub(page):
    page.route(re.compile(r".*/api/.*$"),
               lambda route, req: route.fulfill(
                   status=200, content_type="application/json", body="{}"))
    page.route(re.compile(r".*/api/admin/session$"),
               lambda route, req: route.fulfill(
                   status=200, content_type="application/json",
                   body=json.dumps(GUEST_SESSION)))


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


@pytest.mark.skipif(sync_playwright is None, reason="playwright is not installed")
def test_hash_opens_the_page_and_only_that_page_reads_its_data():
    server = _Server()
    calls: list[str] = []
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            _stub(page)
            page.on("request", lambda req: calls.append(req.url))
            page.goto(server.base + "#overview", wait_until="domcontentloaded",
                      timeout=30000)
            page.wait_for_selector("#adminContent:not([hidden])", timeout=15000)
            page.wait_for_selector("#adminNav:not([hidden])", timeout=15000)
            page.wait_for_selector("#pageOverview:not([hidden])", timeout=15000)
            page.wait_for_timeout(700)
            assert page.locator("#pageOps").is_hidden()
            ops_reads = [url for url in calls if any(key in url for key in (
                "/api/admin/feedback", "/api/admin/site-feedback",
                "/api/admin/ops-pc-versions", "/api/admin/ops-audit",
                "/api/admin/ops-alerts"))]
            assert ops_reads == [], ops_reads[:3]
            # 메뉴에서 운영센터로 이동하면 그때 받은함을 읽는다.
            page.click('[data-admin-link="ops"]')
            page.wait_for_selector("#pageOps:not([hidden])", timeout=15000)
            page.wait_for_selector("#opsInboxList .ops-row", timeout=15000)
            assert page.locator("#pageOverview").is_hidden()
            assert any("/api/admin/feedback" in url for url in calls)
            assert not any("/api/admin/ops-audit" in url for url in calls)
            # 해시로 PC 페이지를 열면 그때 PC 현황·계약 목록을 읽는다.
            page.evaluate("() => { window.location.hash = '#pc'; }")
            page.wait_for_selector("#pagePc:not([hidden])", timeout=15000)
            page.wait_for_function(
                "() => !document.getElementById('opsPcVersionsReload').disabled",
                timeout=15000)
            page.wait_for_selector("#pcManagedList li", timeout=15000)
            assert any("/api/admin/ops-pc-versions" in url for url in calls)
            assert any("/api/pc/pairings" in url for url in calls)
            page.evaluate("() => { window.location.hash = '#audit'; }")
            page.wait_for_selector("#pageAudit:not([hidden])", timeout=15000)
            page.wait_for_selector("#opsAuditBody tr", timeout=15000)
            assert any("/api/admin/ops-audit" in url for url in calls)
            page.evaluate("() => { window.location.hash = '#alerts'; }")
            page.wait_for_selector("#pageAlerts:not([hidden])", timeout=15000)
            page.wait_for_timeout(400)
            assert any("/api/admin/ops-alerts" in url for url in calls)
            browser.close()
    finally:
        server.shutdown()


@pytest.mark.skipif(sync_playwright is None, reason="playwright is not installed")
def test_no_permission_hides_the_menu_and_the_role_status():
    server = _Server()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            guest = browser.new_page(viewport={"width": 1440, "height": 900})
            _guest_stub(guest)
            guest.goto(server.base, wait_until="domcontentloaded", timeout=30000)
            guest.wait_for_selector("#gatePanel:not([hidden])", timeout=15000)
            # #9555 PR1: 옛 roleBadge(머리띠 칩)는 없다. 권한 표시는 왼쪽 아래
            # roleCaption 하나로 옮겼다. 게스트에서는 그 표시도 숨는다.
            hidden = guest.evaluate(
                "() => ({nav: document.getElementById('adminNav').hidden,"
                " badge: document.getElementById('roleBadge'),"
                " caption: document.getElementById('roleCaption').hidden,"
                " captionVisible: (() => { const e = document.getElementById('roleCaption');"
                " return !!(e && !e.hidden && e.offsetParent !== null); })(),"
                " navDisplay: getComputedStyle(document.getElementById('adminNav')).display,"
                " content: document.getElementById('adminContent').hidden,"
                " body: document.getElementById('contentBody').hidden})")
            assert hidden == {"nav": True, "badge": None, "caption": True,
                              "captionVisible": False,
                              "navDisplay": "none", "content": True,
                              "body": False}, hidden
            admin = browser.new_page(viewport={"width": 1440, "height": 900})
            _stub(admin)
            admin.goto(server.base + "#overview", wait_until="domcontentloaded",
                       timeout=30000)
            admin.wait_for_selector("#adminContent:not([hidden])", timeout=15000)
            admin.wait_for_selector("#adminNav:not([hidden])", timeout=15000)
            shown = admin.evaluate(
                "() => ({nav: document.getElementById('adminNav').hidden,"
                " badge: document.getElementById('roleBadge'),"
                " caption: document.getElementById('roleCaption').hidden,"
                " captionVisible: (() => { const e = document.getElementById('roleCaption');"
                " return !!(e && !e.hidden && e.offsetParent !== null); })(),"
                " captionText: document.getElementById('roleCaption').textContent})")
            assert shown == {"nav": False, "badge": None, "caption": False,
                             "captionVisible": True,
                             "captionText": "ADMIN · 관리자"}, shown
            browser.close()
    finally:
        server.shutdown()


@pytest.mark.skipif(sync_playwright is None, reason="playwright is not installed")
def test_inbox_rows_start_collapsed_and_expand_on_click():
    server = _Server()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            _stub(page)
            page.goto(server.base + "#ops", wait_until="domcontentloaded",
                      timeout=30000)
            page.wait_for_selector("#opsInboxList .ops-row", timeout=15000)
            page.wait_for_function(
                "() => document.querySelectorAll('#opsInboxList .ops-row').length >= 2",
                timeout=15000)
            chat = page.locator(f'.ops-row[data-feedback-id="{CHAT_ITEM["id"]}"]')
            site = page.locator(f'.ops-row[data-feedback-id="{SITE_ITEM["id"]}"]')
            assert chat.locator('[aria-label="답글 입력"]').is_hidden()
            assert site.locator('[aria-label="운영 메모 입력"]').is_hidden()
            assert site.locator('[aria-label="고객에게 보일 답글 입력"]').is_hidden()
            # 목록(본문)은 접힌 채로도 보인다.
            assert chat.locator(".ops-row-body").is_visible()
            chat.locator(".ops-row-toggle").click()
            chat.locator('[aria-label="답글 입력"]').wait_for(state="visible",
                                                             timeout=5000)
            site.locator(".ops-row-toggle").click()
            site.locator('[aria-label="운영 메모 입력"]').wait_for(
                state="visible", timeout=5000)
            chat.locator(".ops-row-toggle").click()
            chat.locator('[aria-label="답글 입력"]').wait_for(state="hidden",
                                                             timeout=5000)
            browser.close()
    finally:
        server.shutdown()


@pytest.mark.skipif(sync_playwright is None, reason="playwright is not installed")
def test_existing_admin_buttons_keep_their_apis():
    server = _Server()
    chat_id = CHAT_ITEM["id"]
    site_id = SITE_ITEM["id"]
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            _stub(page)
            page.goto(server.base + "#ops", wait_until="domcontentloaded",
                      timeout=30000)
            page.wait_for_function(
                "() => document.querySelectorAll('#opsInboxList .ops-row').length >= 2",
                timeout=15000)
            chat = page.locator(f'.ops-row[data-feedback-id="{chat_id}"]')
            site = page.locator(f'.ops-row[data-feedback-id="{site_id}"]')
            # 답글 보내기 — 같은 POST .../replies, 같은 몸통.
            chat.locator(".ops-row-toggle").click()
            chat.locator('[aria-label="답글 입력"]').fill("고객 답글입니다")
            with page.expect_request(
                    re.compile(r".*/api/admin/feedback/.+/replies$")) as reply:
                chat.locator("button", has_text="답글 달기").click()
            assert reply.value.method == "POST"
            assert reply.value.url.endswith(
                "/api/admin/feedback/" + chat_id + "/replies")
            assert json.loads(reply.value.post_data) == {"body": "고객 답글입니다"}
            # 상태 바꾸기 — 같은 PATCH /api/admin/feedback/<id>.
            with page.expect_request(
                    re.compile(r".*/api/admin/feedback/[^/]+$")) as status:
                chat.locator(".ops-status-select").select_option("fixed")
            assert status.value.method == "PATCH"
            assert status.value.url.endswith("/api/admin/feedback/" + chat_id)
            assert json.loads(status.value.post_data) == {"status": "fixed"}
            # 사이트 의견 운영 메모 — 같은 PATCH /api/admin/site-feedback/<id>.
            site.locator(".ops-row-toggle").click()
            site.locator('[aria-label="운영 메모 입력"]').fill("내부 메모입니다")
            with page.expect_request(
                    re.compile(r".*/api/admin/site-feedback/[^/]+$")) as memo:
                site.locator("button", has_text="메모 저장").click()
            assert memo.value.method == "PATCH"
            assert memo.value.url.endswith("/api/admin/site-feedback/" + site_id)
            assert json.loads(memo.value.post_data) == {"ops_memo": "내부 메모입니다"}
            # 배포 멈춤 — 같은 POST /api/admin/ops-pc-versions/rollout.
            page.evaluate("() => { window.location.hash = '#pc'; }")
            page.wait_for_selector("#opsPcRollout:not([hidden])", timeout=15000)
            with page.expect_request(
                    re.compile(r".*/api/admin/ops-pc-versions/rollout$")) as rollout:
                page.locator("#opsPcRolloutPause").click()
            assert rollout.value.method == "POST"
            assert json.loads(rollout.value.post_data) == {
                "action": "pause", "percent": 25, "revision": 7,
                "target_sha256": "d" * 64}
            browser.close()
    finally:
        server.shutdown()

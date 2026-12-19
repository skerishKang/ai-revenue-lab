"""운영센터 받은함 다듬기 (#1212 지적) — 역할별 이름 가림, 회원 보기 연결,
거르기 드롭다운 라벨, 설명 문장·머리 간격.

서버 시험은 test_9555_view_only_admin과 같은 실물 앱 하네스(기억 속 D1 +
역할 지정)를 쓴다. 브라우저 시험은 정적 서버 + API 스텁(test_9555_admin_hub_pr5_browser
패턴)이다.
"""
from __future__ import annotations

import asyncio
import http.server
import json
import re
import sqlite3
import threading
from pathlib import Path

import httpx
import pytest

from app.auth import SESSION_COOKIE, create_session_token
from app.config import Settings
from app.d1_sqlite import SqliteD1
from app.history import _user_id
from app.main import create_app
from app.platform_admin_roles import D1PlatformAdminRoleStore

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

BASE = "https://chat.example.test"
STATIC = Path(__file__).resolve().parents[1] / "static"

SUPER = _user_id("google-polish-super")
ADMINU = _user_id("google-polish-admin")
VIEW = _user_id("google-polish-view")
MEMBER = _user_id("google-polish-member")
SENDER_NAME = "정보원"
SENDER_EMAIL = "sender@example.test"


def _settings() -> Settings:
    return Settings.from_values(
        runtime_mode="mock",
        auth_mode="google",
        public_base_url=BASE,
        google_client_id="unit-test-client.apps.googleusercontent.com",
        google_client_secret="unit-test-secret",
        session_secret="opscenter-polish-fixture-secret-0000",
    )


class _AuthReadyStore:
    async def get_user(self, user_id):
        return None

    async def list_projects(self, user_id):
        return []


def _seed_db() -> sqlite3.Connection:
    db = sqlite3.connect(":memory:", isolation_level=None, timeout=30)
    db.row_factory = sqlite3.Row
    from _support.migrated_db_template import apply_copied_migrations as apply_migrations

    apply_migrations(db)
    db.execute("PRAGMA foreign_keys=OFF")
    for uid, subject in ((SUPER, "google-polish-super"), (ADMINU, "google-polish-admin"),
                         (VIEW, "google-polish-view"), (MEMBER, "google-polish-member")):
        db.execute(
            "INSERT INTO users (id,auth_provider,provider_subject,email,"
            "display_name,picture_url,created_at,updated_at) "
            "VALUES (?,'google',?,'fixture@example.test','','','','')", (uid, subject))
    db.execute("UPDATE users SET email=?, display_name=?, ai_tester=1 WHERE id=?",
               (SENDER_EMAIL, SENDER_NAME, MEMBER))
    db.execute(
        "INSERT INTO product_feedback (id, user_id, body, screen_json, status,"
        " created_day, created_at, updated_at) VALUES (?,?,'의견 본문입니다',NULL,'new',?,?,?)",
        ("fb_" + "ab" * 16, MEMBER, "2026-12-07",
         "2026-12-07T00:00:00Z", "2026-12-07T00:00:00Z"))
    db.execute(
        "INSERT INTO site_feedback (id, site, body, status, created_day, created_at,"
        " updated_at, external_is_ai_customer, external_account_name)"
        " VALUES (?,?,?,?,?,?,?,?,?)",
        ("sf_" + "cd" * 16, "lovetree", "사이트 의견입니다", "new", "2026-12-07",
         "2026-12-07T00:00:00Z", "2026-12-07T00:00:00Z", 1, "러브유저"))
    return db


def _app(db: sqlite3.Connection):
    d1 = SqliteD1(db)
    roles = D1PlatformAdminRoleStore(d1)
    asyncio.run(roles.assign(actor_user_id=SUPER, target_user_id=SUPER, role="SUPER_ADMIN"))
    asyncio.run(roles.assign(actor_user_id=SUPER, target_user_id=ADMINU, role="ADMIN"))
    asyncio.run(roles.assign(actor_user_id=SUPER, target_user_id=VIEW, role="VIEW_ONLY"))
    app = create_app(settings=_settings(), history_store=_AuthReadyStore(),
                     d1_binding=d1, platform_admin_role_store=roles)
    return app


def _ask(app, method: str, path: str, user_id: str):
    async def run():
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE)
        client.cookies.set(
            SESSION_COOKIE,
            create_session_token(_settings(), user_id, canonical_session_id=None),
            domain="chat.example.test")
        try:
            return await client.request(
                method, path,
                headers={"Origin": BASE, "Accept": "application/json"})
        finally:
            await client.aclose()
    return asyncio.run(run())


def test_super_and_admin_see_full_names_view_only_is_masked_without_raw():
    app = _app(_seed_db())
    for user_id in (SUPER, ADMINU):
        resp = _ask(app, "GET", "/api/admin/feedback", user_id)
        assert resp.status_code == 200
        item = resp.json()["feedback"][0]
        assert item["sender_display"] == SENDER_NAME
        assert item["sender_email"] == SENDER_EMAIL
    view = _ask(app, "GET", "/api/admin/feedback", VIEW)
    assert view.status_code == 200
    item = view.json()["feedback"][0]
    assert item["sender_display"] == "정*"
    assert item["sender_email"] == "se***@example.test"
    # View-only responses carry no raw identity values anywhere.
    assert SENDER_NAME not in view.text
    assert SENDER_EMAIL not in view.text
    # A later power-role read on the same app is never masked by the
    # earlier view-only read.
    again = _ask(app, "GET", "/api/admin/feedback", SUPER)
    assert again.json()["feedback"][0]["sender_display"] == SENDER_NAME
    assert again.json()["feedback"][0]["sender_email"] == SENDER_EMAIL


def test_site_feedback_names_follow_the_same_roles():
    app = _app(_seed_db())
    for user_id in (SUPER, ADMINU):
        resp = _ask(app, "GET", "/api/admin/site-feedback", user_id)
        assert resp.status_code == 200
        item = resp.json()["feedback"][0]
        assert item["sender_label"] == "러브유저 · AI 고객"
        assert item["external_account_name"] == "러브유저"
    view = _ask(app, "GET", "/api/admin/site-feedback", VIEW)
    assert view.status_code == 200
    item = view.json()["feedback"][0]
    assert item["sender_label"] == "러* · AI 고객"
    assert item["external_account_name"] == "러*"
    assert "러브유저" not in view.text


# --- browser part: static server + API stub -----------------------------------

CHAT_ITEM = {"id": "fb_" + "ab" * 16, "body": "의견 본문입니다", "screen": None,
             "status": "new", "created_at": "2026-12-11T09:00:00.000Z",
             "updated_at": "2026-12-11T09:00:00.000Z", "fixed_version": 0,
             "unread_fixed": False, "unread_ops_replies": 0, "replies": [],
             "news": None, "sender_label": "••••0001", "is_ai_tester": True,
             "sender_display": "정보원", "sender_email": "sender@example.test",
             "sender_user_id": "usr_polish_member_0001"}
MASKED_CHAT_ITEM = {**CHAT_ITEM, "sender_display": "정*",
                    "sender_email": "se***@example.test"}
MEMBER_DETAIL = {"id": "usr_polish_member_0001", "email": "sender@example.test",
                 "display_name": "정보원", "created_at": "2026-12-01T00:00:00.000Z",
                 "last_activity": "2026-12-11T00:00:00.000Z", "tier": "member",
                 "ai_tester": True, "feedback_count": 1, "conversation_count": 2,
                 "pc_link_count": 0, "feedback": []}


class _BrowserServer:
    def __init__(self, role: str):
        self.role = role
        self.calls: list[str] = []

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

    def stub(self, page):
        role = self.role
        calls = self.calls

        def handle(route):
            url = route.request.url
            calls.append(url)
            path = url.split("?")[0]

            def send(body, status=200):
                route.fulfill(status=status, content_type="application/json",
                              body=json.dumps(body))

            if path.endswith("/api/admin/session"):
                send({"ok": True, "authenticated": True, "role": role,
                      "capabilities": {"admin_hub": True, "chat_admin": True}})
            elif path.endswith("/api/admin/feedback"):
                item = MASKED_CHAT_ITEM if role == "VIEW_ONLY" else CHAT_ITEM
                send({"ok": True, "feedback": [item], "next_cursor": None, "total": 1})
            elif path.endswith("/api/admin/site-feedback"):
                send({"ok": True, "feedback": [], "next_cursor": None, "total": 0,
                      "sites": ["lovetree"]})
            elif re.search(r"/api/admin/members/[^/]+$", path):
                send({"ok": True, "member": MEMBER_DETAIL})
            else:
                send({"ok": True, "channels": [], "devices": [], "feedback": [],
                      "sites": [], "history": [], "items": [], "members": [],
                      "news": [], "journals": [], "scores": []})

        page.route("**/api/admin/**", handle)
        page.route("**/admin-config.js", lambda route: route.fulfill(
            status=200, content_type="application/javascript",
            body='window.PADIEM_ADMIN_CONFIG={b66AdminOrigin:"https://b66.example.test"};'))


def _open_ops(page, server: _BrowserServer, width: int):
    page.set_viewport_size({"width": width, "height": 1000})
    server.stub(page)
    page.goto(server.base + "#ops", wait_until="domcontentloaded", timeout=30000)
    page.wait_for_selector("#opsInboxList li.ops-row", timeout=15000)
    page.wait_for_timeout(400)


@pytest.mark.skipif(sync_playwright is None, reason="playwright is not installed")
def test_inbox_sender_opens_member_view_and_view_only_sees_plain_text():
    server = _BrowserServer("ADMIN")
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            page = browser.new_page()
            _open_ops(page, server, 1440)
            sender = page.locator(".ops-row-sender").first
            assert sender.evaluate("el => el.tagName") == "BUTTON"
            assert sender.inner_text() == "정보원"
            sender.click()
            page.wait_for_selector("#opsMemberDetail:not([hidden])", timeout=15000)
            detail = page.locator("#opsMemberDetail").inner_text()
            assert "정보원" in detail
            assert "sender@example.test" in detail
            assert any("/api/admin/members/usr_polish_member_0001" in url
                       for url in server.calls), server.calls
            assert page.locator("#opsMembersPane").is_visible()
            browser.close()
    finally:
        server.shutdown()

    server = _BrowserServer("VIEW_ONLY")
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            page = browser.new_page()
            _open_ops(page, server, 1440)
            page.wait_for_timeout(600)  # view-only lock applies after session read
            sender = page.locator(".ops-row-sender").first
            assert sender.evaluate("el => el.tagName") == "SPAN", \
                "보기 전용에게는 이름이 누를 수 없는 글자여야 합니다"
            assert sender.inner_text() == "정*"
            sender.click()
            page.wait_for_timeout(500)
            assert not any("/api/admin/members/usr_polish_member_0001" in url
                           for url in server.calls), server.calls
            assert page.locator("#opsMemberDetail").is_hidden()
            assert page.locator("#opsInboxPane").is_visible()
            browser.close()
    finally:
        server.shutdown()


@pytest.mark.skipif(sync_playwright is None, reason="playwright is not installed")
def test_inbox_filters_say_what_they_filter_and_fit_at_390():
    server = _BrowserServer("ADMIN")
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            page = browser.new_page()
            _open_ops(page, server, 390)
            both = page.evaluate("""() => {
              const pick = (id) => {
                const el = document.getElementById(id);
                const all = el.querySelector('option[value="all"]');
                const rect = el.getBoundingClientRect();
                return {
                  ariaLabel: el.getAttribute('aria-label') || '',
                  allText: all ? all.textContent : null,
                  selectedText: el.options[el.selectedIndex]?.textContent ?? null,
                  right: Math.round(rect.right * 10) / 10,
                  scrollW: el.scrollWidth, clientW: el.clientWidth,
                };
              };
              return {
                status: pick('opsStatusFilter'),
                source: pick('opsSourceFilter'),
                docOverflow: document.documentElement.scrollWidth
                  - document.documentElement.clientWidth,
                viewportW: document.documentElement.clientWidth,
              };
            }""")
            assert both["status"]["allText"] == "모든 상태", both
            assert both["status"]["selectedText"] == "모든 상태", both
            assert "상태" in both["status"]["ariaLabel"], both
            assert both["source"]["allText"] == "모든 사이트", both
            assert both["source"]["selectedText"] == "모든 사이트", both
            assert "출처" in both["source"]["ariaLabel"], both
            for pick in (both["status"], both["source"]):
                assert pick["right"] <= both["viewportW"] + 1, both
                assert pick["scrollW"] <= pick["clientW"] + 1, both
            assert both["docOverflow"] <= 0, both
            browser.close()
    finally:
        server.shutdown()


GAP_JS = """() => {
  const bottom = (sel) => {
    const el = document.querySelector(sel);
    return el ? el.getBoundingClientRect().bottom : null;
  };
  const top = (sel) => {
    const el = document.querySelector(sel);
    return el ? el.getBoundingClientRect().top : null;
  };
  return {
    descText: document.querySelector('[data-frame-desc]')?.textContent ?? null,
    introBottom: bottom('.intro'),
    opsPanelTop: top('#opsCenterPanel'),
    hubGridTop: top('#hubGrid'),
  };
}"""


@pytest.mark.skipif(sync_playwright is None, reason="playwright is not installed")
def test_ops_head_drops_its_description_sentence_and_matches_overview_gap():
    server = _BrowserServer("ADMIN")
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            for width in (1440, 390):
                page = browser.new_page()
                page.set_viewport_size({"width": width, "height": 1000})
                server.stub(page)
                page.goto(server.base + "#ops", wait_until="domcontentloaded", timeout=30000)
                page.wait_for_selector("#opsCenterPanel", timeout=15000)
                page.wait_for_timeout(400)
                ops = page.evaluate(GAP_JS)
                assert ops["descText"] == "", (width, ops)
                assert "받은 의견과 회원" not in (ops["descText"] or "")
                page.goto(server.base, wait_until="domcontentloaded", timeout=30000)
                page.wait_for_selector("#hubGrid", timeout=15000)
                page.wait_for_timeout(400)
                overview = page.evaluate(GAP_JS)
                ops_gap = ops["opsPanelTop"] - ops["introBottom"]
                overview_gap = overview["hubGridTop"] - overview["introBottom"]
                assert abs(ops_gap - overview_gap) <= 1, (width, ops, overview)
                page.close()
            browser.close()
    finally:
        server.shutdown()

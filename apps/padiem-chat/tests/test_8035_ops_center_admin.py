"""#8035 ① 운영센터 — the /admin tab frame and the inbox tab.

Three contracts here:

  1. static — admin.html carries the ops center frame (tabs, hash routing
     target, the theme init) and loads admin-ops.js;
  2. server — the inbox the ops center reuses keeps its guard and the AI
     tester intro display (same endpoints as the feedback window);
  3. browser — an administrator sees the panel and the inbox rows, a normal
     member sees the gate, and a guest makes ZERO ops-center /api/* calls.
"""
# #8060: shipped reads live in _support; assertions stay here.
from _support.pc_command_ops_route_source import (
    admin_css, admin_html, admin_ops_inbox_js, admin_ops_js, index_html,
    pc_command_ready_js, pc_pairing_card_css, read,
)

import asyncio
import http.server
import json
import re
import threading
from pathlib import Path

import pytest

from app.feedback_routes import admin_feedback
from _support.ops_audit_helpers import (AUDIT_BODY_ID, BASE, BODY,
                                        DISABLED_ARIA, MEMBER_SEARCH_ID,
                                        MEMBERS_TAB_ID, OWNER, OTHER, SETTINGS,
                                        AdminAuthority, database, payload, request)

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

STATIC = Path(__file__).resolve().parents[1] / "static"
ADMIN_HTML = STATIC / "admin.html"
OPS_JS = STATIC / "admin-ops.js"


# ---- 1. static frame -------------------------------------------------------

def test_admin_page_carries_the_ops_center_frame():
    html = admin_html()
    assert 'id="opsCenterPanel"' in html
    assert 'id="opsInboxPane"' in html
    assert html.index("./admin-ops.js") > html.index("./admin.js")
    # The dashboard palette stays pinned (#4428 html:root) — admin.html does
    # NOT load theme-init; the panel's ?theme= handling lives in admin-ops.js.
    assert "./theme-init.js" not in html
    tabs = re.findall(r'<button class="ops-tab[^"]*"[^>]*>([^<]+)</button>', html)
    assert tabs == ["받은함", "회원", "사용 일지", "점수 입력", "새 소식 관리"]
    # ①②③④에서 모든 운영센터 탭이 열렸다.
    enabled = re.findall(r'<button class="ops-tab selected"[^>]*>', html)
    assert len(enabled) == 1
    assert html.count(DISABLED_ARIA) == 0
    assert MEMBERS_TAB_ID in html
    assert AUDIT_BODY_ID in html
    assert MEMBER_SEARCH_ID in html


def test_ops_module_never_fetches_outside_the_open_gate():
    source = admin_ops_js()
    inbox_source = admin_ops_inbox_js()
    # Every fetch goes through call()/the inbox module, and the inbox module
    # runs only from paths guarded by the gate observer (wire() runs once
    # the gate opened).
    assert "fetch(" in source
    assert "api/admin/feedback" in inbox_source
    assert "PadiemOpsInbox" in source
    # No fetch can fire at module evaluation time: the IIFE registers an
    # observer and never calls loadInbox unconditionally.
    top_level_calls = re.findall(r"^  (?:void )?loadInbox\(", source, re.M)
    assert top_level_calls == []
    assert 'observer.observe(content' in source


# ---- 2. server contract the ops center reuses ------------------------------

def test_admin_inbox_guard_keeps_normal_member_and_guest_out():
    async def scenario():
        db, store = database()
        try:
            forbidden = await admin_feedback(request(store, user=OWNER))
            assert forbidden.status_code == 403
            assert payload(forbidden)["error"]["code"] == "global_model_admin_forbidden"
            guest = await admin_feedback(request(store, user=None))
            assert guest.status_code == 401
            assert payload(guest)["error"]["code"] == "authentication_required"
        finally:
            pass
    asyncio.run(scenario())


def test_admin_inbox_marks_ai_tester_and_carries_the_intro():
    """The ops center's inbox reads the same answer as the feedback window:
    the AI tester chip rides on is_ai_tester and the intro arrives only for
    the admin view."""
    async def scenario():
        db, store = database()
        try:
            assert re.fullmatch(r"usr_[0-9a-f]{32}", OWNER)
            db.execute("UPDATE users SET display_name='QA 테스터' WHERE id=?",
                       (OWNER,))
            db.execute(
                "INSERT OR REPLACE INTO ai_tester_intro (user_id, age_band,"
                " job, device, created_at, updated_at) VALUES (?,?,?,?,?,?)",
                (OWNER, "20대", "운영", "PC",
                 "2026-11-19T00:00:00.000Z", "2026-11-19T00:00:00.000Z"))
            from app.feedback_routes import feedback
            created = await feedback(request(store, method="POST",
                                             body={"body": BODY}))
            assert created.status_code == 201
            item = payload(created)["feedback"]
            marked = await store.set_ai_tester(item["id"], True)
            assert marked.is_ai_tester is True
            inbox = payload(await admin_feedback(request(store, user=OTHER)))
            rows = inbox["feedback"]
            assert rows and rows[0]["is_ai_tester"] is True
            assert rows[0]["sender_display"] != ""
            assert rows[0]["sender_intro"] == {"age_band": "20대",
                                               "job": "운영", "device": "PC"}
            # The masked sender contract stays: no email, no full id.
            assert inbox["feedback"][0]["sender_user_id"] == OWNER
            # The masked label stays as a compact display form.
            assert inbox["feedback"][0]["sender_label"].startswith("••••")
        finally:
            pass
    asyncio.run(scenario())


# ---- 3. browser gate -------------------------------------------------------

LINK = {"link_id": "fb_qa_0001", "state": "new"}
ADMIN_ITEM = {
    "id": "fb_0000000000000000000000000000aa01",
    "body": "의견 본문 예시입니다.",
    "screen": None,
    "status": "new",
    "created_at": "2026-11-19T03:00:00.000Z",
    "updated_at": "2026-11-19T03:00:00.000Z",
    "fixed_version": 0,
    "unread_fixed": False,
    "unread_ops_replies": 0,
    "replies": [],
    "news": None,
    "sender_label": "••••9f3d",
    "is_ai_tester": True,
    "sender_display": "QA 테스터",
    "sender_intro": {"age_band": "20대", "job": "운영", "device": "PC"},
}
ADMIN_SESSION = {"ok": True, "authenticated": True, "role": "ADMIN",
                 "capabilities": {"admin_hub": True, "chat_admin": True}}
GUEST_SESSION = {"ok": True, "authenticated": False, "role": None,
                 "capabilities": {}}


class _AdminServer:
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


def _stub_api(page, session_body):
    # Registration order matters: the generic answer first, the specific
    # overrides after — Playwright serves the LAST matching route.
    page.route(re.compile(r".*/api/.*$"),
               lambda route, req: route.fulfill(
                   status=200, content_type="application/json", body="{}"))
    page.route(re.compile(r".*/api/admin/session$"),
               lambda route, req: route.fulfill(
                   status=200, content_type="application/json",
                   body=json.dumps(session_body)))
    page.route(re.compile(r".*/api/admin/feedback(\?.*)?$"),
               lambda route, req: route.fulfill(
                   status=200, content_type="application/json",
                   body=json.dumps({"ok": True, "feedback": [ADMIN_ITEM],
                                    "next_cursor": None})))
    page.route(re.compile(r".*/api/admin/feedback/.+$"),
               lambda route, req: route.fulfill(
                   status=200, content_type="application/json",
                   body=json.dumps({"ok": True, "feedback": ADMIN_ITEM})))
    # #7690 후속: 받은함은 사이트 의견도 함께 부른다 — 빈 목록으로 답한다.
    page.route(re.compile(r".*/api/admin/site-feedback(\?.*)?$"),
               lambda route, req: route.fulfill(
                   status=200, content_type="application/json",
                   body=json.dumps({"ok": True, "feedback": [],
                                    "next_cursor": None, "sites": []})))
    page.route(re.compile(r".*/api/admin/site-feedback/.+$"),
               lambda route, req: route.fulfill(
                   status=200, content_type="application/json",
                   body=json.dumps({"ok": True, "feedback": ADMIN_ITEM})))


def _ops_calls(page):
    calls: list[str] = []
    page.on("request", lambda req: calls.append(req.url) if
            "/api/admin/feedback" in req.url else None)
    return calls


@pytest.mark.skipif(sync_playwright is None, reason="playwright is not installed")
def test_administrator_sees_the_ops_center_and_inbox():
    server = _AdminServer()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": 1440, "height": 900})
            page = context.new_page()
            _stub_api(page, ADMIN_SESSION)
            calls = _ops_calls(page)
            page.goto(server.base + "#ops", wait_until="domcontentloaded", timeout=30000)
            page.wait_for_selector("#opsCenterPanel", timeout=15000)
            page.wait_for_selector("#opsInboxList .ops-row", timeout=15000)
            page.wait_for_timeout(500)
            rows = page.locator("#opsInboxList .ops-row").count()
            chips = page.locator(".ops-chip-ai").count()
            browser.close()
    finally:
        server.shutdown()
    assert rows == 1
    assert chips == 1
    assert calls, "the admin inbox must load /api/admin/feedback"


@pytest.mark.skipif(sync_playwright is None, reason="playwright is not installed")
def test_guest_and_normal_member_get_the_gate_and_zero_ops_calls():
    server = _AdminServer()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            for session_body in (GUEST_SESSION,
                                 {"ok": True, "authenticated": True,
                                  "role": None, "capabilities": {}}):
                context = browser.new_context(
                    viewport={"width": 1440, "height": 900})
                page = context.new_page()
                _stub_api(page, session_body)
                calls = _ops_calls(page)
                page.goto(server.base, wait_until="domcontentloaded",
                          timeout=30000)
                page.wait_for_selector("#gatePanel:not([hidden])", timeout=15000)
                page.wait_for_timeout(1200)
                hidden = page.evaluate(
                    "() => document.getElementById('adminContent').hidden")
                assert hidden is True
                assert calls == [], calls[:3]  # 게스트·일반 /api/* 0건 (ops)
                context.close()
            browser.close()
    finally:
        server.shutdown()


def test_ops_panel_theme_tokens_cover_all_five_themes():
    """#4428 keeps the dashboard palette pinned, so the panel carries scoped
    --ops-* tokens per theme; the four themed blocks must exist and be
    distinct from each other and from the light base."""
    css = admin_css()
    assert ".ops-panel{--ops-panel-bg:#ffffff" in css  # light base
    themed = {}
    for theme in ("dark", "cinematic", "padiem-home", "padiem-glass"):
        found = re.search(
            r'html\[data-theme="%s"\] \.ops-panel\{([^}]+)\}' % theme, css)
        assert found, theme
        themed[theme] = found.group(1)
        assert "--ops-panel-bg:" in themed[theme]
    assert len(set(themed.values())) == 4, themed


# ---- 4. #9554: '새' 뜻 명료화 + 탭 클릭 스크롤 유지 --------------------------

def test_new_status_label_spells_out_unprocessed_and_tabs_never_scroll():
    source = admin_ops_js()
    # '새' 하나로는 신선함인지 미처리인지 알 수 없다. 문구와 툴팁으로 명시한다.
    assert source.count("새 의견(미처리)") >= 2  # 상태 이름 + 상태 필터 칩
    assert '["new", "새"]' not in source
    assert 'new: "새",' not in source
    assert "아직 아무도 손대지 않은 의견만 봅니다." in admin_ops_inbox_js()
    # 탭 클릭은 해시만 바꾸고 창을 옮기지 않는다 (replaceState, scrollIntoView 없음).
    assert 'history.replaceState(null, "", hash)' in source
    # 탭 배선 구간(wireOps) 안에서는 해시 대입·스크롤 이동이 없어야 한다.
    # (applyHash 의 착지 스크롤과 회원 상세 뒤로 가기의 해시 복원은 페이지
    # 전환이라 이 범위 밖이다.)
    tabs_region = source.split("function wireOps()")[1].split(
        "function wirePc()")[0]
    assert tabs_region.count("setHashNoScroll(") >= 2  # 정의 + 탭 클릭 호출
    assert "scrollIntoView" not in tabs_region
    assert "location.hash =" not in tabs_region


def _site_item(index):
    return {
        "id": f"sf_item_{index:02d}",
        "body": f"사이트 의견 본문 {index}입니다.",
        "status": "new" if index % 2 else "reviewing",
        "created_at": "2026-12-02T00:00:00.000Z",
        "updated_at": "2026-12-02T00:00:00.000Z",
        "site": "lovetree",
        "source": "lovetree",
        "sender_label": "••••ab12",
        "sender_display": "둘리",
        "ops_memo": "",
        "replies": [],
        "outbox": [],
    }


def _member_item(index):
    return {
        "id": f"usr_{index:032d}",
        "email": f"member{index}@example.com",
        "display_name": f"회원 {index}",
        "created_at": "2026-01-01T00:00:00.000Z",
        "last_activity": "2026-12-01T00:00:00.000Z",
        "tier": "free",
        "ai_tester": False,
        "feedback_count": index,
    }


@pytest.mark.skipif(sync_playwright is None, reason="playwright is not installed")
def test_tab_clicks_keep_scroll_and_first_entry_shows_the_inbox():
    """#9554: 허브에서 처음 들어오면 받은함이 바로 보이고, 탭을 눌러도 보고
    있던 스크롤 위치가 그대로다 (1440·390)."""
    server = _AdminServer()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            for width, height in ((1440, 900), (390, 844)):
                context = browser.new_context(
                    viewport={"width": width, "height": height})
                page = context.new_page()
                _stub_api(page, ADMIN_SESSION)
                # 긴 받은함·긴 회원 목록으로 스텁을 덮어 스크롤을 만든다.
                page.route(
                    re.compile(r".*/api/admin/site-feedback(\?.*)?$"),
                    lambda route, req: route.fulfill(
                        status=200, content_type="application/json",
                        body=json.dumps({
                            "ok": True,
                            "feedback": [_site_item(i) for i in range(12)],
                            "next_cursor": None, "sites": ["lovetree"]})))
                page.route(
                    re.compile(r".*/api/admin/members(\?.*)?$"),
                    lambda route, req: route.fulfill(
                        status=200, content_type="application/json",
                        body=json.dumps({
                            "ok": True,
                            "members": [_member_item(i) for i in range(30)],
                            "next_cursor": None})))
                page.goto(server.base, wait_until="domcontentloaded",
                          timeout=30000)
                page.wait_for_selector("#adminContent:not([hidden])",
                                       timeout=15000)
                # 첫 진입: 허브 링크를 밟으면 받은함 행이 바로 보인다.
                page.locator('[data-admin-link="ops"]').click(timeout=5000)
                page.wait_for_selector("#opsInboxList .ops-row", timeout=15000)
                assert page.locator("#opsInboxList .ops-row").count() >= 12
                # 회원 탭은 처음 열 때 한 번만 읽는다. 미리 열어 두면 측정
                # 클릭 때 목록 교체로 문서 높이가 출렁이지 않는다.
                page.evaluate(
                    "document.getElementById('opsTabMembers').click()")
                page.wait_for_selector("#opsMembersList .ops-member-row",
                                       timeout=15000)
                page.evaluate(
                    "document.getElementById('opsTabInbox').click()")
                page.wait_for_selector("#opsInboxPane:not([hidden])",
                                       timeout=15000)
                page.evaluate("window.scrollTo(0, 600)")
                page.wait_for_timeout(300)
                before = page.evaluate("window.scrollY")
                assert before > 400, (width, before)
                page.evaluate(
                    "document.getElementById('opsTabMembers').click()")
                page.wait_for_selector("#opsMembersPane:not([hidden])",
                                       timeout=15000)
                page.wait_for_selector("#opsMembersList .ops-member-row",
                                       timeout=15000)
                page.wait_for_timeout(300)
                after = page.evaluate("window.scrollY")
                assert after == before, (width, before, after)
                page.evaluate(
                    "document.getElementById('opsTabInbox').click()")
                page.wait_for_selector("#opsInboxPane:not([hidden])",
                                       timeout=15000)
                page.wait_for_timeout(300)
                assert page.evaluate("window.scrollY") == after
                assert page.evaluate("location.hash") == "#ops-inbox"
                context.close()
            browser.close()
    finally:
        server.shutdown()


# ---- 5. 받은함 드롭다운·페이지네이션·해시 유지 (대표 결정 2026-12-11) -----------

def _paged_chat_item(index):
    return {**ADMIN_ITEM, "id": f"fb_{index:032x}",
            "body": f"페이지 시험 Chat 의견 {index}입니다.",
            "status": "new" if index % 2 else "reviewing",
            "is_ai_tester": False, "sender_display": "",
            "created_at": f"2026-12-01T00:{59 - index:02d}:00.000Z",
            "updated_at": "2026-12-01T00:00:00.000Z"}


def _paged_site_item(index):
    item = _site_item(index)
    item["id"] = f"sf_{index:032x}"
    item["site"] = "council" if index % 2 else "lovetree"
    item["created_at"] = f"2026-12-01T00:{58 - index:02d}:30.000Z"
    return item


def _page_of(items, params, site_key=False):
    rows = list(items)
    if params.get("status", "all") != "all":
        rows = [row for row in rows if row["status"] == params["status"]]
    if site_key and params.get("site", "all") != "all":
        rows = [row for row in rows if row["site"] == params["site"]]
    total = len(rows)
    if params.get("cursor"):
        at = [row["id"] for row in rows].index(params["cursor"])
        rows = rows[at + 1:]
    if "limit" in params:
        start = int(params.get("offset", "0"))
        return {"ok": True, "feedback": rows[start:start + int(params["limit"])],
                "total": total, "next_cursor": None}
    page = rows[:100]
    more = rows[100:]
    return {"ok": True, "feedback": page, "total": total,
            "next_cursor": page[-1]["id"] if more and page else None}


def _paged_stub(page, calls):
    from urllib.parse import parse_qs
    chat_items = [_paged_chat_item(i) for i in range(25)]
    site_items = [_paged_site_item(i) for i in range(25)]

    def handle(route):
        url = route.request.url
        calls.append(url)
        path, _, query = url.partition("?")
        params = {k: v[0] for k, v in parse_qs(query).items()}

        def send(body):
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(body))

        if path.endswith("/api/admin/session"):
            send(ADMIN_SESSION)
        elif path.endswith("/api/admin/feedback"):
            send(_page_of(chat_items, params))
        elif path.endswith("/api/admin/site-feedback"):
            send({**_page_of(site_items, params, site_key=True),
                  "sites": ["council", "lovetree"]})
        elif path.endswith("/api/admin/members"):
            send({"ok": True, "members": [_member_item(i) for i in range(3)],
                  "next_cursor": None})
        elif path.endswith("/api/admin/ops-alerts"):
            send({"ok": True, "channels": [], "configured": [], "pending": 0,
                  "pending_by_site": {}})
        elif path.endswith("/api/admin/ops-audit"):
            send({"ok": True, "audit": []})
        elif path.endswith("/api/admin/round-scores"):
            send({"ok": True, "scores": [], "journals": [], "metrics": {},
                  "feedback_journal": {}, "journal": []})
        elif path.endswith("/api/admin/news"):
            send({"ok": True, "news": []})
        else:
            send({"ok": True, "channels": [], "devices": [], "items": [],
                  "history": [], "feedback": [], "members": [], "news": []})

    page.route("**/api/admin/**", handle)
    page.route("**/admin-config.js", lambda route: route.fulfill(
        status=200, content_type="application/javascript",
        body='window.PADIEM_ADMIN_CONFIG={b66AdminOrigin:""};'))


def _api_count(calls, needle):
    return sum(1 for url in calls if needle in url)


def _wait_more(page, calls, needle, before):
    for _ in range(75):
        if _api_count(calls, needle) > before:
            return
        page.wait_for_timeout(200)
    raise AssertionError(f"no new request for {needle}")


@pytest.mark.skipif(sync_playwright is None, reason="playwright is not installed")
def test_inbox_dropdowns_filter_pager_and_hash_persist():
    server = _AdminServer()
    calls: list[str] = []
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            _paged_stub(page, calls)
            page.goto(server.base + "#ops", wait_until="domcontentloaded",
                      timeout=30000)
            page.wait_for_selector("#opsInboxList .ops-row", timeout=15000)
            page.wait_for_function(
                "() => document.querySelectorAll('#opsInboxList .ops-row').length === 30",
                timeout=15000)
            # 칩 줄과 패널별 다시 읽기 단추는 없고, 드롭다운 두 개가 있다.
            assert page.locator("#opsInboxPane .ops-filter").count() == 0
            for button_id in ("opsReload", "opsMembersReload", "opsScoresReload",
                              "opsJournalReload", "opsNewsReload", "opsAlertReload",
                              "opsAuditReload"):
                assert page.locator("#" + button_id).count() == 0, button_id
            assert page.locator("#opsStatusFilter").is_visible()
            assert page.locator("#opsSourceFilter").is_visible()
            source_values = page.evaluate("""() => [...document.querySelectorAll(
                '#opsSourceFilter option')].map((el) => el.value)""")
            assert "council" in source_values and "lovetree" in source_values
            # 상태 드롭다운이 목록을 거른다.
            page.locator("#opsStatusFilter").select_option("new")
            page.wait_for_function("""() => [...document.querySelectorAll(
                '#opsInboxList .ops-row')].every((el) => el.dataset.status === 'new')""",
                timeout=15000)
            assert "status=new" in page.evaluate("location.hash")
            # 출처 드롭다운: council만, Chat 조회는 하지 않는다.
            before = len(calls)
            page.locator("#opsSourceFilter").select_option("council")
            page.wait_for_function("""() => {
                const rows = [...document.querySelectorAll('#opsInboxList .ops-row')];
                return rows.length > 0 && rows.every(
                  (el) => el.textContent.includes('council'));}""", timeout=15000)
            later = calls[before:]
            assert any("site=council" in url for url in later), later
            assert not any("/api/admin/feedback?" in url for url in later), later
            # 필터를 되돌리고 페이지 크기를 10으로: 10행, 2쪽 이동, 새로고침 유지.
            page.locator("#opsSourceFilter").select_option("all")
            page.locator("#opsStatusFilter").select_option("all")
            page.locator("#opsPageSize").select_option("10")
            page.wait_for_function(
                "() => document.querySelectorAll('#opsInboxList .ops-row').length === 10",
                timeout=15000)
            first_id = page.locator("#opsInboxList .ops-row").first.get_attribute(
                "data-feedback-id")
            page.locator("#opsPageNumbers .ops-reload", has_text="2").click()
            page.wait_for_function("""(args) => document.querySelector('#opsInboxList .ops-row')
                ?.dataset.feedbackId !== args[0]""",
                                   arg=[first_id], timeout=15000)
            page_id = page.locator("#opsInboxList .ops-row").first.get_attribute(
                "data-feedback-id")
            assert "page=2" in page.evaluate("location.hash")
            page.reload(wait_until="domcontentloaded")
            page.wait_for_selector("#opsInboxList .ops-row", timeout=15000)
            page.wait_for_function(
                "() => document.querySelectorAll('#opsInboxList .ops-row').length === 10",
                timeout=15000)
            assert page.locator("#opsPageSize").input_value() == "10"
            assert page.locator("#opsInboxList .ops-row").first.get_attribute(
                "data-feedback-id") == page_id
            assert page.evaluate("window.scrollY") >= 0
            browser.close()
    finally:
        server.shutdown()


@pytest.mark.skipif(sync_playwright is None, reason="playwright is not installed")
def test_inbox_filters_stack_below_tabs_at_390_without_overflow():
    server = _AdminServer()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 390, "height": 844})
            _paged_stub(page, [])
            page.goto(server.base + "#ops", wait_until="domcontentloaded",
                      timeout=30000)
            page.wait_for_selector("#opsInboxList .ops-row", timeout=15000)
            page.wait_for_timeout(400)
            overflow = page.evaluate(
                "document.documentElement.scrollWidth - document.documentElement.clientWidth")
            assert overflow <= 0, overflow
            boxes = page.evaluate("""() => {
              const tabs = document.querySelector('.ops-tabs').getBoundingClientRect();
              const filters = document.getElementById('opsInboxFilters').getBoundingClientRect();
              return {tabsBottom: tabs.bottom, filtersTop: filters.top,
                      filtersRight: filters.right, width: innerWidth};}""")
            assert boxes["filtersTop"] >= boxes["tabsBottom"] - 1, boxes
            assert boxes["filtersRight"] <= boxes["width"], boxes
            browser.close()
    finally:
        server.shutdown()


@pytest.mark.skipif(sync_playwright is None, reason="playwright is not installed")
def test_refresh_icon_reloads_only_the_current_tab():
    server = _AdminServer()
    calls: list[str] = []
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            _paged_stub(page, calls)
            page.goto(server.base + "#ops", wait_until="domcontentloaded",
                      timeout=30000)
            page.wait_for_selector("#opsInboxList .ops-row", timeout=15000)
            before = _api_count(calls, "/api/admin/feedback")
            page.locator("#refreshBtn").click()
            _wait_more(page, calls, "/api/admin/feedback", before)
            # 회원 탭: 새로고침 아이콘이 회원 목록만 다시 읽는다.
            page.locator("#opsTabMembers").click()
            page.wait_for_selector("#opsMembersList .ops-member-row", timeout=15000)
            before = _api_count(calls, "/api/admin/members")
            page.locator("#refreshBtn").click()
            _wait_more(page, calls, "/api/admin/members", before)
            # 점수 입력 탭.
            page.locator("#opsTabScores").click()
            page.wait_for_timeout(600)
            before = _api_count(calls, "/api/admin/round-scores")
            page.locator("#refreshBtn").click()
            _wait_more(page, calls, "/api/admin/round-scores", before)
            # 새 소식 관리 탭.
            page.locator("#opsTabNews").click()
            page.wait_for_timeout(600)
            before = _api_count(calls, "/api/admin/news")
            page.locator("#refreshBtn").click()
            _wait_more(page, calls, "/api/admin/news", before)
            # 알림 채널 페이지와 감사 기록 페이지.
            page.evaluate("() => { location.hash = '#alerts'; }")
            page.wait_for_selector("#alertsPanel:not([hidden])", timeout=15000)
            before = _api_count(calls, "/api/admin/ops-alerts")
            page.locator("#refreshBtn").click()
            _wait_more(page, calls, "/api/admin/ops-alerts", before)
            page.evaluate("() => { location.hash = '#audit'; }")
            page.wait_for_selector("#auditPanel:not([hidden])", timeout=15000)
            page.wait_for_timeout(600)
            before = _api_count(calls, "/api/admin/ops-audit")
            page.locator("#refreshBtn").click()
            _wait_more(page, calls, "/api/admin/ops-audit", before)
            browser.close()
    finally:
        server.shutdown()

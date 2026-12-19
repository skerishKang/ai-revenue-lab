"""#9555 0단계 — 보기 전용 관리자는 모든 쓰기 입력이 막혀 있다.

가짜 관리자 응답으로 허브·모델 관리 페이지를 그리고 다음을 고정한다.

* 보기 전용: 값을 바꾸면 저장·실행으로 이어지는 입력(input·select·textarea)이
  처음 그린 뒤에도, 다시 그린 뒤에도 편집할 수 없다. textarea는 공용 잠금이
  disabled 대신 readOnly로 막으며, 키보드로 쳐도 값이 바뀌지 않는다.
* 총관리자: 같은 입력을 모두 편집할 수 있다.
* 읽기용 입력(검색·거르기·맥락 선택)은 보기 전용에서도 쓸 수 있다.
* 1440·390, 테마 2개. #9841 시험(test_9555_viewonly_pc_lock_browser)의
  가짜 서버 방식을 따른다.
"""

from __future__ import annotations

import http.server
import json
import re
import threading
from pathlib import Path

import pytest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

STATIC = Path(__file__).resolve().parents[1] / "static"
THEMES = ("light", "dark")
WIDTHS = (1440, 390)

HUB_WRITE_IDS = (
    "opsScoreName", "opsScoreRound", "opsScoreDay", "opsScoreSource",
    "opsScoreReturn", "opsScorePretty", "opsScoreMemo",
    "opsNewsVersion", "opsNewsKind", "opsNewsSource", "opsNewsTitle",
    "opsNewsDetail", "opsNewsFeedback",
)
HUB_READ_IDS = ("opsMemberSearch", "opsStatusFilter", "opsSourceFilter",
                "opsPageSize", "opsJournalDays")
MODELS_WRITE_IDS = (
    "reauthIdentifier", "reauthPassword",
    "providerNameInput", "providerIdInput", "providerOriginInput",
    "providerFormatSelect", "providerSlotSelect", "providerEnabledInput",
    "registerScopeSelect", "registerProviderNameInput",
    "registerProviderIdInput", "registerOriginInput", "registerFormatSelect",
    "registerKeyInput", "registerTestModelInput",
    "modelProviderSelect", "modelUpstreamInput", "modelDisplayNameInput",
    "modelContextWindow", "modelEnabledInput", "modelDefaultInput",
    "conversationPolicySelectModel", "conversationPolicyModel",
    "conversationPolicySupported", "conversationPolicyWire",
    "conversationPolicyDepthDefault", "conversationPolicyInputDefault",
    "conversationPolicyInputMax",
    "rollbackRevision", "routePrimary", "routeFallback", "routeEnabled",
)
MODELS_WRITE_GROUPS = (
    'input[name="modelVisibleTier"]', "input[data-policy-depth]",
    "input[data-budget-for]", 'input[name="action"]',
)
MODELS_READ_IDS = ("modelSearch", "catalogGrade", "tierSelect",
                   "conversationPolicyGrade", "routeProduct", "routeTier")

CATALOG = {
    "ok": True, "mode": "read_only", "write_enabled": False,
    "b14": {"scope": "owner_allowed_live_ready", "complete_registration_inventory": False,
            "models": [{"model_id": "fixture/chat-mini", "name": "Chat Mini"}]},
    "products": {"central": {"status": "not_wired"}, "chat": {"status": "not_wired"},
                 "claw": {"status": "not_wired"}, "b14-router": {"status": "not_wired"},
                 "b66": {"status": "connected", "revision": 1, "active": True,
                         "tiers": {"FREE": [], "PLUS": [], "PRO": [], "MAX": []},
                         "disabled_models": []}},
}
ROUTES = {"ok": True, "workspace": "padiem-global", "revision": 3, "routes": [],
          "static": {}, "write_enabled": False, "runtime_enforced": True, "events": []}
REGISTRY = {
    "ok": True,
    "providers": [{"provider_id": "fixture-provider", "display_name": "Fixture Provider",
                   "base_origin": "https://fixture.example.test",
                   "format": "chat_completions", "enabled": True,
                   "credential_source": "platform_secret",
                   "credential_binding_name": "PADIEM_B14_CREDENTIAL_01"}],
    "slot_usage": [{"slot_number": 1, "configured": True}],
    "models": [], "retired_models": [],
    "conversation_model_selection": {},
}
FEEDBACK = [
    {"id": "fb-1", "status": "new", "created_at": "2026-12-01T09:00:00+09:00",
     "sender_display": "Fixture Customer", "sender_user_id": "user-1",
     "body": "Fixture feedback body", "replies": [], "is_ai_tester": False},
    {"id": "sf-" + "c" * 32, "site": "lovetree", "status": "new",
     "created_at": "2026-12-06T02:00:00.000Z", "updated_at": "2026-12-06T02:00:00.000Z",
     "body": "Fixture site feedback body", "ops_memo": "",
     "external_feedback_id": "101", "external_title": "Fixture title",
     "external_category": "bug", "external_is_ai_customer": False,
     "external_status": "received", "external_append": None, "outbox": []},
]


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
        return f"http://127.0.0.1:{self.web.server_address[1]}"

    def shutdown(self):
        self.web.shutdown()


def _stub(page, role):
    def handle(route):
        path = route.request.url.split("?")[0]

        def send(body, status=200):
            route.fulfill(status=status, content_type="application/json", body=json.dumps(body))

        if path.endswith("/api/admin/session"):
            send({"ok": True, "authenticated": True, "role": role,
                  "capabilities": {"admin_hub": True, "chat_admin": True,
                                   "central_model_admin": True}})
        elif path.endswith("/api/pc/pairings"):
            send({"ok": True, "links": [
                {"link_id": "link-1", "state": "active", "label": "Fixture PC",
                 "mesh_node_id": "node-1", "share_candidates": []}]})
        elif path.endswith("/api/admin/ops-pc-versions"):
            send({"ok": True,
                  "rollout": {"initialized": True, "revision": 7, "stage": "internal",
                              "percent": 25, "stable": {"version": "0.3.0"},
                              "target": {"version": "0.3.1", "sha256": "d" * 64},
                              "groups": {name: {"total": 1, "updated": 0, "failed": 0,
                                                 "rollback": 0}
                                         for name in ("internal", "percentage", "remaining")}},
                  "devices": []})
        elif path.endswith("/api/ops/pc/self-heal"):
            send({"ok": True, "reports": []})
        elif path.endswith("/api/admin/models/snapshot"):
            send(CATALOG)
        elif path.endswith("/api/admin/models/routes"):
            send(ROUTES)
        elif "/api/admin/model-admin/registry" in path:
            send(REGISTRY)
        elif path.endswith("/api/admin/credential-slots"):
            send({"ok": True, "registry": "ok", "slots": [],
                  "ledger": {"state": "bound", "error_window_hours": 168}})
        elif path.endswith("/api/admin/feedback"):
            send({"ok": True, "total": len(FEEDBACK), "next_cursor": None,
                  "feedback": FEEDBACK})
        elif path.endswith("/api/admin/ops-alerts"):
            send({"ok": True, "configured": ["telegram"], "pending": 0,
                  "pending_by_site": {}, "channels": []})
        elif "/api/" in path:
            send({"ok": True, "items": [], "total": 0, "links": [], "devices": [],
                  "channels": [], "members": [], "entries": [], "scores": [], "news": []})
        else:
            route.continue_()

    page.route(re.compile(r".*/api/.*$"), handle)


STATE_JS = r"""
({ids, groups}) => {
  const pick = (el) => el ? {tag: el.tagName, disabled: el.disabled,
                            readOnly: el.readOnly === true,
                            value: ("value" in el ? String(el.value) : null)} : null;
  const byId = {};
  for (const id of ids) byId[id] = pick(document.getElementById(id));
  const byGroup = {};
  for (const sel of groups) {
    byGroup[sel] = [...document.querySelectorAll(sel)].map(pick);
  }
  return {viewOnly: document.documentElement.dataset.adminViewOnly || null,
          byId, byGroup};
}
"""


def _assert_locked(state, ids, groups, where):
    assert state["viewOnly"] == "1", (where, state)
    for field_id in ids:
        info = state["byId"][field_id]
        assert info is not None, (where, field_id, state)
        if info["tag"] == "TEXTAREA":
            # 공용 잠금은 textarea를 disabled 대신 readOnly로 막는다.
            assert info["readOnly"] is True, (where, field_id, info)
        else:
            assert info["disabled"] is True, (where, field_id, info)
            assert info["readOnly"] is True, (where, field_id, info)
    for sel in groups:
        infos = state["byGroup"][sel]
        assert infos, (where, sel, state)
        for info in infos:
            assert info["disabled"] is True, (where, sel, info)


def _assert_editable(state, ids, groups, where):
    assert state["viewOnly"] is None, (where, state)
    for field_id in ids:
        info = state["byId"][field_id]
        assert info is not None, (where, field_id, state)
        assert info["disabled"] is False, (where, field_id, info)
        assert info["readOnly"] is False, (where, field_id, info)
    for sel in groups:
        for info in state["byGroup"][sel]:
            assert info["disabled"] is False, (where, sel, info)


def _assert_read_usable(state, ids, where):
    for field_id in ids:
        info = state["byId"][field_id]
        assert info is not None, (where, field_id, state)
        assert info["disabled"] is False, (where, field_id, info)
        assert info["readOnly"] is False, (where, field_id, info)


def _hub_state(page):
    return page.evaluate(STATE_JS, {"ids": list(HUB_WRITE_IDS + HUB_READ_IDS),
                                    "groups": []})


def _check_hub(page, where):
    state = _hub_state(page)
    _assert_locked({**state, "byId": {k: state["byId"][k] for k in HUB_WRITE_IDS},
                    "byGroup": {}}, HUB_WRITE_IDS, (), where)
    _assert_read_usable(state, HUB_READ_IDS, where)
    locks = page.evaluate(r"""
    () => [...document.querySelectorAll('#opsInboxList .ops-status-select')].map((el) => ({
      disabled: el.disabled, readOnly: el.readOnly === true}))
    """)
    assert locks, (where, "status select missing")
    for lock in locks:
        assert lock["disabled"] is True and lock["readOnly"] is True, (where, lock)


def _open_first_reply(page):
    page.locator("#opsInboxList .ops-row-toggle").first.click()
    area = page.locator("#opsInboxList .ops-reply-input").first
    area.wait_for(state="visible", timeout=15000)
    return area


def _check_reply_textarea(page, where, *, typing_blocked):
    area = _open_first_reply(page)
    info = area.evaluate(
        "(el) => ({readOnly: el.readOnly === true, disabled: el.disabled, value: el.value})")
    assert info["readOnly"] is typing_blocked, (where, info)
    before = info["value"]
    area.focus()
    page.keyboard.type("lockprobe")
    after = area.evaluate("(el) => el.value")
    if typing_blocked:
        assert after == before, (where, before, after)
    else:
        assert after == before + "lockprobe", (where, before, after)


def _models_state(page):
    return page.evaluate(STATE_JS, {"ids": list(MODELS_WRITE_IDS + MODELS_READ_IDS),
                                    "groups": list(MODELS_WRITE_GROUPS)})


def _dynamic_models_state(page):
    return page.evaluate(r"""
    () => {
      const pick = (el) => el ? {disabled: el.disabled, readOnly: el.readOnly === true} : null;
      return {
        target: pick(document.querySelector('#targetGrid input[type="checkbox"]')),
        slot: pick(document.querySelector('input[data-slot-number="1"]')),
        newSlot: pick(document.getElementById('newSlotNumber')),
      };
    }
    """)


def _check_models_dynamic(page, where, *, locked, names=("target", "slot", "newSlot")):
    state = _dynamic_models_state(page)
    for name in names:
        info = state[name]
        assert info is not None, (where, name, state)
        assert info["disabled"] is locked, (where, name, info)
        assert info["readOnly"] is locked, (where, name, info)


@pytest.mark.skipif(sync_playwright is None, reason="playwright not installed")
def test_view_only_hub_write_inputs_locked_first_and_after_rerender():
    server = _Server()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            for theme in THEMES:
                for width in WIDTHS:
                    ctx = browser.new_context(
                        viewport={"width": width, "height": 950},
                        locale="ko-KR", reduced_motion="reduce")
                    page = ctx.new_page()
                    _stub(page, "VIEW_ONLY")
                    page.goto(f"{server.base}/admin.html?theme={theme}#ops",
                              wait_until="domcontentloaded", timeout=30000)
                    page.wait_for_selector("#opsInboxList .ops-status-select",
                                           state="attached", timeout=15000)
                    page.wait_for_timeout(400)
                    _check_hub(page, (theme, width, "first"))
                    _check_reply_textarea(page, (theme, width, "first"),
                                          typing_blocked=True)
                    page.locator("#refreshBtn").click()
                    page.wait_for_selector("#opsInboxList .ops-status-select",
                                           state="attached", timeout=15000)
                    page.wait_for_timeout(500)
                    _check_hub(page, (theme, width, "after-refresh"))
                    _check_reply_textarea(page, (theme, width, "after-refresh"),
                                          typing_blocked=True)
                    # PC 관리 표시 체크박스(동적 생성)도 잠긴다.
                    page.goto(f"{server.base}/admin.html?theme={theme}#pc",
                              wait_until="domcontentloaded", timeout=30000)
                    page.wait_for_selector('#pcManagedList input[type="checkbox"]',
                                           state="attached", timeout=15000)
                    page.wait_for_timeout(400)
                    box = page.evaluate(
                        "() => { const el = document.querySelector("
                        "'#pcManagedList input[type=\"checkbox\"]');"
                        " return el ? {disabled: el.disabled,"
                        " readOnly: el.readOnly === true} : null; }")
                    assert box is not None and box["disabled"] is True, (theme, width, box)
                    assert box["readOnly"] is True, (theme, width, box)
                    ctx.close()
            browser.close()
    finally:
        server.shutdown()


@pytest.mark.skipif(sync_playwright is None, reason="playwright not installed")
def test_view_only_models_write_inputs_locked():
    server = _Server()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            for theme, width in (("dark", 1440), ("light", 390)):
                ctx = browser.new_context(
                    viewport={"width": width, "height": 950},
                    locale="ko-KR", reduced_motion="reduce")
                page = ctx.new_page()
                _stub(page, "VIEW_ONLY")
                page.goto(f"{server.base}/admin-models.html?theme={theme}",
                          wait_until="domcontentloaded", timeout=30000)
                page.locator(".model-item").first.wait_for(state="visible", timeout=15000)
                page.locator(".model-item").first.click()
                page.wait_for_timeout(400)
                state = _models_state(page)
                _assert_locked(state, MODELS_WRITE_IDS, MODELS_WRITE_GROUPS,
                               (theme, width, "first"))
                _assert_read_usable(state, MODELS_READ_IDS, (theme, width, "first"))
                _check_models_dynamic(page, (theme, width, "first"), locked=True,
                                      names=("target",))
                page.locator('[data-ext-tab="slots"]').click()
                page.locator('[data-ext-page="slots"]').wait_for(state="visible",
                                                                  timeout=15000)
                page.wait_for_selector('input[data-slot-number="1"]',
                                       state="visible", timeout=15000)
                page.wait_for_timeout(400)
                _check_models_dynamic(page, (theme, width, "slots"), locked=True,
                                      names=("slot", "newSlot"))
                page.locator('[data-ext-tab="providers"]').click()
                page.locator('[data-ext-page="providers"]').wait_for(state="visible",
                                                                      timeout=15000)
                page.locator('[data-ext-tab="slots"]').click()
                page.locator('[data-ext-page="slots"]').wait_for(state="visible",
                                                                  timeout=15000)
                page.wait_for_timeout(400)
                _check_models_dynamic(page, (theme, width, "slots-again"), locked=True,
                                      names=("slot", "newSlot"))
                state = _models_state(page)
                _assert_locked(state, MODELS_WRITE_IDS, MODELS_WRITE_GROUPS,
                               (theme, width, "after-tab-roundtrip"))
                ctx.close()
            browser.close()
    finally:
        server.shutdown()


@pytest.mark.skipif(sync_playwright is None, reason="playwright not installed")
def test_super_admin_write_inputs_editable():
    server = _Server()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            ctx = browser.new_context(viewport={"width": 1440, "height": 950},
                                      locale="ko-KR", reduced_motion="reduce")
            page = ctx.new_page()
            _stub(page, "SUPER_ADMIN")
            page.goto(f"{server.base}/admin.html?theme=dark#ops",
                      wait_until="domcontentloaded", timeout=30000)
            page.wait_for_selector("#opsInboxList .ops-status-select",
                                   state="attached", timeout=15000)
            page.wait_for_timeout(400)
            state = _hub_state(page)
            _assert_editable(state, HUB_WRITE_IDS, (), ("hub", "super"))
            _check_reply_textarea(page, ("hub", "super"), typing_blocked=False)
            ctx.close()

            ctx = browser.new_context(viewport={"width": 390, "height": 950},
                                      locale="ko-KR", reduced_motion="reduce")
            page = ctx.new_page()
            _stub(page, "SUPER_ADMIN")
            page.goto(f"{server.base}/admin-models.html?theme=light",
                      wait_until="domcontentloaded", timeout=30000)
            page.locator(".model-item").first.wait_for(state="visible", timeout=15000)
            page.locator(".model-item").first.click()
            page.wait_for_timeout(400)
            state = _models_state(page)
            _assert_editable(state, MODELS_WRITE_IDS, MODELS_WRITE_GROUPS,
                             ("models", "super"))
            page.locator('[data-ext-tab="slots"]').click()
            page.locator('[data-ext-page="slots"]').wait_for(state="visible",
                                                              timeout=15000)
            page.wait_for_selector('input[data-slot-number="1"]',
                                   state="visible", timeout=15000)
            _check_models_dynamic(page, ("models", "super"), locked=False)
            ctx.close()
            browser.close()
    finally:
        server.shutdown()

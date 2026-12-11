"""#9555 0단계 — 보기 전용 잠금이 다시 그려도 풀리지 않는다.

가짜 관리자 응답으로 PC 페이지를 그려 다음을 고정한다.

* 보기 전용: 처음 그린 뒤에도, 새로고침 아이콘으로 다시 그린 뒤에도
  비율 입력란과 쓰기 단추 4개가 disabled + 잠금 표시를 유지한다.
* 총관리자: 같은 컨트롤이 모두 쓸 수 있다.
* 읽기용 컨트롤(새로고침 아이콘·PC 새로고침)은 보기 전용에서도 쓸 수 있다.
* 다른 관리자 페이지(모델 관리 확장 탭 저장 단추, 알림 채널 보내기 단추)도
  보기 전용에서는 잠기고, 키 슬롯 페이지는 읽기만 남는다.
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
ROLLOUT_BUTTONS = ("opsPcRolloutInitialize", "opsPcRolloutSave",
                   "opsPcRolloutNext", "opsPcRolloutPause")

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
            send({"ok": True, "links": []})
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
            send({"ok": True, "total": 1, "next_cursor": None, "feedback": [
                {"id": "fb-1", "status": "new", "created_at": "2026-12-01T09:00:00+09:00",
                 "sender_display": "Fixture Customer", "sender_user_id": "user-1",
                 "body": "Fixture feedback body", "replies": [], "is_ai_tester": False}]})
        elif path.endswith("/api/admin/ops-alerts"):
            send({"ok": True, "configured": ["telegram"], "pending": 0,
                  "pending_by_site": {}, "channels": []})
        elif "/api/" in path:
            send({"ok": True, "items": [], "total": 0, "links": [], "devices": [],
                  "channels": [], "members": [], "entries": [], "scores": [], "news": []})
        else:
            route.continue_()

    page.route(re.compile(r".*/api/.*$"), handle)


PC_STATE_JS = r"""
(ids) => {
  const pct = document.getElementById('opsPcRolloutPercent');
  const btn = (id) => {
    const el = document.getElementById(id);
    return el ? {disabled: el.disabled, hidden: el.hidden,
                 ariaDisabled: el.getAttribute('aria-disabled'),
                 locked: el.dataset.viewOnlyLocked || null} : null;
  };
  return {
    viewOnly: document.documentElement.dataset.adminViewOnly || null,
    pctDisabled: pct ? pct.disabled : null,
    pctReadOnly: pct ? pct.readOnly : null,
    buttons: Object.fromEntries(ids.map((id) => [id, btn(id)])),
    headerRefreshDisabled: document.getElementById('refreshBtn')?.disabled ?? null,
    pcReloadDisabled: document.getElementById('opsPcVersionsReload')?.disabled ?? null,
  };
}
"""


def _assert_pc_locked(state, where):
    assert state["viewOnly"] == "1", (where, state)
    assert state["pctDisabled"] is True, (where, state)
    assert state["pctReadOnly"] is True, (where, state)
    for button_id, lock in state["buttons"].items():
        if lock["hidden"]:
            continue
        assert lock["disabled"] is True, (where, button_id, state)
        assert lock["ariaDisabled"] == "true", (where, button_id, state)
        assert lock["locked"] == "1", (where, button_id, state)
    assert state["headerRefreshDisabled"] is False, (where, state)
    assert state["pcReloadDisabled"] is False, (where, state)


def _open_pc(page, base, theme):
    page.goto(f"{base}/admin.html?theme={theme}#pc", wait_until="domcontentloaded", timeout=30000)
    page.locator("#pagePc:not([hidden])").wait_for(state="visible", timeout=15000)
    page.locator("#opsPcRollout:not([hidden])").wait_for(state="visible", timeout=15000)
    page.wait_for_selector("#opsPcRolloutPercent", state="visible", timeout=15000)
    page.wait_for_timeout(400)


@pytest.mark.skipif(sync_playwright is None, reason="playwright not installed")
def test_view_only_pc_rollout_controls_stay_locked_after_rerender():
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
                    _open_pc(page, server.base, theme)
                    _assert_pc_locked(page.evaluate(PC_STATE_JS, list(ROLLOUT_BUTTONS)),
                                      (theme, width, "first"))
                    page.locator("#refreshBtn").click()
                    page.wait_for_selector("#opsPcRolloutBody tr", timeout=15000)
                    page.wait_for_timeout(500)
                    _assert_pc_locked(page.evaluate(PC_STATE_JS, list(ROLLOUT_BUTTONS)),
                                      (theme, width, "after-refresh"))
                    ctx.close()
            browser.close()
    finally:
        server.shutdown()


@pytest.mark.skipif(sync_playwright is None, reason="playwright not installed")
def test_super_admin_pc_rollout_controls_are_usable():
    server = _Server()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            ctx = browser.new_context(viewport={"width": 1440, "height": 950},
                                      locale="ko-KR", reduced_motion="reduce")
            page = ctx.new_page()
            _stub(page, "SUPER_ADMIN")
            _open_pc(page, server.base, "dark")
            state = page.evaluate(PC_STATE_JS, list(ROLLOUT_BUTTONS))
            assert state["viewOnly"] is None, state
            assert state["pctDisabled"] is False, state
            assert state["pctReadOnly"] is False, state
            for button_id, lock in state["buttons"].items():
                if lock["hidden"]:
                    continue
                assert lock["disabled"] is False, (button_id, state)
            ctx.close()
            browser.close()
    finally:
        server.shutdown()


@pytest.mark.skipif(sync_playwright is None, reason="playwright not installed")
def test_other_admin_pages_write_buttons_stay_locked_for_view_only():
    server = _Server()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)

            # 모델 관리 확장 탭 저장 단추 (첫 렌더 + 탭 재방문 뒤).
            ctx = browser.new_context(viewport={"width": 1440, "height": 950},
                                      locale="ko-KR", reduced_motion="reduce")
            page = ctx.new_page()
            _stub(page, "VIEW_ONLY")
            page.goto(f"{server.base}/admin-models.html?theme=dark",
                      wait_until="domcontentloaded", timeout=30000)
            page.locator(".model-item").first.wait_for(state="visible", timeout=15000)
            page.locator('[data-ext-tab="providers"]').click()
            page.locator('[data-ext-page="providers"]').wait_for(state="visible", timeout=15000)
            page.locator("#providerBody tr .slot-name").wait_for(state="visible", timeout=15000)
            page.wait_for_timeout(400)
            for round_no in range(2):
                lock = page.evaluate(r"""
                () => { const b = document.getElementById('providerApplyBtn');
                        return b ? {disabled: b.disabled,
                                    ariaDisabled: b.getAttribute('aria-disabled'),
                                    locked: b.dataset.viewOnlyLocked || null} : null; }
                """)
                assert lock is not None and lock["disabled"] is True, (round_no, lock)
                assert lock["ariaDisabled"] == "true" and lock["locked"] == "1", (round_no, lock)
                page.locator('[data-ext-tab="slots"]').click()
                page.locator('[data-ext-page="slots"]').wait_for(state="visible", timeout=15000)
                page.locator('[data-ext-tab="providers"]').click()
                page.locator('[data-ext-page="providers"]').wait_for(state="visible", timeout=15000)
                page.wait_for_timeout(400)
            ctx.close()

            # 알림 채널 보내기 단추.
            ctx = browser.new_context(viewport={"width": 1440, "height": 950},
                                      locale="ko-KR", reduced_motion="reduce")
            page = ctx.new_page()
            _stub(page, "VIEW_ONLY")
            page.goto(f"{server.base}/admin.html?theme=dark#alerts",
                      wait_until="domcontentloaded", timeout=30000)
            page.wait_for_selector("#opsAlertDispatch", state="visible", timeout=15000)
            page.wait_for_timeout(400)
            lock = page.evaluate(r"""
            () => { const b = document.getElementById('opsAlertDispatch');
                    return b ? {disabled: b.disabled,
                                ariaDisabled: b.getAttribute('aria-disabled'),
                                locked: b.dataset.viewOnlyLocked || null} : null; }
            """)
            assert lock is not None and lock["disabled"] is True, lock
            assert lock["ariaDisabled"] == "true" and lock["locked"] == "1", lock
            refresh = page.evaluate(
                "() => document.getElementById('refreshBtn')?.disabled ?? null")
            assert refresh is False
            ctx.close()

            # 운영센터 받은함: 답글·상태·AI 테스터 단추가 다시 그려도 잠긴다.
            ctx = browser.new_context(viewport={"width": 1440, "height": 950},
                                      locale="ko-KR", reduced_motion="reduce")
            page = ctx.new_page()
            _stub(page, "VIEW_ONLY")
            page.goto(f"{server.base}/admin.html?theme=dark#ops",
                      wait_until="domcontentloaded", timeout=30000)
            page.wait_for_selector("#opsInboxList .ops-reply-send", state="attached",
                                   timeout=15000)
            page.wait_for_timeout(400)
            for round_no in range(2):
                locks = page.evaluate(r"""
                () => [...document.querySelectorAll(
                  '#opsInboxList .ops-reply-send, #opsInboxList .ops-ai-toggle, '
                  + '#opsInboxList .ops-status-select')].map((el) => ({
                  cls: el.className, disabled: el.disabled,
                  ariaDisabled: el.getAttribute('aria-disabled'),
                  locked: el.dataset.viewOnlyLocked || null}))
                """)
                assert locks, (round_no, locks)
                for lock in locks:
                    assert lock["disabled"] is True, (round_no, lock)
                    assert lock["ariaDisabled"] == "true", (round_no, lock)
                    assert lock["locked"] == "1", (round_no, lock)
                page.locator("#refreshBtn").click()
                page.wait_for_timeout(600)
            ctx.close()

            # 키 슬롯 상태 페이지는 읽기 전용이라 새로고침만 남는다.
            ctx = browser.new_context(viewport={"width": 1440, "height": 950},
                                      locale="ko-KR", reduced_motion="reduce")
            page = ctx.new_page()
            _stub(page, "VIEW_ONLY")
            page.goto(f"{server.base}/credential-slots.html?theme=dark",
                      wait_until="domcontentloaded", timeout=30000)
            page.wait_for_selector("#refreshBtn", state="visible", timeout=15000)
            page.wait_for_timeout(400)
            refresh = page.evaluate(
                "() => document.getElementById('refreshBtn')?.disabled ?? null")
            assert refresh is False
            ctx.close()
            browser.close()
    finally:
        server.shutdown()

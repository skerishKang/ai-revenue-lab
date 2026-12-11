"""#9555 PR-8 — 모델 관리 확장 탭 표와 키 슬롯 표에 휴대폰 표 규칙 적용.

PR-4(#9761)의 공통 규칙(data-admin-mobile-table)을 모델 관리 확장 탭
표(프로바이더·키 슬롯 쓰기·등록 모델·퇴역 모델)와 키 슬롯 상태 표에 잇는다.

* 390에서는 핵심 열만 보인다(이름·상태와, 쓰기 표에서는 입력·저장 버튼 유지).
* 행을 누르면 카드가 열리고 숨긴 열 값을 포함해 모든 값이 실린다.
  단추·입력란을 누르면 카드는 열리지 않고 원래 동작을 유지한다.
* 1440에서는 표가 그대로고 행을 눌러도 카드가 열리지 않는다.
* 5개 테마에서 카드 글자 대비가 4.5 이상이다.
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
THEMES = ("light", "dark", "cinematic", "padiem-home", "padiem-glass")

SESSION = {"ok": True, "authenticated": True, "role": "SUPER_ADMIN",
           "capabilities": {"admin_hub": True, "central_model_admin": True,
                            "chat_admin": True, "claw_admin": True}}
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
    "slot_usage": [{"slot_number": 1, "configured": True},
                   {"slot_number": 2, "configured": False}],
    "models": [{"id": "fixture/chat-mini", "display_name": "Chat Mini",
                "provider_id": "fixture-provider", "format": "chat_completions",
                "enabled": True, "visible_tiers": ["plus"], "default_candidate": True,
                "context_window": 128000}],
    "retired_models": ["fixture/old-model"],
    "conversation_model_selection": {},
}
CREDENTIALS = {
    "ok": True, "registry": "ok",
    "slots": [
        {"slot": "슬롯 01", "slot_number": 1, "provider_ids": ["fixture-provider"],
         "state": "configured", "state_detail": "configured", "configured": True,
         "file_modified_at": "2026-12-01T09:00:00+09:00", "file_modified_source": "env_file",
         "last_success_at": "2026-12-10T09:00:00+09:00",
         "recent_error_codes": [{"code": "fixture_error", "count": 2}]},
        {"slot": "슬롯 02", "slot_number": 2, "provider_ids": [],
         "state": "empty", "state_detail": "empty", "configured": False,
         "file_modified_at": None, "file_modified_source": "none",
         "last_success_at": None, "recent_error_codes": []},
    ],
    "ledger": {"state": "bound", "error_window_hours": 168},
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


def _stub(page):
    def fulfill(route, body):
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))

    def handler(route):
        path = route.request.url.split("?")[0].split("#")[0]
        if path.endswith("/api/admin/session"):
            return fulfill(route, SESSION)
        if path.endswith("/api/admin/models/snapshot"):
            return fulfill(route, CATALOG)
        if path.endswith("/api/admin/models/routes"):
            return fulfill(route, ROUTES)
        if path.endswith("/api/admin/credential-slots"):
            return fulfill(route, CREDENTIALS)
        if "/api/admin/model-admin/registry" in path:
            return fulfill(route, REGISTRY)
        if "/api/" in path:
            return fulfill(route, {"ok": True})
        return route.continue_()

    page.route(re.compile(r".*/api/.*$"), handler)


MEASURE_JS = r"""
(sel) => {
  const el = document.querySelector(sel);
  if (!el) return null;
  const cs = getComputedStyle(el);
  const parse = (s) => {
    const m = String(s).match(/rgba?\(([^)]+)\)/);
    if (!m) return null;
    const p = m[1].split(',').map((x) => parseFloat(x));
    return {r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1};
  };
  const layers = [];
  let node = el;
  while (node && node !== document.body) {
    const bg = parse(getComputedStyle(node).backgroundColor);
    if (bg && bg.a > 0) layers.push(bg);
    if (bg && bg.a >= 1) break;
    node = node.parentElement;
  }
  if (node === document.body) {
    const bg = parse(getComputedStyle(document.body).backgroundColor);
    if (bg) layers.push(bg);
  }
  let acc = {r: 255, g: 255, b: 255};
  for (let i = layers.length - 1; i >= 0; i--) {
    const c = layers[i];
    acc = {r: c.r * c.a + acc.r * (1 - c.a), g: c.g * c.a + acc.g * (1 - c.a),
           b: c.b * c.a + acc.b * (1 - c.a)};
  }
  const lum = (c) => {
    const f = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
    return 0.2126 * f(c.r) + 0.7152 * f(c.g) + 0.0722 * f(c.b);
  };
  const fg = parse(cs.color), l1 = lum(fg), l2 = lum(acc);
  const contrast = Math.round(((Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05)) * 100) / 100;
  return {color: cs.color, contrast, text: (el.textContent || '').trim()};
}
"""


def _open_models(page, base, theme, width):
    page.goto(f"{base}/admin-models.html?theme={theme}", wait_until="domcontentloaded")
    page.locator(".model-item").first.wait_for(state="visible", timeout=15000)


def _activate(page, tab):
    page.locator(f'[data-ext-tab="{tab}"]').click()
    page.locator(f'[data-ext-page="{tab}"]').wait_for(state="visible", timeout=15000)


def _sheet_open(page):
    return page.locator(".ops-table-sheet:not([hidden])").count() > 0


@pytest.mark.skipif(sync_playwright is None, reason="playwright not installed")
def test_credential_slots_table_mobile_rule_and_card_contrast():
    server = _Server()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            for theme in THEMES:
                # 390: 핵심 열만, 행 카드, 카드 글자 대비.
                ctx = browser.new_context(viewport={"width": 390, "height": 844},
                                          locale="ko-KR", reduced_motion="reduce")
                page = ctx.new_page()
                _stub(page)
                page.goto(f"{server.base}/credential-slots.html?theme={theme}",
                          wait_until="domcontentloaded")
                page.locator("#slotBody .slot-name").first.wait_for(state="visible", timeout=15000)
                first_row = page.locator("#slotBody tr").first
                # 공급사(2열)·파일 변경(4열)·최근 성공(5열)·최근 오류(6열)는 숨김.
                for index in (1, 3, 4, 5):
                    disp = first_row.locator("td").nth(index).evaluate(
                        "e => getComputedStyle(e).display")
                    assert disp == "none", (theme, index, disp)
                for index in (0, 2):
                    disp = first_row.locator("td").nth(index).evaluate(
                        "e => getComputedStyle(e).display")
                    assert disp != "none", (theme, index, disp)
                    box = first_row.locator("td").nth(index).bounding_box(timeout=5000)
                    assert box is not None and box["x"] + box["width"] <= 390, (theme, index, box)
                assert page.evaluate("document.documentElement.scrollWidth") <= 390
                first_row.locator(".slot-name").click()
                page.wait_for_selector(".ops-table-sheet:not([hidden])", timeout=10000)
                sheet_text = page.locator(".ops-table-sheet").inner_text()
                assert "fixture-provider" in sheet_text, (theme, sheet_text)
                assert "2026-12-01 09:00" in sheet_text, (theme, sheet_text)
                assert "2026-12-10 09:00" in sheet_text, (theme, sheet_text)
                box = page.locator(".ops-table-sheet-close").bounding_box(timeout=5000)
                assert box is not None and box["width"] >= 44 and box["height"] >= 44
                for sel in (".ops-table-sheet-title", ".ops-table-sheet-list dt",
                            ".ops-table-sheet-list dd"):
                    meas = page.evaluate(MEASURE_JS, sel)
                    assert meas is not None and meas["contrast"] >= 4.5, (theme, sel, meas)
                page.keyboard.press("Escape")
                page.wait_for_selector(".ops-table-sheet[hidden]", state="attached", timeout=10000)
                ctx.close()

                # 1440: 표 그대로, 행 클릭에도 카드 없음.
                ctx = browser.new_context(viewport={"width": 1440, "height": 950},
                                          locale="ko-KR", reduced_motion="reduce")
                page = ctx.new_page()
                _stub(page)
                page.goto(f"{server.base}/credential-slots.html?theme={theme}",
                          wait_until="domcontentloaded")
                page.locator("#slotBody .slot-name").first.wait_for(state="visible", timeout=15000)
                first_row = page.locator("#slotBody tr").first
                for index in range(6):
                    disp = first_row.locator("td").nth(index).evaluate(
                        "e => getComputedStyle(e).display")
                    assert disp != "none", (theme, index, disp)
                first_row.locator(".slot-name").click()
                page.wait_for_timeout(400)
                assert not _sheet_open(page), theme
                ctx.close()
            browser.close()
    finally:
        server.shutdown()


@pytest.mark.skipif(sync_playwright is None, reason="playwright not installed")
def test_models_ext_tables_mobile_rule_card_and_button_guard():
    server = _Server()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)

            # 프로바이더 표: 핵심 이름·상태·관리, 카드에 주소·키 슬롯 포함.
            ctx = browser.new_context(viewport={"width": 390, "height": 844},
                                      locale="ko-KR", reduced_motion="reduce")
            page = ctx.new_page()
            _stub(page)
            _open_models(page, server.base, "dark", 390)
            _activate(page, "providers")
            page.locator("#providerBody tr .slot-name").wait_for(state="visible", timeout=15000)
            prow = page.locator("#providerBody tr").first
            assert prow.locator("td").nth(1).evaluate("e => getComputedStyle(e).display") == "none"
            assert prow.locator("td").nth(2).evaluate("e => getComputedStyle(e).display") == "none"
            assert prow.locator("td").nth(3).evaluate("e => getComputedStyle(e).display") != "none"
            sbox = prow.locator("td").nth(3).bounding_box(timeout=5000)
            assert sbox is not None and sbox["x"] + sbox["width"] <= 390, sbox
            assert prow.locator("td button").count() == 1
            # 수정 단추를 누르면 카드가 열리지 않고 폼이 채워진다.
            prow.locator("td button").click()
            page.wait_for_timeout(300)
            assert not _sheet_open(page)
            assert page.locator("#providerNameInput").input_value() == "Fixture Provider"
            # 행(이름)을 누르면 카드에 숨긴 열이 실린다.
            prow.locator(".slot-name").click()
            page.wait_for_selector(".ops-table-sheet:not([hidden])", timeout=10000)
            sheet_text = page.locator(".ops-table-sheet").inner_text()
            assert "fixture.example.test" in sheet_text, sheet_text
            assert "슬롯 01" in sheet_text, sheet_text
            page.keyboard.press("Escape")
            page.wait_for_selector(".ops-table-sheet[hidden]", state="attached", timeout=10000)
            ctx.close()

            # 키 슬롯 쓰기 표: 연결된 프로바이더만 숨김, 입력·저장 유지, 단추 보호.
            ctx = browser.new_context(viewport={"width": 390, "height": 844},
                                      locale="ko-KR", reduced_motion="reduce")
            page = ctx.new_page()
            _stub(page)
            _open_models(page, server.base, "dark", 390)
            _activate(page, "slots")
            page.locator("#slotWriteBody tr").first.wait_for(state="visible", timeout=15000)
            srow = page.locator("#slotWriteBody tr").first
            assert srow.locator("td").nth(2).evaluate("e => getComputedStyle(e).display") == "none"
            assert srow.locator("td input").count() == 1
            assert srow.locator("td button").count() == 1
            srow.locator("td input").click()
            page.wait_for_timeout(300)
            assert not _sheet_open(page)
            assert page.evaluate("document.activeElement?.tagName") == "INPUT"
            srow.locator("td button").click()
            page.wait_for_timeout(500)
            assert not _sheet_open(page)
            srow.locator(".slot-name").click()
            page.wait_for_selector(".ops-table-sheet:not([hidden])", timeout=10000)
            sheet_text = page.locator(".ops-table-sheet").inner_text()
            assert "fixture-provider" in sheet_text, sheet_text
            page.keyboard.press("Escape")
            page.wait_for_selector(".ops-table-sheet[hidden]", state="attached", timeout=10000)
            ctx.close()

            # 등록 모델·퇴역 표: 프로바이더·등급 숨김, 관리 단추 유지와 보호.
            ctx = browser.new_context(viewport={"width": 390, "height": 844},
                                      locale="ko-KR", reduced_motion="reduce")
            page = ctx.new_page()
            _stub(page)
            _open_models(page, server.base, "dark", 390)
            _activate(page, "models")
            page.locator("#modelAdminBody tr .slot-name").wait_for(state="visible", timeout=15000)
            mrow = page.locator("#modelAdminBody tr").first
            assert mrow.locator("td").nth(1).evaluate("e => getComputedStyle(e).display") == "none"
            assert mrow.locator("td").nth(2).evaluate("e => getComputedStyle(e).display") == "none"
            assert mrow.locator("td").nth(3).evaluate("e => getComputedStyle(e).display") != "none"
            assert mrow.locator("td button").count() == 4
            mrow.locator(".slot-name").click()
            page.wait_for_selector(".ops-table-sheet:not([hidden])", timeout=10000)
            sheet_text = page.locator(".ops-table-sheet").inner_text()
            assert "fixture-provider" in sheet_text, sheet_text
            assert "Plus" in sheet_text, sheet_text
            page.keyboard.press("Escape")
            page.wait_for_selector(".ops-table-sheet[hidden]", state="attached", timeout=10000)
            mrow.locator("td button").first.click()
            page.wait_for_timeout(300)
            assert not _sheet_open(page)
            assert page.locator("#modelDisplayNameInput").input_value() == "Chat Mini"
            rrow = page.locator("#retiredBody tr").first
            assert rrow.locator("td").nth(0).evaluate("e => getComputedStyle(e).display") != "none"
            assert rrow.locator("td button").count() == 1
            ctx.close()

            # 1440: 모든 열 그대로, 행 클릭에도 카드 없음.
            ctx = browser.new_context(viewport={"width": 1440, "height": 950},
                                      locale="ko-KR", reduced_motion="reduce")
            page = ctx.new_page()
            _stub(page)
            _open_models(page, server.base, "dark", 1440)
            _activate(page, "providers")
            page.locator("#providerBody tr .slot-name").wait_for(state="visible", timeout=15000)
            prow = page.locator("#providerBody tr").first
            for index in range(5):
                disp = prow.locator("td").nth(index).evaluate("e => getComputedStyle(e).display")
                assert disp != "none", index
            prow.locator(".slot-name").click()
            page.wait_for_timeout(400)
            assert not _sheet_open(page)
            ctx.close()
            browser.close()
    finally:
        server.shutdown()

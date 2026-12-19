"""#9555 PR-7 — 모델 관리 화면 상태 글자·요약 칩 색의 테마 토큰 매핑.

실제 브라우저에서 가짜 관리자 응답으로 모델 관리와 키 슬롯 상태 페이지를
그려 다음을 고정한다.

* 상태 글자(.state·.ext-status)·요약 칩(.slot-chip)의 계산된 색이 테마별
  의미 토큰(--admin-status-*-ink 등)과 같아진다.
* 모든 테마에서 상태 글자와 칩 글자의 대비가 4.5 이상이다.
* 상태는 색만으로 구분되지 않는다(글자 라벨이 함께 실린다).

수정 전에는 고정색이 테마에 관계없이 그대로라 색 일치와 대비가 실패한다.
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
WIDTHS = (1440, 390)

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
REGISTRY = {"ok": True, "providers": [], "slot_usage": [], "models": [],
            "retired_models": [], "conversation_model_selection": {}}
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
        {"slot": "슬롯 03", "slot_number": 3, "provider_ids": [],
         "state": "placeholder", "state_detail": "placeholder", "configured": False,
         "file_modified_at": None, "file_modified_source": "none",
         "last_success_at": None, "recent_error_codes": []},
        {"slot": "슬롯 04", "slot_number": 4, "provider_ids": [],
         "state": "unresolved", "state_detail": "unresolved", "configured": False,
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


PARSE_JS = r"""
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

TOKEN_JS = r"""
(token) => {
  const probe = document.createElement('span');
  probe.style.color = `var(${token})`;
  document.body.appendChild(probe);
  const color = getComputedStyle(probe).color;
  probe.remove();
  return color;
}
"""


def _measure(page, cases):
    """cases: (label, selector, token). Returns {label: {..., tokenColor}}."""
    out = {}
    token_colors = {}
    for label, selector, token in cases:
        if token not in token_colors:
            token_colors[token] = page.evaluate(TOKEN_JS, token)
        got = page.evaluate(PARSE_JS, selector)
        assert got is not None, (label, selector)
        got["tokenColor"] = token_colors[token]
        out[label] = got
    return out


@pytest.mark.skipif(sync_playwright is None, reason="playwright not installed")
def test_credential_status_and_chip_colors_follow_theme_tokens():
    server = _Server()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            for theme in THEMES:
                chip_text_token = "--text" if theme == "padiem-glass" else "--muted"
                cases = [
                    ("stateGood", ".state.good", "--admin-status-ok-ink"),
                    ("stateWarn", ".state.warn", "--admin-status-warn-ink"),
                    ("stateBad", ".state.bad", "--admin-status-bad-ink"),
                    ("stateIdle", ".state.idle", "--admin-status-idle-ink"),
                    ("chipGood", ".slot-chip.is-good strong", "--admin-status-ok-ink"),
                    ("chipWarn", ".slot-chip.is-warn strong", "--admin-status-warn-ink"),
                    ("chipTitle", ".slot-chip:not(.is-good):not(.is-warn) strong", "--text"),
                    ("chipText", ".slot-chip:not(.is-good):not(.is-warn)", chip_text_token),
                    ("errorCode", ".error-code", "--danger"),
                    ("errorCount", ".error-count", "--admin-status-idle-ink"),
                ]
                for width in WIDTHS:
                    ctx = browser.new_context(
                        viewport={"width": width, "height": 900},
                        locale="ko-KR", reduced_motion="reduce")
                    page = ctx.new_page()
                    _stub(page)
                    page.goto(f"{server.base}/credential-slots.html?theme={theme}",
                              wait_until="domcontentloaded")
                    page.locator("#slotBody .slot-name").first.wait_for(
                        state="visible", timeout=15000)
                    page.locator(".state.bad").wait_for(state="attached", timeout=15000)
                    got = _measure(page, cases)
                    for label, meas in got.items():
                        assert meas["color"] == meas["tokenColor"], (theme, width, label, meas)
                        assert meas["contrast"] >= 4.5, (theme, width, label, meas)
                        assert meas["text"], (theme, width, label, meas)
                    ctx.close()
            browser.close()
    finally:
        server.shutdown()


@pytest.mark.skipif(sync_playwright is None, reason="playwright not installed")
def test_ext_status_colors_follow_theme_tokens():
    server = _Server()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            for theme in THEMES:
                cases = [
                    ("extIdle", "#probeExtIdle", "--admin-status-idle-ink"),
                    ("extGood", "#probeExtGood", "--admin-status-ok-ink"),
                    ("extWarn", "#probeExtWarn", "--admin-status-warn-ink"),
                    ("extBad", "#probeExtBad", "--admin-status-bad-ink"),
                ]
                for width in WIDTHS:
                    ctx = browser.new_context(
                        viewport={"width": width, "height": 900},
                        locale="ko-KR", reduced_motion="reduce")
                    page = ctx.new_page()
                    _stub(page)
                    page.goto(f"{server.base}/admin-models.html?theme={theme}",
                              wait_until="domcontentloaded")
                    page.locator(".model-item").first.wait_for(state="visible", timeout=15000)
                    page.locator('[data-ext-tab="slots"]').click()
                    page.locator('[data-ext-page="slots"]').wait_for(
                        state="visible", timeout=15000)
                    page.evaluate(r"""
                    () => {
                      const panel = document.querySelector('[data-ext-page="slots"] .panel')
                        || document.querySelector('.panel');
                      const make = (id, cls, text) => {
                        const el = document.createElement('span');
                        el.id = id; el.className = cls; el.textContent = text;
                        panel.appendChild(el);
                      };
                      make('probeExtIdle', 'ext-status', '상태 확인 중');
                      make('probeExtGood', 'ext-status is-good', '정상');
                      make('probeExtWarn', 'ext-status is-warn', '주의');
                      make('probeExtBad', 'ext-status is-bad', '오류');
                    }
                    """)
                    got = _measure(page, cases)
                    for label, meas in got.items():
                        assert meas["color"] == meas["tokenColor"], (theme, width, label, meas)
                        assert meas["contrast"] >= 4.5, (theme, width, label, meas)
                    ctx.close()
            browser.close()
    finally:
        server.shutdown()

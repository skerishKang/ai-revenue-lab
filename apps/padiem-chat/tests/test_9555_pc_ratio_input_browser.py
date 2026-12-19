"""#9494 세부 4 / #9555 — PC 페이지 단계적 배포 비율 입력란의 공통 입력 스타일.

공통 틀(#9609, admin-frame.css)이 숫자 입력에 주는 15px·44px와 본문 글꼴이
비율 입력란(#opsPcRolloutPercent)에도 걸리는지, 다섯 테마 x 두 폭에서 고정한다.
글자 대비가 4.5 이상이고, 보기 전용 세션에서는 쓰기 단추에 잠금 표시
(aria-disabled + 잠금 데이터)가 붙는 것도 함께 본다.

입력란 자체는 보기 전용 잠금 목록에 없어 비활성 속성으로 잠기지 않는다.
쓰기는 잠긴 단추와 서버 거절이 막는다(제품 코드는 이 시험에서 바꾸지 않는다).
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
                  "capabilities": {"admin_hub": True, "chat_admin": True}})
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
        elif "/api/" in path:
            send({"ok": True, "items": [], "total": 0, "links": [], "devices": [],
                  "channels": [], "members": [], "entries": [], "scores": [], "news": []})
        else:
            route.continue_()

    page.route(re.compile(r".*/api/.*$"), handle)


MEASURE_JS = r"""
() => {
  const pct = document.getElementById('opsPcRolloutPercent');
  if (!pct) return null;
  const cs = getComputedStyle(pct);
  const parse = (s) => {
    const m = String(s).match(/rgba?\(([^)]+)\)/);
    if (!m) return null;
    const p = m[1].split(',').map((x) => parseFloat(x));
    return {r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1};
  };
  const layers = [];
  let node = pct;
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
  const box = pct.getBoundingClientRect();
  return {
    fontFamily: cs.fontFamily,
    bodyFontFamily: getComputedStyle(document.body).fontFamily,
    fontSize: cs.fontSize,
    height: box.height,
    contrast,
    value: pct.value,
  };
}
"""

LOCK_JS = r"""
(ids) => ids.map((id) => {
  const el = document.getElementById(id);
  return el ? {ariaDisabled: el.getAttribute('aria-disabled'),
               locked: el.dataset.viewOnlyLocked || null,
               hidden: el.hidden} : null;
})
"""


def _open_pc(page, base, theme):
    page.goto(f"{base}/admin.html?theme={theme}#pc", wait_until="domcontentloaded", timeout=30000)
    page.locator("#pagePc:not([hidden])").wait_for(state="visible", timeout=15000)
    page.locator("#opsPcRollout:not([hidden])").wait_for(state="visible", timeout=15000)
    page.wait_for_selector("#opsPcRolloutPercent", state="visible", timeout=15000)


@pytest.mark.skipif(sync_playwright is None, reason="playwright not installed")
def test_pc_rollout_percent_input_matches_common_input_style_in_all_themes():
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
                    _stub(page, "SUPER_ADMIN")
                    _open_pc(page, server.base, theme)
                    got = page.evaluate(MEASURE_JS)
                    assert got is not None, (theme, width)
                    assert got["value"] == "25", (theme, width, got)
                    assert got["fontFamily"] == got["bodyFontFamily"], (theme, width, got)
                    assert got["fontSize"] == "15px", (theme, width, got)
                    assert got["height"] == 44, (theme, width, got)
                    assert got["contrast"] >= 4.5, (theme, width, got)
                    ctx.close()
            browser.close()
    finally:
        server.shutdown()


@pytest.mark.skipif(sync_playwright is None, reason="playwright not installed")
def test_pc_rollout_write_buttons_are_locked_for_view_only_session():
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
                    page.wait_for_selector(
                        'html[data-admin-view-only="1"] #opsPcRolloutSave[aria-disabled="true"]',
                        state="attached", timeout=15000)
                    locks = page.evaluate(
                        LOCK_JS,
                        ["opsPcRolloutInitialize", "opsPcRolloutSave",
                         "opsPcRolloutNext", "opsPcRolloutPause"])
                    for lock in locks:
                        assert lock is not None, (theme, width, locks)
                        assert lock["ariaDisabled"] == "true", (theme, width, locks)
                        assert lock["locked"] == "1", (theme, width, locks)
                    ctx.close()
            browser.close()
    finally:
        server.shutdown()

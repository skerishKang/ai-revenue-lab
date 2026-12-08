"""#9556 — 모델 고르기 자리 계약. #9569 대표 결정으로 갱신됨.

1. 입력창 칩은 하나다. 옛 모델 칩(#conversationModelTrigger)은 없고, 등급 칩
   하나가 "등급 · 모델 · 생각 깊이"를 보인다. 누르면 열리는 메뉴(등급 패널) 맨 위에
   내 등급 표시가 있고 생각 깊이를 고른다.
2. 폰(620px 이하)도 같은 칩 하나이며 메뉴는 아래 시트다.
3. 저장 방식(대화별 저장)과 서버 API는 그대로다 — #9346 브라우저 시험이
   대화별 저장·초과 거절을 그대로 검증한다. 상세 계약은
   test_9569_single_chip_member_menu.py가 고정한다.
"""

from __future__ import annotations

import json
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import threading

import pytest
import unittest
from urllib.parse import parse_qs, urlsplit

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import sync_playwright

ORIGIN = "https://chat.test"
STATIC = Path(__file__).resolve().parents[1] / "static"
MODELS = [
    {"ref": None, "basis": "fixture-basis-a", "label": None,
     "depth_default": "normal", "depth_choices": ["off", "normal", "deep"],
     "input_default": None, "input_max": None},
    {"ref": None, "basis": "fixture-basis-b", "label": None,
     "depth_default": "normal", "depth_choices": ["off", "normal", "deep"],
     "input_default": None, "input_max": None},
]


def serve_asset(route, path):
    if urlsplit(route.request.url).netloc != urlsplit(ORIGIN).netloc:
        return route.abort()
    local = STATIC / path.lstrip("/")
    if local.is_file():
        return route.fulfill(path=local)
    return route.fulfill(status=404)


def route_handler(route):
    url = urlsplit(route.request.url)
    path, query = url.path, parse_qs(url.query)
    if url.netloc != urlsplit(ORIGIN).netloc:
        return route.abort()
    if path == "/api/auth/status":
        return route.fulfill(json={"ok": True, "ready": True, "authenticated": True,
            "user": {"name": "검증 사용자"}, "member_grade": "max", "history_ready": True,
            "project_files_ready": False, "session_state": "signed_in"})
    if path == "/api/account/model-selection":
        return route.fulfill(json={"ok": True, "selection": {"tier": "max"}, "restorable_tier": "max"})
    if path == "/api/chat/conversation-options":
        tier = query["tier"][0]
        return route.fulfill(json={"tier": tier, "models": MODELS,
            "administrator": False, "show_models": False, "grade_label": "Max",
            "selection": {"tier": tier, "model": None, "basis": "fixture-basis-a",
                          "depth": None, "input_chars": None}})
    if path == "/api/admin/models/me":
        return route.fulfill(json={"ok": True, "admin": False})
    if path == "/api/b66/admin/me":
        # 관리자 아님을 확정해 답한다 — '모름' 답은 재시도 루프로 부트 내내
        # 등급 복원을 되풀이해 모델 칸이 깜빡인다(실제 서버는 확정 답을 준다).
        return route.fulfill(json={"ok": True, "admin": False, "state": "not_admin"})
    if path == "/api/orchestration/status":
        return route.fulfill(json={"orchestration_ready": False, "authenticated": True})
    if path == "/health":
        return route.fulfill(json={"ok": True, "history": True, "mode": "mock"})
    if path.startswith("/api/"):
        return route.fulfill(json={"ok": True, "conversations": [], "list": [], "items": [],
                                   "providers": [], "credentials": []})
    return serve_asset(route, "/index.html" if path == "/" else path)


CHIP_STATE = """() => {
  const old = document.getElementById('conversationModelTrigger');
  const tier = document.querySelector('#composerForm .composer-tier-trigger');
  const panel = document.getElementById('modePresentationPanel');
  const root = document.getElementById('conversationModelOptions');
  const box = el => { if (!el) return null; const b = el.getBoundingClientRect();
    return {x: Math.round(b.x * 10) / 10, y: Math.round(b.y * 10) / 10,
            w: Math.round(b.width * 10) / 10, h: Math.round(b.height * 10) / 10}; };
  const labels = root && !root.hidden
    ? [...root.querySelectorAll('label')].filter(l => !l.hidden).map(l => l.firstChild?.textContent?.trim())
    : null;
  return {
    oldChipExists: !!old, tier: box(tier),
    tierText: tier ? tier.textContent.trim().replace(/\\s+/g, ' ') : null,
    depthText: (document.getElementById('conversationChipDepth')||{}).textContent || null,
    expanded: tier ? tier.getAttribute('aria-expanded') : null,
    haspopup: tier ? tier.getAttribute('aria-haspopup') : null,
    panelHidden: panel ? panel.hidden : null,
    rootHost: root ? root.parentElement.id : null,
    visibleLabels: labels,
    aboveInput: (() => {
      const input = document.getElementById('messageInput');
      const r = input ? input.getBoundingClientRect() : null;
      const o = root && !root.hidden ? root.getBoundingClientRect() : null;
      return !!(r && o && o.bottom <= r.top + 1);
    })(),
  };
}"""


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC), **kwargs)

    def log_message(self, *args):
        pass


class ComposerModelChip(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.port = cls.httpd.server_address[1]
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        cls.httpd.shutdown()

    def open(self, width, height):
        ctx = self.browser.new_context(viewport={"width": width, "height": height}, locale="ko-KR")
        page = ctx.new_page()
        page.on("pageerror", lambda err: self.fail(f"page error: {err}"))
        page.route("**/*", route_handler)
        page.goto(f"{ORIGIN}/", wait_until="domcontentloaded")
        # 부트 동안 등급 복원이 끝날 때까지 칩의 생각 깊이 글자가 비어 있다.
        page.wait_for_function(
            "() => { const d = document.getElementById('conversationChipDepth');"
            " return d && d.textContent !== ''; }", timeout=15000)
        return ctx, page

    def test_desktop_single_chip_shows_grade_and_depth_and_opens_the_menu(self):
        ctx, page = self.open(1440, 900)
        try:
            m = page.evaluate(CHIP_STATE)
            self.assertFalse(m["oldChipExists"], m)
            self.assertIn("Padiem Max", m["tierText"], m)
            self.assertEqual(m["depthText"], "보통", m)
            self.assertEqual(m["haspopup"], "dialog", m)
            self.assertEqual(m["expanded"], "false", m)
            self.assertEqual(m["rootHost"], "modePresentationPanel", m)
            page.locator(".composer-tier-trigger").click()
            page.wait_for_function("() => !document.getElementById('modePresentationPanel').hidden")
            m = page.evaluate(CHIP_STATE)
            self.assertFalse(m["panelHidden"], m)
            self.assertEqual(m["expanded"], "true", m)
            self.assertEqual(m["visibleLabels"], ["생각 깊이"], m)
            page.locator("#conversationDepth").select_option("deep")
            self.assertEqual(page.evaluate(CHIP_STATE)["depthText"], "깊게")
            page.keyboard.press("Escape")
            self.assertTrue(page.evaluate(CHIP_STATE)["panelHidden"])
            page.locator(".composer-tier-trigger").click()
            page.wait_for_function("() => !document.getElementById('modePresentationPanel').hidden")
            page.mouse.click(1100, 300)
            self.assertTrue(page.evaluate(CHIP_STATE)["panelHidden"])
        finally:
            ctx.close()

    def test_phone_one_chip_bottom_sheet_menu(self):
        ctx, page = self.open(390, 844)
        try:
            m = page.evaluate(CHIP_STATE)
            self.assertFalse(m["oldChipExists"], m)
            self.assertEqual(m["rootHost"], "modePresentationPanel", m)
            page.locator(".composer-tier-trigger").click()
            page.wait_for_function("() => !document.getElementById('modePresentationPanel').hidden")
            m = page.evaluate(CHIP_STATE)
            self.assertTrue(page.evaluate(
                "() => !document.getElementById('modePresentationPanel').hidden"), m)
            self.assertFalse(page.evaluate(
                "() => document.getElementById('conversationModelOptions').hidden"), m)
            self.assertEqual(m["visibleLabels"], ["생각 깊이"], m)
            self.assertTrue(page.evaluate(
                "document.documentElement.scrollWidth <= window.innerWidth"), m)
        finally:
            ctx.close()

    def test_the_standalone_block_above_the_input_is_gone(self):
        ctx, page = self.open(1440, 900)
        try:
            self.assertTrue(page.evaluate("""() => {
              const input = document.getElementById('messageInput');
              const form = document.getElementById('composerForm');
              const root = document.getElementById('conversationModelOptions');
              const composerTop = input.getBoundingClientRect().top;
              const before = [...form.children].filter(el => {
                const b = el.getBoundingClientRect();
                return b.height > 0 && b.bottom <= composerTop + 1 &&
                  el.querySelector && el.querySelector('#conversationModel');
              });
              return before.length === 0 && root.parentElement.id === 'modePresentationPanel';
            }"""))
        finally:
            ctx.close()


if __name__ == "__main__":
    unittest.main()

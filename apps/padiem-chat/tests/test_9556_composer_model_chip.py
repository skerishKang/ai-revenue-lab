"""#9556 — 모델 고르기 자리 계약: 등급 칩 옆 칩의 팝오버, 폰 한 칩.

1. 넓은 화면: 입력창 위 따로 뜬 "모델" 라벨·드롭다운은 없고, 입력창 아래 줄
   "Padiem Max" 등급 칩 바로 옆에 같은 칩 모양의 [모델 이름 ▾] 칩이 있다.
   누르면 열리는 메뉴(팝오버) 안에서 모델·생각 깊이·입력 길이를 고른다.
2. 폰(620px 이하): 칩은 등급 하나뿐이다. 등급 칩을 누르면 열리는 한 메뉴에서
   등급·모델·생각 깊이를 함께 고른다(모델 고르기 칸이 등급 패널로 옮겨진다).
3. 저장 방식(대화별 저장)과 서버 API는 그대로다 — #9346 브라우저 시험이
   대화별 저장·초과 거절을 그대로 검증한다.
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
    {"ref": "fixture-ref-a", "basis": "fixture-basis-a", "label": "시험 모델 하나",
     "depth_default": "normal", "depth_choices": ["off", "normal", "deep"],
     "input_default": 800, "input_max": 2400},
    {"ref": "fixture-ref-b", "basis": "fixture-basis-b", "label": "시험 모델 둘",
     "depth_default": "normal", "depth_choices": ["off", "normal", "deep"],
     "input_default": 800, "input_max": 2400},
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
  const chip = document.getElementById('conversationModelTrigger');
  const tier = document.querySelector('#composerForm .composer-tier-trigger');
  const panel = document.getElementById('conversationModelPanel');
  const root = document.getElementById('conversationModelOptions');
  const box = el => { if (!el) return null; const b = el.getBoundingClientRect();
    return {x: Math.round(b.x * 10) / 10, y: Math.round(b.y * 10) / 10,
            w: Math.round(b.width * 10) / 10, h: Math.round(b.height * 10) / 10}; };
  const labels = root && !root.hidden
    ? [...root.querySelectorAll('label')].filter(l => !l.hidden).map(l => l.firstChild?.textContent?.trim())
    : null;
  return {
    chipHidden: chip ? chip.hidden : null, chip: box(chip), tier: box(tier),
    chipText: chip ? chip.textContent.trim() : null,
    expanded: chip ? chip.getAttribute('aria-expanded') : null,
    haspopup: chip ? chip.getAttribute('aria-haspopup') : null,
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
        # 부트 동안 등급 복원· capabilitychange가 모델 칸을 잠깐 숨겼다 되살린다.
        # 넓은 화면은 칩이 보이는 상태까지, 폰은 칸이 등급 패널로 옮겨지고
        # 글자가 채워진 상태까지 기다린다.
        if width > 620:
            page.wait_for_function(
                "() => { const c = document.getElementById('conversationModelTrigger');"
                " return c && !c.hidden; }", timeout=15000)
        else:
            page.wait_for_function(
                "() => { const r = document.getElementById('conversationModelOptions');"
                " return r && r.parentElement.id === 'modePresentationPanel' &&"
                " (document.getElementById('conversationModelTriggerLabel')||{})"
                ".textContent !== ''; }", timeout=15000)
        return ctx, page

    def test_desktop_chip_sits_next_to_the_tier_chip_and_opens_the_menu(self):
        ctx, page = self.open(1440, 900)
        try:
            page.wait_for_function(
                "() => { const c = document.getElementById('conversationModelTrigger');"
                " return c && !c.hidden; }", timeout=15000)
            m = page.evaluate(CHIP_STATE)
            self.assertFalse(m["chipHidden"], m)
            # 등급 칩 바로 오른쪽, 같은 줄, 같은 높이(칩 모양).
            self.assertAlmostEqual(m["chip"]["x"], m["tier"]["x"] + m["tier"]["w"] + 6, delta=2, msg=m)
            self.assertEqual(m["chip"]["y"], m["tier"]["y"], m)
            self.assertEqual(m["chip"]["h"], m["tier"]["h"], m)
            self.assertEqual(m["haspopup"], "dialog", m)
            self.assertEqual(m["expanded"], "false", m)
            self.assertEqual(m["rootHost"], "conversationModelPanel", m)
            page.locator("#conversationModelTrigger").click()
            page.wait_for_function("() => !document.getElementById('conversationModelPanel').hidden")
            m = page.evaluate(CHIP_STATE)
            self.assertFalse(m["panelHidden"], m)
            self.assertEqual(m["expanded"], "true", m)
            self.assertEqual(m["visibleLabels"], ["모델", "생각 깊이", "입력 길이 (자)"], m)
            # 메뉴 안에서 고른다: 선택이 그대로 팝오버의 select에 반영된다.
            page.locator("#conversationModel").select_option("fixture-ref-b")
            self.assertEqual(
                page.locator("#conversationModelTriggerLabel").text_content(), "시험 모델 둘")
            # Esc로 닫힌다.
            page.keyboard.press("Escape")
            self.assertTrue(page.evaluate(CHIP_STATE)["panelHidden"])
            # 바깥 누르면 닫힌다(열린 팝오버가 입력창 위를 덮으므로 화면 오른쪽
            # 메시지 영역을 누른다).
            page.locator("#conversationModelTrigger").click()
            page.wait_for_function("() => !document.getElementById('conversationModelPanel').hidden")
            page.mouse.click(1100, 300)
            self.assertTrue(page.evaluate(CHIP_STATE)["panelHidden"])
        finally:
            ctx.close()

    def test_phone_keeps_one_chip_and_merges_the_menu_into_the_tier_panel(self):
        ctx, page = self.open(390, 844)
        try:
            m = page.evaluate(CHIP_STATE)
            self.assertTrue(m["chipHidden"], m)  # 칩을 하나만 둔다
            self.assertEqual(m["rootHost"], "modePresentationPanel", m)
            page.locator(".composer-tier-trigger").click()
            page.wait_for_function("() => !document.getElementById('modePresentationPanel').hidden")
            m = page.evaluate(CHIP_STATE)
            # 등급 패널(폰에서는 이것이 유일한 메뉴)이 열려 있고 그 안에서
            # 모델·생각 깊이도 보인다.
            self.assertTrue(page.evaluate(
                "() => !document.getElementById('modePresentationPanel').hidden"), m)
            self.assertFalse(page.evaluate(
                "() => document.getElementById('conversationModelOptions').hidden"), m)
            self.assertEqual(m["visibleLabels"], ["모델", "생각 깊이", "입력 길이 (자)"], m)
            # 한 메뉴에서 등급도 고른다.
            self.assertTrue(page.evaluate(
                "() => !!document.querySelector('#modePresentationPanel [data-mode-value=\"max\"]')"), m)
            # 좁은 자리에서 화면이 넘치지 않는다.
            self.assertTrue(page.evaluate(
                "document.documentElement.scrollWidth <= window.innerWidth"), m)
        finally:
            ctx.close()

    def test_the_standalone_block_above_the_input_is_gone(self):
        ctx, page = self.open(1440, 900)
        try:
            # 모델 고르기 칸은 입력창 위가 아니라 팝오버 안에 있다.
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
              return before.length === 0 && root.parentElement.id === 'conversationModelPanel';
            }"""))
        finally:
            ctx.close()


if __name__ == "__main__":
    unittest.main()

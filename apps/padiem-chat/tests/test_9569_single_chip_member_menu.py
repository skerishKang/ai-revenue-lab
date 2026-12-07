"""#9569 — 칩 하나(등급·생각 깊이), 회원에게 실제 모델 이름 숨김.

대표 결정(12-07 14:42): 공급 업체 계약 전에는 회원에게 실제 모델 이름을
보이지 않는다. 입력창 칩은 하나이며 등급을 바꾸지 않고, 메뉴 맨 위에는 내
등급 표시, 그 아래 생각 깊이만 있다. 모델 고르기와 입력 길이는 관리자
메뉴에만 있다. 휴대폰(390)도 같은 칩 하나, 메뉴는 아래 시트다.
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
MODELS_MEMBER = [
    {"ref": None, "basis": "fixture-basis-a", "label": None,
     "depth_default": "normal", "depth_choices": ["off", "normal", "deep"],
     "input_default": None, "input_max": None},
    {"ref": None, "basis": "fixture-basis-b", "label": None,
     "depth_default": "normal", "depth_choices": ["off", "normal", "deep"],
     "input_default": None, "input_max": None},
]
MODELS_ADMIN = [
    {"ref": "fixture-ref-a", "basis": "fixture-basis-a", "label": "시험 모델 하나",
     "depth_default": "normal", "depth_choices": ["off", "normal", "deep"],
     "input_default": 800, "input_max": 2400},
    {"ref": "fixture-ref-b", "basis": "fixture-basis-b", "label": "시험 모델 둘",
     "depth_default": "normal", "depth_choices": ["off", "normal", "deep"],
     "input_default": 800, "input_max": 2400},
]
REAL_MODEL_NAMES = ("시험 모델 하나", "시험 모델 둘", "fixture-ref-a", "fixture-ref-b")


def serve_asset(route, path):
    if urlsplit(route.request.url).netloc != urlsplit(ORIGIN).netloc:
        return route.abort()
    local = STATIC / path.lstrip("/")
    if local.is_file():
        return route.fulfill(path=local)
    return route.fulfill(status=404)


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC), **kwargs)

    def log_message(self, *args):
        pass


def make_route(admin: bool):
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
            return route.fulfill(json={"tier": tier,
                "models": MODELS_ADMIN if admin else MODELS_MEMBER,
                "administrator": admin, "show_models": admin,
                "grade_label": "Max",
                "selection": {"tier": tier, "model": None, "basis": "fixture-basis-a",
                              "depth": None, "input_chars": None}})
        if path == "/api/b66/admin/me":
            return route.fulfill(json={"ok": True, "admin": admin,
                                       "state": "admin" if admin else "not_admin"})
        if path == "/api/orchestration/status":
            return route.fulfill(json={"orchestration_ready": False, "authenticated": True})
        if path == "/health":
            return route.fulfill(json={"ok": True, "history": True, "mode": "mock"})
        if path.startswith("/api/"):
            return route.fulfill(json={"ok": True, "conversations": [], "list": [], "items": [],
                                       "providers": [], "credentials": []})
        return serve_asset(route, "/index.html" if path == "/" else path)
    return route_handler


CHIP_STATE = """() => {
  const tier = document.querySelector('#composerForm .composer-tier-trigger');
  const panel = document.getElementById('modePresentationPanel');
  const root = document.getElementById('conversationModelOptions');
  const old = document.getElementById('conversationModelTrigger');
  const box = el => { if (!el) return null; const b = el.getBoundingClientRect();
    return {x: Math.round(b.x * 10) / 10, y: Math.round(b.y * 10) / 10,
            w: Math.round(b.width * 10) / 10, h: Math.round(b.height * 10) / 10,
            bottom: Math.round(b.bottom * 10) / 10}; };
  const labels = root && !root.hidden
    ? [...root.querySelectorAll('label')].filter(l => !l.hidden).map(l => l.firstChild?.textContent?.trim())
    : null;
  return {
    oldChipExists: !!old,
    tier: box(tier),
    tierText: tier ? tier.textContent.trim().replace(/\\s+/g, ' ') : null,
    depthText: (document.getElementById('conversationChipDepth')||{}).textContent || null,
    expanded: tier ? tier.getAttribute('aria-expanded') : null,
    haspopup: tier ? tier.getAttribute('aria-haspopup') : null,
    panelHidden: panel ? panel.hidden : null,
    panelBox: box(panel),
    rootHost: root ? root.parentElement.id : null,
    visibleLabels: labels,
    gradeBanner: panel ? (panel.querySelector('[data-my-grade]')||{}).textContent?.trim() || null : null,
    listHidden: panel ? (panel.querySelector('.mode-option-list')||{}).hidden : null,
    bodyText: document.body.innerText || '',
  };
}"""


class SingleChipMemberMenu(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        cls.httpd.shutdown()

    def open(self, width, height, admin=False):
        ctx = self.browser.new_context(viewport={"width": width, "height": height}, locale="ko-KR")
        page = ctx.new_page()
        page.on("pageerror", lambda err: self.fail(f"page error: {err}"))
        page.route("**/*", make_route(admin))
        page.goto(f"{ORIGIN}/", wait_until="domcontentloaded")
        page.wait_for_function(
            "() => { const d = document.getElementById('conversationChipDepth');"
            " return d && d.textContent !== ''; }", timeout=15000)
        return ctx, page

    def test_member_desktop_one_chip_depth_only_no_model_names(self):
        ctx, page = self.open(1440, 900, admin=False)
        try:
            m = page.evaluate(CHIP_STATE)
            self.assertFalse(m["oldChipExists"], m)
            self.assertIn("Padiem Max", m["tierText"], m)
            self.assertEqual(m["depthText"], "보통", m)
            self.assertEqual(m["haspopup"], "dialog", m)
            self.assertEqual(m["expanded"], "false", m)
            self.assertEqual(m["rootHost"], "modePresentationPanel", m)
            for name in REAL_MODEL_NAMES:
                self.assertNotIn(name, m["bodyText"])
            page.locator(".composer-tier-trigger").click()
            page.wait_for_function("() => !document.getElementById('modePresentationPanel').hidden")
            m = page.evaluate(CHIP_STATE)
            self.assertFalse(m["panelHidden"], m)
            self.assertTrue(m["listHidden"], m)
            self.assertIn("Padiem Max", m["gradeBanner"] or "", m)
            self.assertEqual(m["visibleLabels"], ["생각 깊이"], m)
            for name in REAL_MODEL_NAMES:
                self.assertNotIn(name, m["bodyText"])
            # 생각 깊이만 고르고 칩 글자가 바뀐다.
            page.locator("#conversationDepth").select_option("deep")
            self.assertEqual(page.evaluate(CHIP_STATE)["depthText"], "깊게")
            # 키보드: 아래로 이동하면 다음 항목(또는 순환)으로 초점이 간다.
            page.keyboard.press("ArrowDown")
            self.assertTrue(page.evaluate(
                "document.activeElement && document.activeElement !== document.body"))
            page.keyboard.press("Escape")
            self.assertTrue(page.evaluate(CHIP_STATE)["panelHidden"])
        finally:
            ctx.close()

    def test_admin_desktop_same_menu_shows_model_and_length(self):
        ctx, page = self.open(1440, 900, admin=True)
        try:
            page.locator(".composer-tier-trigger").click()
            page.wait_for_function("() => !document.getElementById('modePresentationPanel').hidden")
            m = page.evaluate(CHIP_STATE)
            self.assertEqual(m["visibleLabels"], ["모델", "생각 깊이", "입력 길이 (자)"], m)
            self.assertIn("시험 모델 하나", m["bodyText"])
            page.locator("#conversationModel").select_option("fixture-ref-b")
            # 모델을 고르면 칩의 생각 깊이는 그대로(보통)이며 모델 이름은 칩에
            # 실리지 않고 패널 select에만 남는다.
            after = page.evaluate(CHIP_STATE)
            self.assertEqual(after["depthText"], "보통", after)
            self.assertNotIn("시험 모델 둘", after["tierText"] or "", after)
        finally:
            ctx.close()

    def test_member_phone_one_chip_bottom_sheet_no_model_names(self):
        ctx, page = self.open(390, 844, admin=False)
        try:
            m = page.evaluate(CHIP_STATE)
            self.assertFalse(m["oldChipExists"], m)
            self.assertIn("Padiem Max", m["tierText"], m)
            page.locator(".composer-tier-trigger").click()
            page.wait_for_function("() => !document.getElementById('modePresentationPanel').hidden")
            m = page.evaluate(CHIP_STATE)
            # 아래 시트: 패널 아래쪽이 화면 아래에 붙는다(여백 13px는 기존
            # 모바일 시트의 아래 여백 규칙이다).
            self.assertAlmostEqual(m["panelBox"]["bottom"], 844, delta=16, msg=m)
            self.assertLess(m["panelBox"]["y"], m["tier"]["y"], m)
            self.assertEqual(m["visibleLabels"], ["생각 깊이"], m)
            for name in REAL_MODEL_NAMES:
                self.assertNotIn(name, m["bodyText"])
            self.assertTrue(page.evaluate(
                "document.documentElement.scrollWidth <= window.innerWidth"), m)
        finally:
            ctx.close()


if __name__ == "__main__":
    unittest.main()

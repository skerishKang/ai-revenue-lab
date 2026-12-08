"""#9556 — 사이드바 약관 줄 바탕, 최근 대화 칸 폭(스크롤 막대), 기본 접힘 계약.

1. 약관 줄(개인정보처리방침 · 이용약관)이 놓인 하단 칸은 데스크톱에서 사이드바
   바탕을 다시 칠하지 않는다(글자 색·크기로만 구분). 서랍(921px 이하)에서는
   아래로 고정된 칸 뒤로 목록이 흐르므로 거기서만 바탕을 다시 칠한다.
2. 최근 대화 목록의 스크롤 막대가 행 폭을 줄이지 않는다. 행의 좌우 끝 x 좌표가
   위아래 칸과 같아야 한다(5테마 × 1440·768·390). 클래식 막대는 머리 없는
   브라우저에서 재현되지 않으므로, 목록에 투명 오른쪽 테두리로 막대 두께와
   같은 폭을 차지하게 하고 실측 변수가 그 두께만큼 구역을 넓히는지 확인한다
   (테두리와 스크롤 막대는 content 폭을 같은 방식으로 줄인다).
3. 최근 대화 기본 접힘(#9304): 처음 방문(기억 없음)은 접힘, 기억 "1"은 펼침.
"""

from __future__ import annotations

import json
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import threading

import pytest
import unittest

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import sync_playwright

STATIC = Path(__file__).resolve().parents[1] / "static"
THEMES = ["padiem-glass", "light", "dark", "cinematic", "padiem-home"]
SIGNED_IN = {
    "ready": True, "authenticated": True, "history_ready": True,
    "user": {"name": "검증 사용자", "email": "verify@example.local", "id": "usr_fixture", "picture": None},
}
CONVS = {"ok": True, "conversations": [
    {"id": f"c{i:02d}", "title": f"최근 대화 예시 제목 {i+1}", "pinned": i == 0,
     "updated_at": "2026-12-06T09:00:00Z"}
    for i in range(24)
]}


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC), **kwargs)

    def log_message(self, *args):
        pass


GEOMETRY_JS = """() => {
  const box = el => { if (!el) return null; const b = el.getBoundingClientRect();
    return {x: Math.round(b.x * 10) / 10, r: Math.round((b.x + b.width) * 10) / 10,
            w: Math.round(b.width * 10) / 10}; };
  const cell = [...document.querySelectorAll('#workspaceNav .side-item')]
    .find(el => el.offsetParent && !el.disabled);
  const tool = [...document.querySelectorAll('.sidebar-bottom-tools .side-item')]
    .find(el => el.offsetParent && !el.hidden);
  const row = document.querySelector('#historyList .history-row');
  const heading = document.querySelector('#historySection > .section-heading-row');
  const list = document.getElementById('historyList');
  const section = document.getElementById('historySection');
  const bottom = document.querySelector('.sidebar-bottom');
  const toggle = document.getElementById('historyToggleButton');
  return {
    cell: box(cell), tool: box(tool), row: box(row), heading: box(heading),
    listScrollbar: list ? list.offsetWidth - list.clientWidth : null,
    sectionMarginRight: section ? getComputedStyle(section).marginRight : null,
    bottomBackground: bottom ? getComputedStyle(bottom).backgroundColor : null,
    expanded: toggle ? toggle.getAttribute('aria-expanded') : null,
    rows: document.querySelectorAll('#historyList .history-row').length,
  };
}"""


class SidebarLegalAndHistoryScroll(unittest.TestCase):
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

    def open(self, width, height, expanded_memory=None):
        ctx = self.browser.new_context(viewport={"width": width, "height": height}, locale="ko-KR")
        if expanded_memory is not None:
            ctx.add_init_script(
                "try { window.localStorage.setItem("
                "'padiem.chat.sidebar.historyExpanded', '" + ("1" if expanded_memory else "0") + "'); }"
                " catch (e) {}"
            )
        page = ctx.new_page()
        page.on("pageerror", lambda err: self.fail(f"page error: {err}"))

        def auth_route(route):
            route.fulfill(status=200, content_type="application/json", body=json.dumps(SIGNED_IN))

        def conv_route(route):
            route.fulfill(status=200, content_type="application/json", body=json.dumps(CONVS))

        page.route("**/api/auth/status", auth_route)
        page.route("**/api/conversations*", conv_route)
        page.goto(f"http://127.0.0.1:{self.port}", wait_until="domcontentloaded")
        page.wait_for_timeout(900)
        if width <= 920:
            page.wait_for_selector("#mobileMenu", state="visible", timeout=15_000)
            page.click("#mobileMenu", timeout=3000)
            page.wait_for_timeout(400)
        return ctx, page

    def expand_history(self, page):
        page.evaluate("""() => { const b = document.getElementById('historyToggleButton');
          if (b && b.getAttribute('aria-expanded') !== 'true') b.click(); }""")
        page.wait_for_timeout(500)

    def test_history_rows_share_the_cell_edges_in_every_theme_and_width(self):
        for width, height in ((1440, 900), (768, 1024), (390, 844)):
            for theme in THEMES:
                ctx, page = self.open(width, height, expanded_memory=True)
                try:
                    page.evaluate("t => document.documentElement.setAttribute('data-theme', t)", theme)
                    page.wait_for_timeout(600)
                    self.expand_history(page)
                    label = f"{theme} {width}"
                    m = page.evaluate(GEOMETRY_JS)
                    self.assertTrue(m["row"], label)
                    for other in (m["cell"], m["tool"]):
                        self.assertEqual(m["row"]["x"], other["x"], (label, m))
                        self.assertEqual(m["row"]["r"], other["r"], (label, m))
                finally:
                    ctx.close()

    def test_measured_scrollbar_thickness_moves_the_rows_not_their_width(self):
        """클래식 스크롤 막대 두께를 투명 테두리로 재현해 같은 계산을 확인한다."""
        ctx, page = self.open(1440, 900, expanded_memory=True)
        try:
            page.evaluate("() => document.documentElement.setAttribute('data-theme', 'light')")
            self.expand_history(page)
            before = page.evaluate(GEOMETRY_JS)
            self.assertEqual(before["listScrollbar"], 0, before)
            # 9px짜리 오른쪽 테두리는 스크롤 막대 9px과 content 폭을 같게 줄인다.
            # 실측 모듈이 이 두께를 변수로 넣으면 구역이 9px 넓어져 행 폭이 유지된다.
            page.add_style_tag(content=(
                "#historyList { border-right: 9px solid transparent !important; }"))
            page.wait_for_timeout(400)
            after = page.evaluate(GEOMETRY_JS)
            self.assertEqual(after["listScrollbar"], 9, after)
            self.assertEqual(after["sectionMarginRight"], "-9px", after)
            self.assertEqual(after["row"]["w"], before["row"]["w"], (before, after))
            self.assertEqual(after["row"]["x"], before["row"]["x"], (before, after))
            self.assertEqual(after["row"]["r"], before["row"]["r"], (before, after))
            self.assertEqual(after["heading"]["r"], before["heading"]["r"], (before, after))
        finally:
            ctx.close()

    def test_desktop_bottom_paints_nothing_and_drawer_still_covers_its_rows(self):
        for width, height, expected in (
            (1440, 900, "rgba(0, 0, 0, 0)"),
            (390, 844, None),  # 테마 토큰이라 문자열이 다르다 — 투명하지 않은지만 본다
        ):
            ctx, page = self.open(width, height)
            try:
                page.evaluate("() => document.documentElement.setAttribute('data-theme', 'light')")
                page.wait_for_timeout(400)
                m = page.evaluate(GEOMETRY_JS)
                if expected is not None:
                    self.assertEqual(m["bottomBackground"], expected, width)
                else:
                    self.assertNotEqual(m["bottomBackground"], "rgba(0, 0, 0, 0)", width)
            finally:
                ctx.close()

    def test_history_default_expanded_without_memory_and_honors_memory(self):
        # #9612: 기본 펼침. 기억값이 있으면 그 값을 존중한다(folded remembered -> 접힘).
        for memory, expanded in ((None, "true"), (False, "false"), (True, "true")):
            ctx, page = self.open(1440, 900, expanded_memory=memory)
            try:
                m = page.evaluate(GEOMETRY_JS)
                self.assertEqual(m["expanded"], expanded, memory)
            finally:
                ctx.close()


if __name__ == "__main__":
    unittest.main()

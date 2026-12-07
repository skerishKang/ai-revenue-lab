"""#9564 1차 — 사이드바 구역 줄 전체 누르기·펼침 아이콘 통일·접힘 빈 공간 제거.

계약:
1. "프로젝트"·"최근 대화" 줄 전체가 하나의 단추(aria-expanded, 44px 이상,
   Enter·Space 토글, 초점 표시)다. "프로젝트"의 + 단추는 따로 눌린다.
2. 펼침 표시는 앱 공통 꺾쇠(.sidebar-disclosure-icon) 하나다: 닫힘 ›,
   열림 ⌄ 회전. 사이드바 구역·유틸 셰브론·Claw 접힘 summary가 같은 규칙을 쓴다.
3. 접힌 "최근 대화" 아래 빈 공간이 없다(A안): .sidebar-footer의
   margin-top:auto가 접힘 동안 거둬지고, 아래 도구 모음이 줄 바로 아래에 붙는다.
   펼치면 목록이 그 구역 안에서 스크롤한다.
4. 기존 동작 유지: 기억 없는 첫 방문은 접힘(#9304), 펼칠 때 한 페이지씩 읽는다.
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

GEO_JS = """() => {
  const box = el => { if (!el) return null; const b = el.getBoundingClientRect();
    return {x: Math.round(b.x * 10) / 10, y: Math.round(b.y * 10) / 10,
            r: Math.round((b.x + b.width) * 10) / 10, b: Math.round((b.y + b.height) * 10) / 10,
            w: Math.round(b.width * 10) / 10, h: Math.round(b.height * 10) / 10}; };
  const row = el => el ? el.getBoundingClientRect() : null;
  const sec = document.getElementById('historySection');
  const btn = document.getElementById('historyToggleButton');
  const footer = document.querySelector('.sidebar-footer');
  const tools = document.querySelector('.sidebar-bottom-tools');
  const firstTool = tools ? tools.querySelector('.side-item:not([hidden])') : null;
  const label = btn ? btn.querySelector('.sidebar-section-toggle-label') : null;
  const icon = btn ? btn.querySelector('.sidebar-disclosure-icon') : null;
  const secR = row(sec), btnR = row(btn), labR = row(label), icoR = row(icon);
  const toolR = row(firstTool);
  return {
    sectionHidden: sec ? sec.hidden : null,
    sectionCollapsed: sec ? sec.classList.contains('is-collapsed') : null,
    expanded: btn ? btn.getAttribute('aria-expanded') : null,
    btnBox: btnR ? {w: Math.round(btnR.width * 10) / 10, h: Math.round(btnR.height * 10) / 10,
                    x: Math.round(btnR.x * 10) / 10, r: Math.round((btnR.x + btnR.width) * 10) / 10,
                    y: Math.round(btnR.y * 10) / 10} : null,
    labelInside: !!(btnR && labR && labR.x >= btnR.x && labR.y >= btnR.y
                   && labR.x + labR.width <= btnR.x + btnR.width
                   && labR.y + labR.height <= btnR.y + btnR.height),
    iconInside: !!(btnR && icoR && icoR.x >= btnR.x && icoR.y >= btnR.y
                   && icoR.x + icoR.width <= btnR.x + btnR.width
                   && icoR.y + icoR.height <= btnR.y + btnR.height),
    iconClass: icon ? icon.className : null,
    footerMarginTop: footer ? getComputedStyle(footer).marginTop : null,
    gapFolded: (secR && toolR) ? Math.round((toolR.y - secR.bottom) * 10) / 10 : null,
    toolsPadTop: tools ? parseFloat(getComputedStyle(tools).paddingTop) : null,
    toolsBorderTop: tools ? parseFloat(getComputedStyle(tools).borderTopWidth) : null,
    rows: document.querySelectorAll('#historyList .history-row').length,
  };
}"""


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC), **kwargs)

    def log_message(self, *args):
        pass


class SidebarWholeRowToggle9564(unittest.TestCase):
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

    def open(self, width=1440, height=900, expanded_memory=None, theme="light"):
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
        page.evaluate("t => document.documentElement.setAttribute('data-theme', t)", theme)
        page.wait_for_timeout(300)
        if width <= 920:
            page.wait_for_selector("#mobileMenu", state="visible", timeout=15_000)
            page.click("#mobileMenu", timeout=3000)
            page.wait_for_timeout(400)
        return ctx, page

    def test_whole_row_button_expands_and_folds_by_mouse_and_keyboard(self):
        ctx, page = self.open()
        try:
            m = page.evaluate(GEO_JS)
            self.assertEqual(m["expanded"], "false")          # 첫 방문 접힘(#9304)
            self.assertTrue(m["sectionCollapsed"])
            self.assertGreaterEqual(m["btnBox"]["h"], 44)      # 누름 영역 44px 이상
            self.assertTrue(m["labelInside"])                  # 글자가 단추 안
            self.assertTrue(m["iconInside"])                   # 아이콘이 단추 안
            self.assertIn("sidebar-disclosure-icon", m["iconClass"] or "")
            # 줄 아무 곳(글자 위치)을 눌러도 펼친다.
            page.locator("#historyToggleButton .sidebar-section-toggle-label").click()
            page.wait_for_timeout(500)
            m = page.evaluate(GEO_JS)
            self.assertEqual(m["expanded"], "true")
            self.assertFalse(m["sectionCollapsed"])
            self.assertGreater(m["rows"], 0)
            # 키보드 Enter로 접는다.
            page.focus("#historyToggleButton")
            page.keyboard.press("Enter")
            page.wait_for_timeout(400)
            m = page.evaluate(GEO_JS)
            self.assertEqual(m["expanded"], "false")
            # 키보드 Space로 다시 펼친다.
            page.keyboard.press(" ")
            page.wait_for_timeout(400)
            m = page.evaluate(GEO_JS)
            self.assertEqual(m["expanded"], "true")
        finally:
            ctx.close()

    def test_folded_gap_is_removed_and_expanded_list_scrolls_in_its_section(self):
        ctx, page = self.open()
        try:
            page.wait_for_timeout(300)
            folded = page.evaluate(GEO_JS)
            self.assertEqual(folded["expanded"], "false")
            self.assertEqual(folded["footerMarginTop"], "0px")   # 빈 공간 마진 제거
            # 접힌 구역 아래 끝과 다음 도구 모음 위 끝 사이의 틈은 도구 모음
            # 자체 여백(padding-top+border)뿐이다 — 빈 공간이 끼지 않는다.
            # #9564 2차: "최근 작업" 구역(제목 줄 44px + 위 margin 12px)이
            # 최근 대화 아래에 있어, 틈은 도구 여백 + 새 구역 높이만큼이다.
            gap_now = page.evaluate("""() => {
              const runs = document.getElementById('runsSection');
              const tools = document.querySelector('.sidebar-bottom-tools');
              if (!runs || !tools) return null;
              const runsR = runs.getBoundingClientRect();
              const firstTool = tools.querySelector('.side-item:not([hidden])');
              const toolR = firstTool ? firstTool.getBoundingClientRect() : null;
              return {
                runsH: Math.round(runsR.height * 10) / 10,
                betweenRunsAndTools: toolR ? Math.round((toolR.y - runsR.bottom) * 10) / 10 : null,
                toolsPadTop: parseFloat(getComputedStyle(tools).paddingTop),
                toolsBorderTop: parseFloat(getComputedStyle(tools).borderTopWidth),
              };
            }""")
            self.assertEqual(abs(gap_now["betweenRunsAndTools"]
                                 - (gap_now["toolsPadTop"] + gap_now["toolsBorderTop"])) < 1.5, True, gap_now)
            self.assertGreaterEqual(gap_now["runsH"], 44, gap_now)
            page.locator("#historyToggleButton").click()
            page.wait_for_timeout(600)
            opened = page.evaluate(GEO_JS)
            # #9564 2차: "최근 작업"이 접혀 있으면 footer 마진은 그대로다
            # (두 구역 모두 접혔을 때만 빈 공간이 사라진다). 둘 다 펼치면 원래 배치.
            self.assertEqual(opened["footerMarginTop"], "0px")
            page.locator("#runsToggleButton").click()
            page.wait_for_timeout(600)
            opened_both = page.evaluate(GEO_JS)
            self.assertNotEqual(opened_both["footerMarginTop"], "0px")  # 둘 다 펼치면 원래 배치
            # 목록은 그 구역 안에서 스크롤한다: #historyList가 스크롤 통로다.
            scroll = page.evaluate("""() => {
              const list = document.getElementById('historyList');
              const sec = document.getElementById('historySection');
              const tools = document.querySelector('.sidebar-bottom-tools');
              const listR = list.getBoundingClientRect(), secR = sec.getBoundingClientRect();
              const toolR = tools.getBoundingClientRect();
              return {
                scrollable: list.scrollHeight > list.clientHeight,
                listInsideSection: listR.bottom <= secR.bottom + 0.5 && listR.top >= secR.top,
                sectionAboveTools: secR.bottom <= toolR.top + 0.5,
                sectionOverflow: getComputedStyle(sec).overflow,
              };
            }""")
            self.assertTrue(scroll["scrollable"], scroll)
            self.assertTrue(scroll["listInsideSection"], scroll)
            self.assertTrue(scroll["sectionAboveTools"], scroll)
            self.assertEqual(scroll["sectionOverflow"], "hidden")
        finally:
            ctx.close()

    def test_projects_row_and_plus_button_are_independent(self):
        ctx, page = self.open()
        try:
            result = page.evaluate("""() => {
              const sec = document.getElementById('projectsSection');
              const btn = document.getElementById('projectsToggleButton');
              const create = document.getElementById('projectCreateButton');
              if (!sec || !btn || !create) return {missing: true};
              const secR = sec.getBoundingClientRect();
              const btnR = btn.getBoundingClientRect();
              const crR = create.getBoundingClientRect();
              const label = btn.querySelector('.sidebar-section-toggle-label');
              return {
                hidden: sec.hidden,
                expanded: btn.getAttribute('aria-expanded'),
                btnH: Math.round(btnR.height * 10) / 10,
                labelInBtn: !!label && label.getBoundingClientRect().x >= btnR.x,
                createOutsideBtn: !(crR.x >= btnR.x && crR.x + crR.width <= btnR.x + btnR.width),
                createRight: Math.round((crR.x + crR.width) * 10) / 10,
                sectionRight: Math.round((secR.x + secR.width) * 10) / 10,
              };
            }""")
            if not result.get("missing"):
                self.assertGreaterEqual(result["btnH"], 44, result)
                self.assertTrue(result["labelInBtn"], result)
                self.assertTrue(result["createOutsideBtn"], result)
                before = result["expanded"]
                page.locator("#projectsToggleButton .sidebar-section-toggle-label").click()
                page.wait_for_timeout(300)
                after = page.locator("#projectsToggleButton").get_attribute("aria-expanded")
                self.assertNotEqual(before, after)
                # + 단추를 눌러도 접기 상태가 바뀌지 않는다(따로 동작).
                state = page.locator("#projectsToggleButton").get_attribute("aria-expanded")
                page.locator("#projectCreateButton").click()
                page.wait_for_timeout(300)
                self.assertEqual(page.locator("#projectsToggleButton").get_attribute("aria-expanded"), state)
        finally:
            ctx.close()

    def test_shared_disclosure_icon_in_sidebar_and_claw(self):
        ctx, page = self.open()
        try:
            page.evaluate("""() => {
              const shell = document.querySelector('.app-shell');
              if (shell) shell.dataset.state = 'claw';
            }""")
            page.wait_for_timeout(400)
            result = page.evaluate("""() => {
              const iconOf = sel => {
                const el = document.querySelector(sel);
                if (!el) return null;
                const cs = getComputedStyle(el);
                return {
                  cls: el.className,
                  borderTop: cs.borderTopWidth + ' ' + cs.borderTopStyle,
                  borderRight: cs.borderRightWidth + ' ' + cs.borderRightStyle,
                  text: el.textContent,
                  transform: cs.transform,
                };
              };
              const caret = document.querySelector('.claw-disclosure .claw-disclosure-caret');
              const util = document.querySelector('#utilNavButton .side-chevron');
              const section = document.querySelector('#historyToggleButton .sidebar-disclosure-icon');
              return {
                caret: caret ? {cls: caret.className, text: caret.textContent} : null,
                util: util ? {cls: util.className, text: util.textContent} : null,
                section: section ? {cls: section.className, text: section.textContent} : null,
                historyIcon: iconOf('#historyToggleButton .sidebar-disclosure-icon'),
              };
            }""")
            for label in ("caret", "util", "section"):
                self.assertIsNotNone(result[label], label)
                self.assertIn("sidebar-disclosure-icon", result[label]["cls"], label)
                self.assertEqual(result[label]["text"], "", label)  # 글자 기호가 아니다
            self.assertEqual(result["historyIcon"]["borderTop"], "2px solid")
            self.assertEqual(result["historyIcon"]["borderRight"], "2px solid")
        finally:
            ctx.close()

    def test_folded_gap_holds_in_every_theme_and_width(self):
        for width, height in ((1440, 900), (768, 1024), (390, 844)):
            for theme in THEMES:
                ctx, page = self.open(width, height, theme=theme)
                try:
                    page.wait_for_timeout(300)
                    m = page.evaluate(GEO_JS)
                    label = f"{theme} {width}"
                    self.assertEqual(m["expanded"], "false", (label, m))
                    self.assertEqual(m["footerMarginTop"], "0px", (label, m))
                    # 너비별로 틈이 달라진다(모바일 서랍은 도구 모음 위 여백이
                    # 따로 있다). 계약은 틈이 도구 모음 자체 여백을 넘지 않는 것:
                    # 접힘 빈 공간(margin-top:auto 몫)이 틈에 끼지 않는다.
                    # #9564 2차: 틈에는 "최근 작업" 구역 높이가 포함된다.
                    runs_gap = page.evaluate("""() => {
                      const runs = document.getElementById('runsSection');
                      const tools = document.querySelector('.sidebar-bottom-tools');
                      if (!runs || !tools) return null;
                      const runsR = runs.getBoundingClientRect();
                      const firstTool = tools.querySelector('.side-item:not([hidden])');
                      const toolR = firstTool ? firstTool.getBoundingClientRect() : null;
                      return {
                        betweenRunsAndTools: toolR ? Math.round((toolR.y - runsR.bottom) * 10) / 10 : null,
                        toolsPadTop: parseFloat(getComputedStyle(tools).paddingTop),
                        toolsBorderTop: parseFloat(getComputedStyle(tools).borderTopWidth),
                      };
                    }""")
                    self.assertLessEqual(runs_gap["betweenRunsAndTools"],
                                         runs_gap["toolsPadTop"] + runs_gap["toolsBorderTop"] + 12,
                                         (label, runs_gap))
                    self.assertGreaterEqual(m["btnBox"]["h"], 44, (label, m))
                finally:
                    ctx.close()


if __name__ == "__main__":
    unittest.main()

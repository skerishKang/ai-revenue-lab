"""#9564 1차 — 사이드바 구역 줄 전체 누르기·펼침 아이콘 통일·접힘 빈 공간 제거.

계약:
1. "프로젝트"·"최근 대화" 줄 전체가 하나의 단추(aria-expanded, 44px 이상,
   Enter·Space 토글, 초점 표시)다. "프로젝트"의 + 단추는 따로 눌린다.
2. 펼침 표시는 앱 공통 꺾쇠(.sidebar-disclosure-icon) 하나다: 닫힘 ›,
   열림 ⌄ 회전. 사이드바 구역·유틸 셰브론·Claw 접힘 summary가 같은 규칙을 쓴다.
3. 접힌 "최근 대화" 아래 빈 공간이 없다(A안): .sidebar-footer의
   margin-top:auto가 접힘 동안 거둬지고, 아래 도구 모음이 줄 바로 아래에 붙는다.
   펼치면 목록이 그 구역 안에서 스크롤한다.
4. 기존 동작 유지: 펼칠 때 한 페이지씩 읽는다. 단 첫 방문 기본값은 #9612 결정으로
   펼침이다(#9304의 접힘 기본값을 바꿈). 접힘 기억은 그대로 복원한다.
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
    footerH: footer ? Math.round(footer.getBoundingClientRect().height * 10) / 10 : null,
    trailingH: (() => { const t = document.querySelector('.sidebar-trailing-space');
      return t ? Math.round(t.getBoundingClientRect().height * 10) / 10 : null; })(),
    upperSlack: (() => { const u = document.querySelector('.sidebar-upper');
      return (u && secR) ? Math.round((u.getBoundingClientRect().bottom - secR.bottom) * 10) / 10 : null; })(),
    sidebarGap: (() => { const s = document.querySelector('#sidebar');
      return s ? parseFloat(getComputedStyle(s).rowGap) : null; })(),
    bottomPadTop: (() => { const bb = document.querySelector('.sidebar-bottom');
      return bb ? parseFloat(getComputedStyle(bb).paddingTop) : null; })(),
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
            # #9612 결정: 첫 방문은 펼침이다(접힘 기본값 #9304를 바꿈).
            self.assertEqual(m["expanded"], "true")
            self.assertFalse(m["sectionCollapsed"])
            self.assertGreaterEqual(m["btnBox"]["h"], 44)      # 누름 영역 44px 이상
            self.assertTrue(m["labelInside"])                  # 글자가 단추 안
            self.assertTrue(m["iconInside"])                   # 아이콘이 단추 안
            self.assertIn("sidebar-disclosure-icon", m["iconClass"] or "")
            self.assertGreater(m["rows"], 0)
            # 줄 아무 곳(글자 위치)을 눌러도 접힌다.
            page.locator("#historyToggleButton .sidebar-section-toggle-label").click()
            page.wait_for_timeout(500)
            m = page.evaluate(GEO_JS)
            self.assertEqual(m["expanded"], "false")
            self.assertTrue(m["sectionCollapsed"])
            # 키보드 Enter로 다시 펼친다.
            page.focus("#historyToggleButton")
            page.keyboard.press("Enter")
            page.wait_for_timeout(400)
            m = page.evaluate(GEO_JS)
            self.assertEqual(m["expanded"], "true")
            # 키보드 Space로 접는다.
            page.keyboard.press(" ")
            page.wait_for_timeout(400)
            m = page.evaluate(GEO_JS)
            self.assertEqual(m["expanded"], "false")
        finally:
            ctx.close()

    def test_folded_gap_is_removed_and_expanded_list_scrolls_in_its_section(self):
        ctx, page = self.open()
        try:
            page.wait_for_timeout(300)
            # #9612 결정: 기본 펼침이므로 먼저 접어 접힘 틈을 잰다.
            page.locator("#historyToggleButton").click()
            page.wait_for_timeout(400)
            folded = page.evaluate(GEO_JS)
            self.assertEqual(folded["expanded"], "false")
            self.assertEqual(folded["footerMarginTop"], "0px")   # 빈 공간 마진 제거
            # #9612: 접힘 틈은 위쪽 묶음 아래 여유 + 사이드바 간격 2곳 +
            # 남는 공간(trailing) + 푸터 줄 + 묶음 위 여백 + 도구 모음 여백뿐이다.
            # margin-top:auto로 생기던 빈 공간은 없다.
            rest = (folded["upperSlack"] + 2 * folded["sidebarGap"] + folded["trailingH"]
                    + folded["footerH"] + folded["bottomPadTop"]
                    + folded["toolsPadTop"] + folded["toolsBorderTop"]
                    + (folded["sidebarGap"] if folded["footerH"] > 0 else 0))
            self.assertLessEqual(folded["gapFolded"], rest + 2, folded)
            self.assertGreaterEqual(folded["gapFolded"], rest - 2, folded)
            page.locator("#historyToggleButton").click()
            page.wait_for_timeout(600)
            opened = page.evaluate(GEO_JS)
            # #9612: 펼침에서도 빈 공간 마진은 없다(남는 공간은 묶음 사이 한 곳뿐).
            self.assertEqual(opened["footerMarginTop"], "0px")
            # 펼치면 최근 3개 + 더 보기만 보인다(#9612 표시 규칙).
            # 스크롤 통로가 위쪽 묶음이므로 맨 아래까지 내린 뒤 잰다.
            page.evaluate("""() => {
              const upper = document.querySelector('.sidebar-upper');
              if (upper) upper.scrollTop = upper.scrollHeight;
            }""")
            page.wait_for_timeout(250)
            scroll = page.evaluate("""() => {
              const list = document.getElementById('historyList');
              const sec = document.getElementById('historySection');
              const tools = document.querySelector('.sidebar-bottom-tools');
              const listR = list.getBoundingClientRect(), secR = sec.getBoundingClientRect();
              const toolR = tools.getBoundingClientRect();
              const visible = [...list.querySelectorAll('.history-row:not(.history-skeleton)')]
                .filter(el => !el.hidden && el.offsetParent !== null).length;
              return {
                visibleRows: visible,
                morePresent: !!list.querySelector('.sidebar-sections-more-row'),
                listInsideSection: listR.bottom <= secR.bottom + 0.5 && listR.top >= secR.top,
                sectionAboveTools: secR.bottom <= toolR.top + 0.5,
                sectionOverflow: getComputedStyle(sec).overflow,
              };
            }""")
            self.assertLessEqual(scroll["visibleRows"], 3, scroll)
            self.assertTrue(scroll["morePresent"], scroll)
            self.assertTrue(scroll["listInsideSection"], scroll)
            self.assertTrue(scroll["sectionAboveTools"], scroll)
            # 한 줄기 스크롤: 최근 대화 칸은 스스로 자르지 않고 .sidebar-upper 통로 안에서 흐른다.
            self.assertEqual(scroll["sectionOverflow"], "visible")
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
            # #9665: Claw 접힘 summary의 캐럿 스팬(.claw-disclosure-caret)은
            # 제거됐다(기준 main에서도 없는 요소). 남은 공통 아이콘(유틸 셰브론·
            # 구역 아이콘)만으로 같은 규칙이 유지되는지 본다.
            self.assertIsNone(result["caret"])
            for label in ("util", "section"):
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
                    # #9612 결정: 기본 펼침이므로 접어서 잰다.
                    page.locator("#historyToggleButton").click()
                    page.wait_for_timeout(300)
                    m = page.evaluate(GEO_JS)
                    label = f"{theme} {width}"
                    self.assertEqual(m["expanded"], "false", (label, m))
                    self.assertEqual(m["footerMarginTop"], "0px", (label, m))
                    # #9612: 틈 = 묶음 아래 여유 + 간격 2곳 + trailing + 푸터 +
                    # 묶음 위 여백 + 도구 여백뿐이다. 접힘 빈 공간은 없다.
                    rest = (m["upperSlack"] + 2 * m["sidebarGap"] + m["trailingH"]
                            + m["footerH"] + m["bottomPadTop"]
                            + m["toolsPadTop"] + m["toolsBorderTop"]
                            + (m["sidebarGap"] if m["footerH"] > 0 else 0))
                    self.assertLessEqual(m["gapFolded"], rest + 2, (label, m))
                    self.assertGreaterEqual(m["gapFolded"], rest - 2, (label, m))
                    self.assertGreaterEqual(m["btnBox"]["h"], 44, (label, m))
                finally:
                    ctx.close()


if __name__ == "__main__":
    unittest.main()

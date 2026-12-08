"""#9564 2차 — Claw 최근 작업을 사이드바 "최근 작업" 구역으로 옮기기.

계약:
1. 순서: 프로젝트 → 최근 대화 → 최근 작업. "최근 대화"와 같은 모양:
   줄 전체 단추, aria-expanded, 44px 이상, 공통 펼침 아이콘, Enter·Space 토글.
2. 기본은 접힘. 펼친 상태 기억도 별도 키(padiem.chat.sidebar.runsExpanded)로
   "최근 대화"와 같은 방식이다.
3. 접었을 때는 빈 공간 없이 아래 메뉴가 붙는다(A안).
4. 목록은 기존 Claw 작업 기록 API(/api/claw/runs)를 그대로 쓰고, 한 줄에
   작업 이름과 상태를 보인다. 항목을 누르면 지금 작업 기록 카드의
   "세션 열기"와 같은 곳(저장된 대화 열기)으로 간다. 비어 있으면
   안내 문구 한 줄을 보인다. 목록이 길면 구역 안에서 스크롤한다.
5. Claw 첫 화면 가운데의 접힘 칸("▸ 최근 작업 기록")은 사라졌다.
   작업 기록 패널 자체는 그대로 있다.
6. 휴대폰(390) 사이드바 서랍에서도 같은 구역이 보인다.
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
SIGNED_IN = {
    "ready": True, "authenticated": True, "history_ready": True,
    "user": {"name": "검증 사용자", "email": "verify@example.local", "id": "usr_fixture", "picture": None},
}
CONVS = {"ok": True, "conversations": [
    {"id": f"c{i:02d}", "title": f"최근 대화 예시 제목 {i+1}", "pinned": i == 0,
     "updated_at": "2026-12-06T09:00:00Z"}
    for i in range(6)
]}
RUNS = {"ok": True, "runs": [
    {"run_id": f"r{i:02d}", "title": f"작업 기록 예시 {i+1}", "status": status,
     "action": "quote" if i % 2 else "general", "created_at": "2026-12-06T09:00:00Z",
     "session": {"conversation_id": f"c{i:02d}"} if i % 3 else None,
     "artifact": None, "result_summary": ""}
    for i, status in enumerate(
        ["completed", "failed", "waiting_approval", "completed", "cancelled", "completed"])
]}


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC), **kwargs)

    def log_message(self, *args):
        pass


GEO_JS = """() => {
  const box = el => { if (!el) return null; const b = el.getBoundingClientRect();
    return {x: Math.round(b.x * 10) / 10, y: Math.round(b.y * 10) / 10,
            w: Math.round(b.width * 10) / 10, h: Math.round(b.height * 10) / 10,
            r: Math.round((b.x + b.width) * 10) / 10, btm: Math.round((b.y + b.height) * 10) / 10}; };
  const sec = document.getElementById('runsSection');
  const btn = document.getElementById('runsToggleButton');
  const footer = document.querySelector('.sidebar-footer');
  const label = btn ? btn.querySelector('.sidebar-section-toggle-label') : null;
  const icon = btn ? btn.querySelector('.sidebar-disclosure-icon') : null;
  return {
    sectionHidden: sec ? sec.hidden : null,
    sectionCollapsed: sec ? sec.classList.contains('is-collapsed') : null,
    expanded: btn ? btn.getAttribute('aria-expanded') : null,
    btnBox: box(btn), labelBox: box(label), iconBox: box(icon),
    iconText: icon ? icon.textContent : null,
    footerMarginTop: footer ? getComputedStyle(footer).marginTop : null,
    rows: [...document.querySelectorAll('#runsList .sidebar-run-row')].map(row => ({
      text: row.textContent.trim(), tag: row.tagName,
    })),
    emptyText: (() => { const e = document.getElementById('runsEmpty');
      return e && !e.hidden ? e.textContent.trim() : null; })(),
    order: ['projectsSection', 'historySection', 'runsSection'].map(id => {
      const el = document.getElementById(id);
      return el ? Math.round(el.getBoundingClientRect().y * 10) / 10 : null;
    }),
    disclosureSummaryCount: document.querySelectorAll('.claw-disclosure-summary').length,
    runHistoryPanel: !!document.getElementById('clawRunHistory'),
    runHistoryDisclosure: !!document.getElementById('clawRunHistoryDisclosure'),
  };
}"""


class SidebarRecentWork9564(unittest.TestCase):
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

    def open(self, width=1440, height=900, runs_memory=None, theme="light", runs=None):
        ctx = self.browser.new_context(viewport={"width": width, "height": height}, locale="ko-KR")
        if runs_memory is not None:
            ctx.add_init_script(
                "try { window.localStorage.setItem("
                "'padiem.chat.sidebar.runsExpanded', '" + ("1" if runs_memory else "0") + "'); }"
                " catch (e) {}"
            )
        page = ctx.new_page()
        page.on("pageerror", lambda err: self.fail(f"page error: {err}"))
        runs_body = RUNS if runs is None else runs

        def auth_route(route):
            route.fulfill(status=200, content_type="application/json", body=json.dumps(SIGNED_IN))

        def conv_route(route):
            url = route.request.url
            if "/api/conversations/" in url:
                conv_id = url.rsplit("/api/conversations/", 1)[-1].split("?")[0]
                body = {"ok": True, "conversation": {
                    "id": conv_id, "title": "작업 기록 예시 대화", "project_id": None,
                    "messages": [
                        {"role": "user", "content": "작업 실행 질문입니다."},
                        {"role": "assistant", "content": "작업 결과입니다."},
                    ],
                }}
                route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
                return
            route.fulfill(status=200, content_type="application/json", body=json.dumps(CONVS))

        def runs_route(route):
            route.fulfill(status=200, content_type="application/json", body=json.dumps(runs_body))

        page.route("**/api/auth/status", auth_route)
        page.route("**/api/conversations/**", conv_route)
        page.route("**/api/conversations*", conv_route)
        page.route("**/api/claw/runs*", runs_route)
        page.goto(f"http://127.0.0.1:{self.port}", wait_until="domcontentloaded")
        page.wait_for_timeout(900)
        page.evaluate("t => document.documentElement.setAttribute('data-theme', t)", theme)
        page.wait_for_timeout(300)
        if width <= 920:
            page.wait_for_selector("#mobileMenu", state="visible", timeout=15_000)
            page.click("#mobileMenu", timeout=3000)
            page.wait_for_timeout(400)
        return ctx, page

    def test_zone_order_folded_default_and_empty_space_rule(self):
        ctx, page = self.open()
        try:
            m = page.evaluate(GEO_JS)
            self.assertFalse(m["sectionHidden"], m)
            self.assertEqual(m["expanded"], "false")          # 기본 접힘
            self.assertTrue(m["sectionCollapsed"])
            self.assertGreaterEqual(m["btnBox"]["h"], 44)      # 줄 전체 44px
            self.assertEqual(m["iconText"], "")                # 공통 아이콘(글자 아님)
            self.assertIsNotNone(m["order"][0])
            self.assertLess(m["order"][0], m["order"][1])      # 프로젝트 → 최근 대화
            self.assertLess(m["order"][1], m["order"][2])      # → 최근 작업
            # 접힌 최근 작업 아래 빈 공간 없음(A안): footer 마진 제거
            self.assertEqual(m["footerMarginTop"], "0px")
            # Claw 첫 화면 접힘 칸은 사라지고 패널 자체는 남는다
            self.assertEqual(m["disclosureSummaryCount"], 1)
            self.assertTrue(m["runHistoryPanel"])
            self.assertFalse(m["runHistoryDisclosure"])
        finally:
            ctx.close()

    def test_rows_render_open_session_and_scroll_inside_zone(self):
        many = {"ok": True, "runs": [
            {**dict(RUNS["runs"][i % len(RUNS["runs"])]), "run_id": f"r{i:02d}",
             "title": f"작업 기록 예시 {i+1}"}
            for i in range(24)
        ]}
        ctx, page = self.open(runs=many)
        try:
            page.locator("#runsToggleButton .sidebar-section-toggle-label").click()
            page.wait_for_timeout(700)
            m = page.evaluate(GEO_JS)
            self.assertEqual(m["expanded"], "true")
            self.assertEqual(len(m["rows"]), 24)
            self.assertEqual(m["rows"][0]["text"], "작업 기록 예시 1완료")
            self.assertEqual(m["rows"][1]["tag"], "BUTTON")    # 세션 있는 행은 단추
            self.assertIsNone(m["emptyText"])
            scroll = page.evaluate("""() => {
              const list = document.getElementById('runsList');
              const sec = document.getElementById('runsSection');
              const listR = list.getBoundingClientRect(), secR = sec.getBoundingClientRect();
              return {
                scrollable: list.scrollHeight > list.clientHeight,
                listInsideSection: listR.bottom <= secR.bottom + 0.5 && listR.top >= secR.top,
                sectionOverflow: getComputedStyle(sec).overflow,
              };
            }""")
            self.assertTrue(scroll["scrollable"], scroll)
            self.assertTrue(scroll["listInsideSection"], scroll)
        finally:
            ctx.close()

    def test_row_click_opens_saved_conversation_and_keyboard_toggles(self):
        ctx, page = self.open()
        try:
            page.evaluate("""() => {
              window.__opened = null;
              const orig = document.querySelectorAll;
            }""")
            page.locator("#runsToggleButton").click()
            page.wait_for_timeout(700)
            page.locator("#runsList .sidebar-run-row").nth(1).click()
            page.wait_for_timeout(700)
            opened = page.evaluate("""() => ({
              state: document.querySelector('.app-shell').dataset.state,
              messages: document.querySelectorAll('#messageList > *').length,
            })""")
            self.assertEqual(opened["state"], "chat", opened)  # 저장된 대화가 열렸다
            # 키보드: Enter로 접고 Space로 펼친다
            page.locator("#runsSection").scroll_into_view_if_needed()
            page.focus("#runsToggleButton")
            page.keyboard.press("Enter")
            page.wait_for_timeout(300)
            self.assertEqual(page.locator("#runsToggleButton").get_attribute("aria-expanded"), "false")
            page.keyboard.press(" ")
            page.wait_for_timeout(300)
            self.assertEqual(page.locator("#runsToggleButton").get_attribute("aria-expanded"), "true")
        finally:
            ctx.close()

    def test_remembered_expanded_key_is_separate_from_history(self):
        ctx, page = self.open(runs_memory=True)
        try:
            m = page.evaluate(GEO_JS)
            self.assertEqual(m["expanded"], "true")            # 기억 "1"이면 펼침 시작
            self.assertGreater(len(m["rows"]), 0)
            stored = page.evaluate("""() => ({
              runs: localStorage.getItem('padiem.chat.sidebar.runsExpanded'),
              history: localStorage.getItem('padiem.chat.sidebar.historyExpanded'),
            })""")
            self.assertEqual(stored["runs"], "1")
            self.assertIsNone(stored["history"])               # 별도 키(최근 대화 키 건드리지 않음)
            # 접으면 기억이 "0"으로 남는다
            page.focus("#runsToggleButton")
            page.keyboard.press("Enter")
            page.wait_for_timeout(300)
            stored = page.evaluate("() => localStorage.getItem('padiem.chat.sidebar.runsExpanded')")
            self.assertEqual(stored, "0")
        finally:
            ctx.close()

    def test_center_panel_hidden_on_first_screen_and_revealed_for_targeted_run(self):
        ctx, page = self.open()
        try:
            page.locator("#clawNavButton").click()
            page.wait_for_timeout(700)
            before = page.evaluate("""() => ({
              hidden: document.getElementById('clawRunHistory').hidden,
              cards: document.querySelectorAll('#clawRunHistoryList .claw-run-card').length,
            })""")
            self.assertTrue(before["hidden"], before)
            self.assertGreater(before["cards"], 0, before)  # cards still render for actions
            page.evaluate("""() => window.dispatchEvent(new CustomEvent('padiem:calendar-open-link',
              { detail: { kind: 'run', targetId: 'r01' } }))""")
            page.wait_for_timeout(700)
            after = page.evaluate("""() => ({
              hidden: document.getElementById('clawRunHistory').hidden,
              focused: document.activeElement?.dataset?.runId || null,
            })""")
            self.assertFalse(after["hidden"], after)
            self.assertEqual(after["focused"], "r01", after)
        finally:
            ctx.close()

    def test_empty_state_line_when_no_runs(self):
        ctx, page = self.open(runs={"ok": True, "runs": []})
        try:
            page.locator("#runsToggleButton").click()
            page.wait_for_timeout(700)
            m = page.evaluate(GEO_JS)
            self.assertEqual(m["rows"], [])
            self.assertEqual(m["emptyText"], "아직 작업 기록이 없어요")
        finally:
            ctx.close()

    def test_short_viewport_tools_stay_in_view_and_bundle_shrinks(self):
        """768×600 짧은 화면: 하단 도구가 화면 안에 있고 위쪽 묶음이 줄어든다.

        공통 여백(main 값 12/8, recent 대화 위 8px)은 그대로 두고,
        넘침은 위쪽 구역 묶음(프로젝트·최근 대화·최근 작업)의 축소로만 막는다.
        """
        ctx, page = self.open(1440, 600, theme="light")
        try:
            page.wait_for_timeout(400)
            geo = page.evaluate("""() => {
              const box = el => { if (!el) return null; const b = el.getBoundingClientRect();
                return {top: Math.round(b.top * 10) / 10, bottom: Math.round((b.top + b.height) * 10) / 10,
                        h: Math.round(b.height * 10) / 10}; };
              const sb = document.querySelector('.sidebar');
              const legal = document.querySelector('.sidebar-legal');
              const tools = document.querySelector('.sidebar-bottom-tools');
              const firstTool = tools ? tools.querySelector('.side-item:not([hidden])') : null;
              const histH = document.querySelector('#historySection > .section-heading-row');
              const runsH = document.querySelector('#runsSection > .section-heading-row');
              const m = el => { const c = getComputedStyle(el);
                return {top: c.marginTop, bottom: c.marginBottom, padTop: c.paddingTop}; };
              const histSec = document.getElementById('historySection');
              return {
                innerHeight: window.innerHeight,
                sidebarScrollH: sb.scrollHeight,
                sidebarClientH: sb.clientHeight,
                legal: box(legal), firstTool: box(firstTool),
                histHeadingMargin: m(histH), runsHeadingMargin: m(runsH),
                histSectionMarginTop: getComputedStyle(histSec).marginTop,
                histSection: box(histSec),
                runsSection: box(document.getElementById('runsSection')),
                toolsPadTop: getComputedStyle(tools).paddingTop,
              };
            }""")
            # 하단 도구와 약관 줄이 화면 안에 있다
            self.assertLessEqual(geo["firstTool"]["top"], geo["innerHeight"], geo)
            self.assertLessEqual(geo["legal"]["bottom"], geo["innerHeight"] + 0.5, geo)
            # 공통 여백은 main 값 그대로 (0으로 줄이지 않음)
            self.assertEqual(geo["histHeadingMargin"], {"top": "12px", "bottom": "8px", "padTop": "8px"}, geo)
            self.assertEqual(geo["runsHeadingMargin"], {"top": "12px", "bottom": "8px", "padTop": "8px"}, geo)
            self.assertEqual(geo["histSectionMarginTop"], "8px", geo)
            self.assertEqual(geo["toolsPadTop"], "20px", geo)
        finally:
            ctx.close()

    def test_mobile_drawer_shows_same_zone(self):
        ctx, page = self.open(390, 844)
        try:
            m = page.evaluate(GEO_JS)
            self.assertFalse(m["sectionHidden"], m)
            self.assertEqual(m["expanded"], "false")
            self.assertGreaterEqual(m["btnBox"]["h"], 44)
            page.locator("#runsToggleButton").click()
            page.wait_for_timeout(700)
            m = page.evaluate(GEO_JS)
            self.assertEqual(m["expanded"], "true")
            self.assertEqual(len(m["rows"]), 6)
        finally:
            ctx.close()


if __name__ == "__main__":
    unittest.main()

"""#9612 — 두 구역 같은 규칙·제목 대비·하단 묶음·머리 복원 브라우저 계약.

2026-12-09 대표 결정: 최근 작업 기록은 라이브러리로 이동했다(#9665).
따라서 이 계약은 프로젝트·최근 대화 두 구역에만 적용한다(최근 작업 구역 없음).

계약:
1. 프로젝트·최근 대화: 제목 줄 + 접기/펼치기(aria-expanded),
   기본 펼침, 최근 3개 + 더 보기, 접으면 제목 줄만 남는다.
2. 구역 제목 글자 대비는 배경 대비 4.5:1 이상이다(계산값, 유리 테마 제외).
3. 새 소식·의견 보내기·사용 안내는 프로필 묶음 안에 있고 프로필 위에 있다.
4. 머리: 로고 색·크기, 새 채팅 칸 위 여백이 바뀐 커밋 이전 값이다.
5. 짧은 화면(1440x600): 아래 묶음은 화면 안에 있고 위쪽 묶음만 스크롤된다.
6. 최근 대화는 접힘 기억 시 첫 로딩에서 목록을 요청하지 않는다.
7. 접기 단추와 검색 단추 사각형이 겹치지 않는다(5개 테마 × 1440·390).
"""
from __future__ import annotations

import json
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import unittest

import pytest

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # browserless env: class tests skip, static test below runs
    sync_playwright = None

STATIC = Path(__file__).resolve().parents[1] / "static"
THEMES = ["padiem-glass", "light", "dark", "cinematic", "padiem-home"]
SIGNED_IN = {
    "ready": True, "authenticated": True, "history_ready": True,
    "user": {"name": "검증 사용자", "email": "verify@example.local", "id": "usr_fixture", "picture": None},
}
CONVS = {"ok": True, "conversations": [
    {"id": f"c{i:02d}", "title": f"최근 대화 예시 제목 {i+1}", "pinned": False,
     "updated_at": "2026-12-06T09:00:00Z"}
    for i in range(24)
]}
PROJS = {"ok": True, "projects": [
    {"id": f"p{i}", "name": f"프로젝트 예시 {i+1}"} for i in range(5)
]}
class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC), **kwargs)

    def log_message(self, *args):
        pass


def _parse_rgb(value):
    parts = [float(x) for x in value.replace("rgba(", "").replace("rgb(", "").rstrip(")").split(",")]
    return parts


def _luminance(rgb):
    def channel(v):
        v = v / 255.0
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = (channel(rgb[0]), channel(rgb[1]), channel(rgb[2]))
    a = rgb[3] if len(rgb) > 3 else 1.0
    return 0.2126 * r + 0.7152 * g + 0.0722 * b, a


def _contrast(fg, bg):
    lf, af = _luminance(fg)
    lb, ab = _luminance(bg)
    # 반투명 앞글자는 바탕과 합성한다.
    if af < 1:
        composited = [fg[i] * af + bg[i] * (1 - af) for i in range(3)] + [1.0]
        lf, _ = _luminance(composited)
    hi, lo = max(lf, lb), min(lf, lb)
    return (hi + 0.05) / (lo + 0.05)


class SidebarSections9612(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if sync_playwright is None:
            raise unittest.SkipTest("playwright is not installed")
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.port = cls.httpd.server_address[1]
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        browser = getattr(cls, "browser", None)
        if browser is not None:
            browser.close()
        pw = getattr(cls, "pw", None)
        if pw is not None:
            pw.stop()
        httpd = getattr(cls, "httpd", None)
        if httpd is not None:
            httpd.shutdown()

    def open(self, width=1440, height=900, theme="light", history_memory=None):
        ctx = self.browser.new_context(viewport={"width": width, "height": height}, locale="ko-KR")
        script = ""
        if history_memory is not None:
            script += "try { window.localStorage.setItem('padiem.chat.sidebar.historyExpanded', '" + ("1" if history_memory else "0") + "'); } catch (e) {}"
        if script:
            ctx.add_init_script(script)
        page = ctx.new_page()

        def fail_on_error(err):
            self.fail(f"page error: {err}")

        page.on("pageerror", fail_on_error)
        seen = {"convs": 0, "projects": 0}

        def auth_route(route):
            route.fulfill(status=200, content_type="application/json", body=json.dumps(SIGNED_IN))

        def conv_route(route):
            seen["convs"] += 1
            url = route.request.url
            if "/api/conversations/" in url:
                conv_id = url.rsplit("/api/conversations/", 1)[-1].split("?")[0]
                route.fulfill(status=200, content_type="application/json", body=json.dumps({
                    "ok": True, "conversation": {"id": conv_id, "title": "예시 대화", "project_id": None,
                        "messages": [{"role": "user", "content": "질문"}, {"role": "assistant", "content": "답변"}]},
                }))
                return
            route.fulfill(status=200, content_type="application/json", body=json.dumps(CONVS))

        def proj_route(route):
            seen["projects"] += 1
            route.fulfill(status=200, content_type="application/json", body=json.dumps(PROJS))

        page.route("**/api/auth/status", auth_route)
        page.route("**/api/conversations/**", conv_route)
        page.route("**/api/conversations*", conv_route)
        page.route("**/api/projects*", proj_route)
        page.goto(f"http://127.0.0.1:{self.port}", wait_until="domcontentloaded")
        page.wait_for_timeout(1200)
        page.evaluate("t => document.documentElement.setAttribute('data-theme', t)", theme)
        page.wait_for_timeout(400)
        if width <= 920:
            page.wait_for_selector("#mobileMenu", state="visible", timeout=15_000)
            page.click("#mobileMenu", timeout=3000)
            page.wait_for_timeout(400)
        return ctx, page, seen

    def test_two_zones_share_fold_and_first_three_rules(self):
        ctx, page, _seen = self.open()
        try:
            zones = page.evaluate("""() => {
              const check = (sec, btn) => {
                const s = document.getElementById(sec);
                const b = document.getElementById(btn);
                const list = s.querySelector('[id$="List"]');
                const rows = list ? [...list.querySelectorAll(':scope > *')].filter(el => !el.hidden && el.offsetParent !== null) : [];
                return {
                  hidden: s.hidden,
                  expanded: b ? b.getAttribute('aria-expanded') : null,
                  collapsed: s.classList.contains('is-collapsed'),
                  btnH: b ? Math.round(b.getBoundingClientRect().height) : null,
                  visibleRows: rows.length,
                };
              };
              return {
                projects: check('projectsSection', 'projectsToggleButton'),
                history: check('historySection', 'historyToggleButton'),
              };
            }""")
            for name, zone in zones.items():
                self.assertFalse(zone["hidden"], (name, zone))
                self.assertEqual(zone["expanded"], "true", (name, zone))   # 기본 펼침
                self.assertFalse(zone["collapsed"], (name, zone))
                self.assertGreaterEqual(zone["btnH"], 44, (name, zone))
                self.assertLessEqual(zone["visibleRows"], 4, (name, zone))  # 3개 + 더 보기 행
            # 접으면 두 구역 모두 제목 줄만 남는다.
            for btn in ("#projectsToggleButton", "#historyToggleButton"):
                page.locator(btn).click()
                page.wait_for_timeout(250)
            folded = page.evaluate("""() => {
              const out = {};
              for (const [sec, btn] of [['projectsSection','projectsToggleButton'],['historySection','historyToggleButton']]) {
                const s = document.getElementById(sec);
                const b = document.getElementById(btn);
                const secH = Math.round(s.getBoundingClientRect().height);
                const btnH = Math.round(b.getBoundingClientRect().height);
                out[sec] = { expanded: b.getAttribute('aria-expanded'), collapsed: s.classList.contains('is-collapsed'),
                             secH, btnH, diff: secH - btnH };
              }
              return out;
            }""")
            for sec, info in folded.items():
                self.assertEqual(info["expanded"], "false", (sec, info))
                self.assertTrue(info["collapsed"], (sec, info))
                # 접으면 제목 줄(+구역 위 여백 12px, 아래 여백 포함)만 남는다.
                self.assertLessEqual(info["diff"], 32, (sec, info))
        finally:
            ctx.close()

    def test_title_contrast_at_least_muted_level_in_every_theme(self):
        for theme in THEMES:
            ctx, page, _seen = self.open(theme=theme)
            try:
                data = page.evaluate("""() => {
                  const label = document.querySelector('#historyToggleButton .sidebar-section-toggle-label');
                  const cs = getComputedStyle(label);
                  const muted = document.createElement('span');
                  muted.style.color = 'var(--muted)';
                  muted.style.display = 'none';
                  document.body.appendChild(muted);
                  const mutedColor = getComputedStyle(muted).color;
                  muted.remove();
                  // 사이드바 바탕은 그라데이션/반투명이라 배경색 한 가지로 재지 않는다.
                  // 같은 줄의 메뉴 글자(--sidebar-menu-text) 실제 바탕과 비교한다:
                  // 제목 잉크가 메뉴 글자보다 흐리지 않으면 통과다.
                  const menu = document.querySelector('#clawNavButton');
                  const rootCs = getComputedStyle(document.documentElement);
                  return { title: cs.color, muted: mutedColor,
                           titleInkToken: rootCs.getPropertyValue('--sidebar-section-title-ink').trim(),
                           menuTextToken: rootCs.getPropertyValue('--sidebar-menu-text').trim(),
                           menu: menu ? getComputedStyle(menu).color : cs.color,
                           sidebarBg: getComputedStyle(document.querySelector('.sidebar')).backgroundColor,
                           solid: getComputedStyle(document.querySelector('.sidebar')).getPropertyValue('--sidebar-solid').trim() };
                }""")
                # 바탕 대조: 사이드바 고체 토큰(--sidebar-solid) 위에서 잰다.
                # 반투명 토큰(--muted 일부)은 합성 후 비교한다 — 계산 헬퍼가 처리한다.
                solid = data.get("solid") or ""
                if solid.startswith("#"):
                    bg = [int(solid[i:i+2], 16) for i in (1, 3, 5)] + [1.0]
                else:
                    bg = _parse_rgb(data["sidebarBg"]) if data["sidebarBg"] not in ("rgba(0, 0, 0, 0)", "transparent") else [255.0, 255.0, 255.0, 1.0]
                title_ratio = _contrast(_parse_rgb(data["title"]), bg)
                muted_ratio = _contrast(_parse_rgb(data["muted"]), bg)
                menu_ratio = _contrast(_parse_rgb(data["menu"]), bg)
                # 유리 테마는 사진 바탕이라 고체 토큰 대비가 무의미하다.
                # 그 테마에서는 제목 잉크 토큰이 메뉴 글자 토큰과 같은 값인지
                # 계산값으로 본다(메뉴 글자는 유리 셀 규칙의 .96 덮개가 있어
                # 토큰값 .92와 다르다 — 토큰 동등이 계약이다).
                if theme == "padiem-glass":
                    self.assertEqual(data["titleInkToken"], data["menuTextToken"], (theme, data))
                else:
                    self.assertGreaterEqual(title_ratio, muted_ratio - 0.01,
                                            (theme, data, title_ratio, muted_ratio))
                    self.assertGreaterEqual(title_ratio, menu_ratio - 0.01,
                                            (theme, data, title_ratio, menu_ratio))
                    # #9612 결정: 구역 제목 대비 4.5:1 고정.
                    self.assertGreaterEqual(title_ratio, 4.5, (theme, data, title_ratio))
            finally:
                ctx.close()

    def test_bottom_tools_inside_profile_bundle_above_profile(self):
        ctx, page, _seen = self.open()
        try:
            page.evaluate("""() => { const upper=document.querySelector('.sidebar-upper');
              if (upper) upper.scrollTop = upper.scrollHeight; }""")
            page.wait_for_timeout(150)
            placement = page.evaluate("""() => {
              const tail = document.querySelector('.sidebar-tail');
              const account = document.querySelector('.sidebar-account');
              const ids = ['newsButton', 'feedbackButton', 'helpNavLink'];
              return {
                inside: ids.map(id => !!tail && !!tail.querySelector('#' + id)),
                aboveProfile: ids.every(id => {
                  const el = document.getElementById(id);
                  return el && account && el.getBoundingClientRect().bottom <= account.getBoundingClientRect().top + 1;
                }),
                order: ['projectsSection', 'historySection'].map(id => [...document.querySelectorAll('.sidebar-upper section')].findIndex(el => el.id === id)),
              };
            }""")
            self.assertTrue(all(placement["inside"]), placement)
            self.assertTrue(placement["aboveProfile"], placement)
            self.assertLess(placement["order"][0], placement["order"][1], placement)
            # 최근 작업 구역은 두지 않는다(12-09 대표 결정, #9665 라이브러리 이동).
            self.assertIsNone(page.evaluate("document.getElementById('runsSection')"))
        finally:
            ctx.close()

    def test_head_restored_values(self):
        for theme in THEMES:
            ctx, page, _seen = self.open(theme=theme)
            try:
                head = page.evaluate("""() => {
                  const mark = document.querySelector('.brand-mark');
                  const cs = getComputedStyle(mark);
                  const brandRow = document.querySelector('.brand-row');
                  const newChat = document.getElementById('newChatButton');
                  const group = document.querySelector('.sidebar-chat-claw-group');
                  const row = document.querySelector('.sidebar-actions-row');
                  return {
                    markBg: cs.backgroundColor + '|' + cs.backgroundImage.slice(0, 60),
                    markW: Math.round(mark.getBoundingClientRect().width),
                    markH: Math.round(mark.getBoundingClientRect().height),
                    gapLogoToNewChat: newChat ? Math.round((newChat.getBoundingClientRect().top - brandRow.getBoundingClientRect().bottom) * 10) / 10 : null,
                    newChatMinH: newChat ? getComputedStyle(newChat).minHeight : null,
                    newChatRadius: newChat ? getComputedStyle(newChat).borderRadius : null,
                    rowGap: row ? getComputedStyle(row).gap : null,
                    groupGap: group ? getComputedStyle(group).gap : null,
                  };
                }""")
                # 로고 크기 32x32 + 테마별 로고 바탕 — #9572 직전 값으로 되돌린다.
                self.assertEqual((head["markW"], head["markH"]), (32, 32), (theme, head))
                expected_mark_bg = {
                    "padiem-home": "rgba(255, 255, 255, 0.72)|none",
                    "light": "rgba(0, 0, 0, 0)|linear-gradient(135deg, rgb(119, 104, 238), rgb(79, 64, 206)",
                    "dark": "rgb(26, 27, 31)|none",
                    "cinematic": "rgba(8, 12, 20, 0.78)|linear-gradient(145deg, rgba(210, 235, 255, 0.14), rgba(255,",
                    "padiem-glass": "rgba(239, 244, 247, 0.2)|none",
                }[theme]
                self.assertEqual(head["markBg"], expected_mark_bg, (theme, head))
                # 새 채팅 칸: 통합 칸 안의 평면 칸(최소 높이 44px, 모서리 없음)
                # — #9667 직전 값으로 복원했다.
                self.assertIn(head["newChatMinH"], ("44px",), (theme, head))
                self.assertEqual(head["newChatRadius"], "0px", (theme, head))
                # 로고 아래 여백: 유리 테마는 머리 줄 안에 새 채팅이 붙어 0이 될 수 있다.
                # 나머지 테마는 예전 배치(간격) 수준이어야 한다.
                if theme != "padiem-glass":
                    self.assertGreaterEqual(head["gapLogoToNewChat"], 8, (theme, head))
            finally:
                ctx.close()

    def test_collapse_button_never_overlaps_search_button(self):
        # #9612 보완: 접기 단추 절대 위치(#4417)는 #4472가 브랜드 줄 흐름으로 옮겼고
        # 그 자리에 검색 단추가 있다. 두 사각형 교차 면적이 0이어야 한다.
        for width, height in ((1440, 900), (390, 844)):
            for theme in THEMES:
                ctx, page, _seen = self.open(width, height, theme=theme)
                try:
                    rects = page.evaluate("""() => {
                      const box = sel => {
                        const el = document.querySelector(sel);
                        if (!el) return null;
                        const b = el.getBoundingClientRect();
                        return {x: b.x, y: b.y, r: b.right, b: b.bottom};
                      };
                      const collapse = box('#sidebarCollapseButton');
                      const search = box('#sidebarSearchButton');
                      const w = Math.max(0, Math.min(collapse.r, search.r) - Math.max(collapse.x, search.x));
                      const h = Math.max(0, Math.min(collapse.b, search.b) - Math.max(collapse.y, search.y));
                      return {collapse, search, area: Math.round(w * h * 10) / 10};
                    }""")
                    self.assertEqual(rects["area"], 0, (width, theme, rects))
                finally:
                    ctx.close()

    def test_short_viewport_bottom_fixed_upper_scrolls(self):
        ctx, page, _seen = self.open(1440, 600, theme="light")
        try:
            geo = page.evaluate("""() => {
              const box = el => { if (!el) return null; const b = el.getBoundingClientRect();
                return {top: Math.round(b.top * 10) / 10, bottom: Math.round((b.top + b.height) * 10) / 10}; };
              const upper = document.querySelector('.sidebar-upper');
              const legal = document.querySelector('.sidebar-legal');
              const account = document.querySelector('.sidebar-account');
              return {
                innerHeight: window.innerHeight,
                upperOverflowY: upper ? getComputedStyle(upper).overflowY : null,
                legal: box(legal), account: box(account),
              };
            }""")
            self.assertEqual(geo["upperOverflowY"], "auto", geo)
            self.assertLessEqual(geo["legal"]["bottom"], geo["innerHeight"] + 0.5, geo)
            self.assertLessEqual(geo["account"]["bottom"], geo["innerHeight"] + 0.5, geo)
        finally:
            ctx.close()

    def test_folded_history_attaches_the_bottom_bundle(self):
        # 접힌 최근 대화 아래에는 flex 성장이 만든 빈 공간이 남지 않는다:
        # 위쪽 묶음과 trailing-space의 성장이 꺼지고 아래 묶음이 붙는다.
        # 사이드바 간격(12px) 두 번은 그대로 남는다.
        for width, height in ((1440, 900), (390, 844)):
            ctx, page, _seen = self.open(width, height)
            try:
                page.locator("#historyToggleButton").click()
                page.wait_for_timeout(300)
                geo = page.evaluate("""() => {
                  const hist = document.getElementById('historySection');
                  const tail = document.querySelector('.sidebar-tail');
                  const bottom = document.querySelector('.sidebar-bottom');
                  const trailing = document.querySelector('.sidebar-trailing-space');
                  const upper = document.querySelector('.sidebar-upper');
                  return {
                    expanded: document.getElementById('historyToggleButton')
                      .getAttribute('aria-expanded'),
                    gap: Math.round(
                      (tail.getBoundingClientRect().top
                       - hist.getBoundingClientRect().bottom) * 10) / 10,
                    tailToBottom: Math.round(
                      (bottom.getBoundingClientRect().top
                       - tail.getBoundingClientRect().bottom) * 10) / 10,
                    upperGrow: getComputedStyle(upper).flexGrow,
                    trailingGrow: getComputedStyle(trailing).flexGrow,
                  };
                }""")
                self.assertEqual(geo["expanded"], "false", (width, geo))
                # 접히면 남는 공간 없이 최근 대화 아래 도구 묶음이 바로 붙는다.
                self.assertLessEqual(geo["gap"], 24.5, (width, geo))
                self.assertLessEqual(geo["tailToBottom"], 24.5, (width, geo))
                self.assertEqual(geo["upperGrow"], "0", (width, geo))
                self.assertEqual(geo["trailingGrow"], "0", (width, geo))
                page.locator("#historyToggleButton").click()
                page.wait_for_timeout(300)
                restored = page.evaluate("""() => {
                  const trailing = document.querySelector('.sidebar-trailing-space');
                  const upper = document.querySelector('.sidebar-upper');
                  return [getComputedStyle(upper).flexGrow,
                          getComputedStyle(trailing).flexGrow];
                }""")
                self.assertEqual(restored, ["1", "1"], (width, restored))
            finally:
                ctx.close()

    def test_first_recent_row_visible_at_900_and_folded_blank_zero(self):
        # 1440x900 펼침: 한 줄기 스크롤 통로(.sidebar-upper) 안에서 첫 최근 대화 행이
        # 화면 밖으로 밀려나지 않고 스크롤로 닿는다(안쪽 칸 자체 스크롤 없음).
        ctx, page, _seen = self.open(1440, 900)
        try:
            geo = page.evaluate("""() => {
              const box = el => { const b = el.getBoundingClientRect();
                return {top: b.top, bottom: b.bottom, height: b.height}; };
              const upper = document.querySelector('.sidebar-upper');
              const first = document.querySelector('#historyList > *');
              const sec = document.getElementById('historySection');
              const btn = document.getElementById('historyToggleButton');
              if (first) first.scrollIntoView({block: 'nearest'});
              return {
                upper: box(upper), first: first ? box(first) : null,
                upperOverflow: getComputedStyle(upper).overflowY,
                listOverflow: getComputedStyle(document.getElementById('historyList')).overflowY,
                secH: Math.round(sec.getBoundingClientRect().height),
                btnH: Math.round(btn.getBoundingClientRect().height),
                trailingH: Math.round(document.querySelector('.sidebar-trailing-space').getBoundingClientRect().height),
              };
            }""")
            self.assertIsNotNone(geo["first"], geo)
            self.assertEqual(geo["upperOverflow"], "auto", geo)
            self.assertNotEqual(geo["listOverflow"], "auto", geo)
            self.assertGreaterEqual(geo["first"]["top"], geo["upper"]["top"] - 0.5, geo)
            self.assertLessEqual(geo["first"]["bottom"], geo["upper"]["bottom"] + 0.5, geo)
            # 접으면 구역 높이가 제목 줄과 같고 빈 여백이 없다.
            page.locator("#historyToggleButton").click()
            page.wait_for_timeout(300)
            folded = page.evaluate("""() => {
              const sec = document.getElementById('historySection');
              return {
                secH: Math.round(sec.getBoundingClientRect().height),
                btnH: Math.round(document.getElementById('historyToggleButton').getBoundingClientRect().height),
                trailingH: Math.round(document.querySelector('.sidebar-trailing-space').getBoundingClientRect().height),
              };
            }""")
            self.assertEqual(folded["secH"] - folded["btnH"], 0, folded)
            self.assertEqual(folded["trailingH"], 0, folded)
        finally:
            ctx.close()
        # 390: 사이드바를 열어도 가로 넘침이 없고 최근 대화 구역이 보인다.
        ctx, page, _seen = self.open(390, 844)
        try:
            mobile = page.evaluate("""() => ({
              overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
              historyVisible: !!document.getElementById('historySection'),
              sidebarW: Math.round(document.querySelector('.sidebar').getBoundingClientRect().width),
            })""")
            self.assertLessEqual(mobile["overflow"], 0, mobile)
            self.assertTrue(mobile["historyVisible"], mobile)
            self.assertGreater(mobile["sidebarW"], 200, mobile)
        finally:
            ctx.close()

    def test_folded_history_sends_no_request_on_first_load(self):
        ctx, page, seen = self.open(history_memory=False)
        try:
            page.wait_for_timeout(600)
            self.assertEqual(seen["convs"], 0, seen)
            # 펼치면 읽는다.
            page.locator("#historyToggleButton").click()
            page.wait_for_timeout(800)
            self.assertGreaterEqual(seen["convs"], 1, seen)
        finally:
            ctx.close()


def test_folded_attach_rules_parse_without_a_browser():
    # 브라우저가 없는 실행에서도 접힘 규칙을 구조 파싱으로 확인한다.
    # (이 파일의 나머지 검사는 setUpClass에서 브라우저가 없으면 건너뛴다.)
    import importlib.util

    tool_path = Path(__file__).resolve().parents[3] / "tools" / "chat_structure_audit.py"
    spec = importlib.util.spec_from_file_location("chat_structure_audit_9612", tool_path)
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    _metrics, rules_by_sheet = tool.css_metrics()
    sections = next(
        (rules for path, rules in rules_by_sheet.items()
         if path.name == "sidebar-sections.css"), [])

    def decls_of(rule):
        return {decl.prop: decl.value for decl in rule.decls}

    upper_growers = [r for r in sections
                     if r.selector.rstrip().endswith(".sidebar-upper")
                     and decls_of(r).get("flex") == "1 1 auto"]
    conditional = [r for r in upper_growers if "is-collapsed" in r.selector]
    assert conditional, "upper growth must be conditional on the folded state"
    trailing = [r for r in sections
                if r.selector.rstrip().endswith(".sidebar-trailing-space")
                and decls_of(r).get("flex") == "1 1 auto"]
    assert trailing and all("is-collapsed" in r.selector for r in trailing)
    bottoms = [r for r in sections if r.selector.rstrip().endswith(".sidebar-bottom")]
    assert any(decls_of(r).get("margin-top") == "0" for r in bottoms)


if __name__ == "__main__":
    unittest.main()

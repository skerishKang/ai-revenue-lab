"""#9612 후속 — 사이드바 머리(로고·제목·접기·새 채팅) 계산값 고정 계약.

로고 기준값은 #9572 머지 직전 부모 커밋(922fd6d9f)에서 측정한 계산값이다
(테마별 로고 모양). 새 채팅 칸·통합 칸·간격은 #9612가 정한 현재 값을 쓴다.
다섯 테마 × 1440·390에서 항목별 정확한 값을 단언하고, 강조색 토큰
(--accent)을 런타임에 바꿔도 로고 바탕이 흔들리지 않는지도 단언한다.
"""
from __future__ import annotations

import json
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

STATIC = Path(__file__).resolve().parents[1] / "static"
THEMES = ["padiem-home", "light", "dark", "cinematic", "padiem-glass"]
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

# 테마별 로고 P 마크: (바탕색, 바탕 이미지, 글자색, 테두리색, 테두리 너비, 그림자)
MARK = {
    "padiem-home": (
        "rgba(255, 255, 255, 0.72)", "none", "rgb(26, 34, 48)",
        "rgba(26, 34, 48, 0.12)", "1px", "rgba(26, 34, 48, 0.08) 0px 6px 18px 0px"),
    "light": (
        "rgba(0, 0, 0, 0)", "linear-gradient(135deg, rgb(119, 104, 238), rgb(79, 64, 206))",
        "rgb(255, 255, 255)", "rgb(255, 255, 255)", "0px",
        "rgba(85, 70, 214, 0.18) 0px 6px 18px 0px"),
    "dark": (
        "rgb(26, 27, 31)", "none", "rgb(255, 255, 255)",
        "rgba(255, 255, 255, 0.12)", "1px", "none"),
    "cinematic": (
        "rgba(8, 12, 20, 0.78)",
        "linear-gradient(145deg, rgba(210, 235, 255, 0.14), rgba(255, 255, 255, 0.04)), none",
        "rgb(255, 255, 255)", "rgba(136, 201, 255, 0.18)", "1px",
        "rgba(0, 0, 0, 0.34) 0px 10px 26px 0px, rgba(108, 190, 255, 0.16) 0px 0px 18px 0px"),
    "padiem-glass": (
        "rgba(239, 244, 247, 0.2)", "none", "rgb(255, 255, 255)",
        "rgba(255, 255, 255, 0.3)", "1px",
        "rgba(17, 25, 33, 0.12) 0px 10px 26px 0px, rgba(255, 255, 255, 0.18) 0px 1px 0px 0px inset"),
}
# 로고 ::after 빛: (표시, 바탕색, 투명도)
MARK_AFTER = {
    "padiem-home": ("block", "rgba(90, 160, 230, 0.28)", "0.18"),
    "light": ("none", "rgba(136, 201, 255, 0.68)", "0.18"),
    "dark": ("none", "rgba(136, 201, 255, 0.68)", "0.18"),
    "cinematic": ("block", "rgba(136, 201, 255, 0.68)", "0.18"),
    "padiem-glass": ("block", "rgba(136, 201, 255, 0.68)", "0.18"),
}
NEWCHAT_SHADOW = "rgb(47, 111, 153) 3px 0px 0px 0px inset"
INK = {
    "padiem-home": "rgb(26, 34, 48)",
    "light": "rgb(25, 25, 29)",
    "dark": "rgb(237, 244, 250)",
    "cinematic": "rgb(247, 248, 250)",
    "padiem-glass": "rgb(246, 248, 250)",
}
TITLE = {
    "padiem-home": ("600", "rgb(26, 34, 48)", "0.34px"),
    "light": ("750", "rgb(25, 25, 29)", "-0.34px"),
    "dark": ("600", "rgb(240, 246, 251)", "-0.34px"),
    "cinematic": ("600", "rgb(255, 255, 255)", "-0.34px"),
    "padiem-glass": ("650", "rgb(255, 255, 255)", "0.34px"),
}
COLLAPSE_PAINT = {
    "padiem-home": ("rgba(255, 255, 255, 0.72)", "rgb(26, 34, 48)", "rgba(26, 34, 48, 0.12)"),
    "light": ("rgb(255, 255, 255)", "rgb(25, 25, 29)", "rgb(227, 227, 233)"),
    "dark": ("rgb(26, 35, 45)", "rgb(237, 244, 250)", "rgb(64, 83, 101)"),
    "cinematic": ("rgba(10, 14, 22, 0.72)", "rgb(247, 248, 250)", "rgba(255, 255, 255, 0.14)"),
    "padiem-glass": ("rgba(235, 239, 242, 0.46)", "rgb(23, 32, 42)", "rgba(255, 255, 255, 0.38)"),
}

MEASURE_JS = """() => {
  const pick = (sel) => document.querySelector(sel);
  const box = (el) => { if (!el) return null; const b = el.getBoundingClientRect();
    return {w: Math.round(b.width * 10) / 10, h: Math.round(b.height * 10) / 10}; };
  const cs = (el, props) => { if (!el) return null; const s = getComputedStyle(el); const o = {};
    for (const p of props) o[p] = s[p]; return o; };
  const mark = pick('.brand-mark');
  const brand = pick('.brand');
  const title = brand ? brand.querySelector('span:last-child') : null;
  const collapse = pick('#sidebarCollapseButton');
  const search = pick('#sidebarSearchButton');
  const newChat = pick('#newChatButton');
  const group = pick('.sidebar-chat-claw-group');
  const row = pick('.brand-row');
  const root = getComputedStyle(document.documentElement);
  const gap = (a, b) => (a && b)
    ? Math.round((b.getBoundingClientRect().top - a.getBoundingClientRect().bottom) * 10) / 10 : null;
  return {
    markBaseToken: root.getPropertyValue('--foundation-mark-base').trim(),
    markBox: box(mark),
    mark: cs(mark, ['backgroundColor', 'backgroundImage', 'color', 'borderTopColor',
                    'borderTopWidth', 'borderRadius', 'boxShadow', 'fontSize', 'fontWeight']),
    markAfter: (() => { if (!mark) return null; const s = getComputedStyle(mark, '::after');
      return {display: s.display, backgroundColor: s.backgroundColor, opacity: s.opacity}; })(),
    title: cs(title, ['fontSize', 'fontWeight', 'color', 'letterSpacing']),
    collapseBox: box(collapse),
    collapse: cs(collapse, ['backgroundColor', 'backgroundImage', 'color', 'borderTopColor',
                            'borderTopWidth', 'borderRadius', 'width', 'height', 'minWidth', 'minHeight']),
    searchBox: box(search),
    search: cs(search, ['backgroundColor', 'backgroundImage', 'color', 'borderRadius', 'minHeight']),
    newChatBox: box(newChat),
    newChat: cs(newChat, ['backgroundColor', 'backgroundImage', 'color', 'borderTopWidth',
                          'borderRadius', 'minHeight', 'height', 'boxShadow']),
    groupBox: box(group),
    group: cs(group, ['backgroundColor', 'backgroundImage', 'color', 'borderTopWidth',
                      'borderRadius', 'height', 'gap', 'boxShadow']),
    gapRowToGroup: gap(row, group),
    gapRowToNewChat: gap(row, newChat),
    gapMarkToNewChat: gap(mark, newChat),
  };
}"""


class _Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC), **kwargs)

    def log_message(self, *args):
        pass


def _expected(theme, width):
    wide = width > 920
    size = "40px" if wide else "44px"
    c_bg, c_color, c_edge = COLLAPSE_PAINT[theme]
    weight, title_color, spacing = TITLE[theme]
    m_bg, m_image, m_color, m_edge_color, m_edge_w, m_shadow = MARK[theme]
    a_display, a_bg, a_opacity = MARK_AFTER[theme]
    return {
        "markBaseToken": "rgba(10, 11, 13, .72)",
        "markBox": {"w": 32, "h": 32},
        "mark": {
            "backgroundColor": m_bg, "backgroundImage": m_image,
            "color": m_color, "borderTopColor": m_edge_color,
            "borderTopWidth": m_edge_w, "borderRadius": "10px", "boxShadow": m_shadow,
            "fontSize": "15px", "fontWeight": "800",
        },
        "markAfter": {"display": a_display, "backgroundColor": a_bg, "opacity": a_opacity},
        "title": {"fontSize": "17px", "fontWeight": weight, "color": title_color,
                  "letterSpacing": spacing},
        "collapseBox": {"w": 40 if wide else 0, "h": 40 if wide else 0},
        "collapse": {
            "backgroundColor": c_bg, "backgroundImage": "none", "color": c_color,
            "borderTopColor": c_edge, "borderTopWidth": "1px", "borderRadius": "11px",
            "width": size, "height": size, "minWidth": size,
            "minHeight": "auto" if wide else "44px",
        },
        "searchBox": {"w": 44, "h": 44},
        "search": {
            "backgroundColor": "rgba(0, 0, 0, 0)", "backgroundImage": "none",
            "color": INK[theme], "borderRadius": "0px", "minHeight": "44px",
        },
        "newChatBox": {"w": 167 if wide else 179, "h": 44},
        "newChat": {
            "backgroundColor": "rgba(0, 0, 0, 0)", "backgroundImage": "none",
            "color": INK[theme], "borderTopWidth": "0px", "borderRadius": "0px",
            "minHeight": "44px", "height": "44px", "boxShadow": NEWCHAT_SHADOW,
        },
        "groupBox": {"w": 213 if wide else 225, "h": 98},
        "group": {
            "backgroundColor": "rgba(0, 0, 0, 0)", "backgroundImage": "none",
            "color": INK[theme], "borderTopWidth": "0px", "borderRadius": "0px",
            "height": "98px", "gap": "8px", "boxShadow": "none",
        },
        "gapRowToGroup": 10,
        "gapRowToNewChat": 11,
        "gapMarkToNewChat": 17,
    }


@pytest.fixture(scope="module")
def served():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield httpd.server_address[1]
    httpd.shutdown()


def _open(browser, port, theme, width, height):
    ctx = browser.new_context(viewport={"width": width, "height": height}, locale="ko-KR")
    ctx.set_default_timeout(15_000)
    page = ctx.new_page()

    def auth(route):
        route.fulfill(status=200, content_type="application/json", body=json.dumps(SIGNED_IN))

    def conv(route):
        url = route.request.url
        if "/api/conversations/" in url:
            conv_id = url.rsplit("/api/conversations/", 1)[-1].split("?")[0]
            route.fulfill(status=200, content_type="application/json", body=json.dumps({
                "ok": True, "conversation": {"id": conv_id, "title": "예시 대화",
                    "project_id": None,
                    "messages": [{"role": "user", "content": "질문"},
                                 {"role": "assistant", "content": "답변"}]},
            }))
            return
        route.fulfill(status=200, content_type="application/json", body=json.dumps(CONVS))

    def proj(route):
        route.fulfill(status=200, content_type="application/json", body=json.dumps(PROJS))

    page.route("**/api/auth/status", auth)
    page.route("**/api/conversations/**", conv)
    page.route("**/api/conversations*", conv)
    page.route("**/api/projects*", proj)
    page.goto(f"http://127.0.0.1:{port}/?theme={theme}", wait_until="domcontentloaded")
    page.wait_for_timeout(1400)
    page.evaluate("t => document.documentElement.setAttribute('data-theme', t)", theme)
    page.wait_for_timeout(500)
    if width <= 920:
        page.wait_for_selector("#mobileMenu", state="visible", timeout=15_000)
        page.click("#mobileMenu", timeout=3000)
        page.wait_for_timeout(500)
    return ctx, page


@pytest.mark.skipif(sync_playwright is None, reason="playwright not installed")
@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("width,height", [(1440, 900), (390, 844)])
def test_sidebar_head_values_match_9572parent_baseline(served, theme, width, height):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            ctx, page = _open(browser, served, theme, width, height)
            try:
                measured = page.evaluate(MEASURE_JS)
            finally:
                ctx.close()
        finally:
            browser.close()
    assert measured == _expected(theme, width), (theme, width, measured)


@pytest.mark.skipif(sync_playwright is None, reason="playwright not installed")
@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("width,height", [(1440, 900), (390, 844)])
def test_logo_bg_ignores_accent_token_change(served, theme, width, height):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            ctx, page = _open(browser, served, theme, width, height)
            try:
                result = page.evaluate("""() => {
                  const mark = document.querySelector('.brand-mark');
                  const paint = () => { const s = getComputedStyle(mark);
                    return {backgroundColor: s.backgroundColor, backgroundImage: s.backgroundImage}; };
                  const before = paint();
                  document.documentElement.style.setProperty('--accent', 'rgb(255, 0, 255)');
                  const probe = document.createElement('span');
                  probe.style.color = 'var(--accent)';
                  probe.style.display = 'none';
                  document.body.appendChild(probe);
                  const accentNow = getComputedStyle(probe).color;
                  probe.remove();
                  const after = paint();
                  return {before, after, accentNow};
                }""")
            finally:
                ctx.close()
        finally:
            browser.close()
    expected_paint = {"backgroundColor": MARK[theme][0], "backgroundImage": MARK[theme][1]}
    assert result["accentNow"] == "rgb(255, 0, 255)", (theme, width, result)
    assert result["before"] == expected_paint, (theme, width, result)
    assert result["after"] == expected_paint, (theme, width, result)

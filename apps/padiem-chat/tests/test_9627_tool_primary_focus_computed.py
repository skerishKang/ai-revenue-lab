"""#9627 후속 — 유틸 주요 단추(.tool-primary) 초점 표시 계산 값 고정 시험.

#9627이 유틸 생성·제출 단추를 공통 틀로 옮기며 옛 지역 규칙
(.util-generate:focus-visible의 3px solid var(--primary-focus))을 지웠다.
공통 틀 규칙은 3px 불투명으로 고정됐지만, 실제 키보드 초점에서는 유리
테마의 일반 :focus-visible 색 덮어쓰기(padiem-glass.css)가 이겨 테두리
대비(#1f4e73이 아닌 반투명 청색)가 판 배경 대비 2.05:1로 떨어졌다.

이 시험은 실제 Tab 키로 축사·인사말의 주요 단추(#utilGenerate-speech)에
초점을 옮겨 브라우저 계산 값을 본다. 다섯 테마(Glass·Light·Dark·
Cinematic·Home) × 1440·390에서 모두 다음을 고정한다.

- :focus-visible가 실제로 걸리고 outline이 solid 3px 이상이다.
- 계산된 테두리 색이 주요 단추 토큰(--tool-primary-focus-outline)과
  테마별로 고정된 값이며, 단추 뒤 판 배경과 대비가 3:1 이상이다.
  Dark는 대비 시트가 일반 단추 초점 색(#a2d6f7)을 이기지만 대비는
  10:1 이상이라 그대로 고정한다.
"""
from __future__ import annotations

import json
import re
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

try:
    from playwright.sync_api import sync_playwright  # noqa: E402
except ImportError:  # 브라우저 없는 환경에서도 수집은 되게 한다.
    sync_playwright = None

pytestmark = pytest.mark.skipif(sync_playwright is None,
                                reason="playwright is not installed in this lane")

STATIC = Path(__file__).resolve().parents[1] / "static"

THEMES = ["light", "dark", "cinematic", "padiem-home", "padiem-glass"]
WIDTHS = [(1440, 900), (390, 844)]

SIGNED_IN = {
    "ok": True, "ready": True, "authenticated": True,
    "user": {"name": "검증 사용자", "email": "verify@example.local",
             "id": "usr_fixture", "picture": None},
    "member_grade": "free", "history_ready": True,
    "project_files_ready": True, "shared_login_enabled": True,
    "shared_session_present": True, "session_state": "signed_in",
}

# 테마별 고정 값: 주요 단추 토큰 원문과 실제 계산 테두리 색.
EXPECTED = {
    "light": ("#2f6f99", "rgb(47, 111, 153)"),
    # Dark 계산 색은 padiem-dark-contrast.css가 이긴 값이다.
    "dark": ("#79bce7", "rgb(162, 214, 247)"),
    "cinematic": ("#88c9ff", "rgb(136, 201, 255)"),
    "padiem-home": ("#2f6f99", "rgb(47, 111, 153)"),
    "padiem-glass": ("#1f4e73", "rgb(31, 78, 115)"),
}

READ_JS = r"""() => {
  const view = document.getElementById('utilView');
  const screen = view.querySelector('[data-util-tool="speech"]');
  const el = screen ? screen.querySelector('#utilGenerate-speech') : null;
  if (!el) return {found: false};
  const cs = getComputedStyle(el);
  const parse = (s) => s.match(/[\d.]+/g).map(Number);
  const blend = (base, m) => {
    const a = m.length > 3 ? m[3] : 1;
    return a <= 0 ? base : [0, 1, 2].map((k) => Math.round(m[k] * a + base[k] * (1 - a)));
  };
  // 단추 뒤 판 배경: utilView 안쪽 조상 배경을 본문 색 위에 합성한다
  // (test_9566의 effectivePanel과 같은 기준).
  const theme = document.documentElement.getAttribute('data-theme') || 'light';
  let base = theme === 'cinematic' ? [0, 0, 0] : [255, 255, 255];
  base = blend(base, parse(getComputedStyle(document.body).backgroundColor));
  const chain = [];
  let node = el.parentElement;
  while (node && node !== view) {
    chain.push(getComputedStyle(node).backgroundColor);
    node = node.parentElement;
  }
  if (node === view) chain.push(getComputedStyle(view).backgroundColor);
  for (let i = chain.length - 1; i >= 0; i--) base = blend(base, parse(chain[i]));
  return {
    found: true,
    disabled: el.disabled === true,
    matchesFocusVisible: el.matches(':focus-visible'),
    outlineWidth: cs.outlineWidth,
    outlineStyle: cs.outlineStyle,
    outlineColor: cs.outlineColor,
    outlineOffset: cs.outlineOffset,
    primaryToken: cs.getPropertyValue('--tool-primary-focus-outline').trim(),
    panelEffectiveRgb: `rgb(${base.join(', ')})`,
  };
}"""


def _parse_rgba(value):
    parts = [float(x) for x in re.findall(r"[\d.]+", value or "")[:4]]
    return parts


def _luminance(rgb):
    def lin(channel):
        c = channel / 255.0
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = rgb
    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)


def _contrast(a, b):
    la, lb = _luminance(a), _luminance(b)
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


def _effective_outline(outline_rgba, panel_rgb):
    alpha = outline_rgba[3] if len(outline_rgba) > 3 else 1.0
    return [round(outline_rgba[k] * alpha + panel_rgb[k] * (1 - alpha))
            for k in range(3)]


class _StaticHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC), **kwargs)

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def site():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _StaticHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/index.html"
    finally:
        server.shutdown()
        thread.join(timeout=5)


_BROWSER = None
_CONTEXT = None
_PAGES = {}


def _handle_route(route):
    url = route.request.url
    if "127.0.0.1" not in url:
        route.abort()
        return
    if "/api/" in url:
        body = SIGNED_IN if "/api/auth/status" in url else {"ok": True}
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps(body, ensure_ascii=False))
        return
    route.continue_()


@pytest.fixture(scope="module", autouse=True)
def _browser_pool():
    global _BROWSER, _CONTEXT
    with sync_playwright() as playwright:
        _BROWSER = playwright.chromium.launch()
        _CONTEXT = _BROWSER.new_context(reduced_motion="reduce")
        _CONTEXT.route("**/*", _handle_route)
        try:
            yield
        finally:
            for page in _PAGES.values():
                page.close()
            _PAGES.clear()
            _CONTEXT.close()
            _BROWSER.close()
            _BROWSER = None
            _CONTEXT = None


def _page(width, height):
    page = _PAGES.get((width, height))
    if page is None:
        page = _CONTEXT.new_page()
        page.set_viewport_size({"width": width, "height": height})
        _PAGES[(width, height)] = page
    return page


def _settle(page):
    page.evaluate(
        "() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)))")


def _open_speech(page, base_url, width, theme):
    page.goto(f"{base_url}?theme={theme}", wait_until="load", timeout=30000)
    page.wait_for_selector(".app-shell", timeout=15000)
    page.wait_for_timeout(600)
    if width <= 920:
        menu = page.locator("#mobileMenu")
        if menu.is_visible() and menu.get_attribute("aria-expanded") != "true":
            menu.click(timeout=5000)
            page.wait_for_timeout(400)
    page.click("#utilNavButton", timeout=10000)
    page.wait_for_selector("#utilView", state="visible", timeout=15000)
    page.wait_for_timeout(500)
    if width <= 920:
        scrim = page.locator("#sidebarScrim")
        try:
            if scrim.is_visible():
                scrim.click(timeout=3000)
                page.wait_for_timeout(350)
        except Exception:
            pass
    page.locator('[data-util-route$="/speech"]').first.click(timeout=10000)
    page.wait_for_selector('[data-util-tool="speech"]', timeout=15000)
    page.wait_for_timeout(600)
    _settle(page)


def _tab_to_primary(page, problems, tag):
    # 실제 키보드 이동으로만 :focus-visible가 걸린다. 스크립트 초점은
    # 걸리는 경우가 있어 쓰지 않는다.
    for _step in range(400):
        page.keyboard.press("Tab")
        active = page.evaluate(
            "() => (document.activeElement || {}).id || ''")
        if active == "utilGenerate-speech":
            return True
    problems.append(f"{tag} Tab으로 주요 단추에 닿지 못함")
    return False


@pytest.mark.parametrize("width,height", WIDTHS)
def test_tool_primary_focus_visible_computed(site, width, height):
    page = _page(width, height)
    problems = []

    for theme in THEMES:
        _open_speech(page, site, width, theme)
        tag = f"{theme}@{width}"
        if not _tab_to_primary(page, problems, tag):
            continue
        values = page.evaluate(READ_JS)
        expected_token, expected_color = EXPECTED[theme]

        def check(label, actual, expected):
            if actual != expected:
                problems.append(f"{tag} {label}: {actual!r} != {expected!r}")

        check("found", values["found"], True)
        check("not disabled", values["disabled"], False)
        check("matches :focus-visible", values["matchesFocusVisible"], True)
        check("outline style", values["outlineStyle"], "solid")
        check("outline color", values["outlineColor"], expected_color)
        check("primary token", values["primaryToken"], expected_token)

        width_match = re.match(r"([\d.]+)px", values["outlineWidth"] or "")
        outline_px = float(width_match.group(1)) if width_match else 0.0
        if outline_px < 3.0:
            problems.append(
                f"{tag} outline width {values['outlineWidth']!r} < 3px")

        outline_rgba = _parse_rgba(values["outlineColor"])
        panel_rgb = _parse_rgba(values["panelEffectiveRgb"])[:3]
        if len(outline_rgba) >= 3 and len(panel_rgb) == 3:
            effective = _effective_outline(outline_rgba, panel_rgb)
            ratio = _contrast(effective, panel_rgb)
            if ratio < 3.0:
                problems.append(
                    f"{tag} outline contrast {ratio:.2f} < 3.0 "
                    f"({values['outlineColor']} on {values['panelEffectiveRgb']})")
        else:
            problems.append(f"{tag} 색을 읽지 못함: {values!r}")

    assert not problems, "; ".join(problems)

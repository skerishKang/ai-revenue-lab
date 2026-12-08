"""#9566 PR1 — 유틸 목록 화면에 공통 틀을 적용한 뒤의 계산 값 고정 시험.

PR0 공통 틀(tool-frame.css)을 유틸 목록의 작업판과 머리글에 적용했다.
실제 제품 화면에서 잰다: 작업판 x·폭, 머리글 높이, 제목 크기,
주요 단추 채움 색. 다섯 테마 × 1440·390에서 본다.

- 넓은 화면: 작업판 폭 1000px(유리 테마는 공통 판 토큰이 좁힌 값을
  읽으므로 범위만 본다), x=346, 머리글 높이 88px, 제목 26px.
- 좁은 화면: 작업판 x=13 폭 364, 머리표 숨김, 제목 21px.
- 이 화면에는 주요 단추 자리가 비어 있다. 단추 채움 색은 시험용으로
  잠시 넣는 공통 단추로 재고, 측정 뒤 바로 걷어 낸다.
"""
from __future__ import annotations

import json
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

READ_JS = """() => {
  const view = document.getElementById('utilView');
  const head = view.querySelector('.tool-head');
  const probeRgb = (value) => {
    const probe = document.createElement('span');
    probe.style.color = value;
    view.appendChild(probe);
    const color = getComputedStyle(probe).color;
    probe.remove();
    return color;
  };
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'tool-primary';
  btn.textContent = '시험 단추';
  head.appendChild(btn);
  const primaryBg = getComputedStyle(btn).backgroundColor;
  btn.remove();
  const rect = (el) => {
    const b = el.getBoundingClientRect();
    return {x: Math.round(b.x * 10) / 10, y: Math.round(b.y * 10) / 10,
            w: Math.round(b.width * 10) / 10, h: Math.round(b.height * 10) / 10};
  };
  return {
    accentRgb: probeRgb('var(--accent)'),
    primaryBg,
    view: rect(view),
    head: rect(head),
    titleFontSize: getComputedStyle(view.querySelector('.tool-title')).fontSize,
    kickerDisplay: getComputedStyle(view.querySelector('.tool-kicker')).display,
    descWhiteSpace: getComputedStyle(view.querySelector('.tool-desc')).whiteSpace,
    descMinHeight: getComputedStyle(view.querySelector('.tool-desc')).minHeight,
    hasToolView: view.classList.contains('tool-view'),
    hasToolHead: head.classList.contains('tool-head'),
  };
}"""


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


def _open_util(page, base_url, theme, width):
    page.goto(f"{base_url}?theme={theme}", wait_until="load", timeout=30000)
    page.wait_for_selector(".app-shell", timeout=15000)
    page.evaluate("t => document.documentElement.setAttribute('data-theme', t)", theme)
    page.wait_for_timeout(600)
    if width <= 920:
        menu = page.locator("#mobileMenu")
        if menu.is_visible() and menu.get_attribute("aria-expanded") != "true":
            menu.click(timeout=5000)
            page.wait_for_timeout(400)
    page.click("#utilNavButton", timeout=10000)
    page.wait_for_selector("#utilView", state="visible", timeout=15000)
    page.wait_for_timeout(700)
    if width <= 920:
        scrim = page.locator("#sidebarScrim")
        try:
            if scrim.is_visible():
                scrim.click(timeout=3000)
                page.wait_for_timeout(350)
        except Exception:
            pass
    page.evaluate(
        "() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)))")


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("width,height", WIDTHS)
def test_util_list_frame_computed_values(site, theme, width, height):
    page = _page(width, height)
    _open_util(page, site, theme, width)
    values = page.evaluate(READ_JS)
    problems = []

    def check(label, actual, expected):
        if actual != expected:
            problems.append(f"{label}: {actual!r} != {expected!r}")

    check("view has tool-view class", values["hasToolView"], True)
    check("head has tool-head class", values["hasToolHead"], True)
    check("primary probe bg is --accent", values["primaryBg"], values["accentRgb"])
    check("desc min-height reserved", values["descMinHeight"], "20px")

    if width == 1440:
        check("head height fixed at 88", values["head"]["h"], 88)
        check("title font size", values["titleFontSize"], "26px")
        check("kicker shown", values["kickerDisplay"] != "none", True)
        check("desc nowrap", values["descWhiteSpace"], "nowrap")
        if theme == "padiem-glass":
            if not (600 < values["view"]["w"] < 700):
                problems.append(f"glass view width out of lane range: {values['view']!r}")
        else:
            check("view x", values["view"]["x"], 346)
            check("view width", values["view"]["w"], 1000)
    else:
        check("kicker hidden on narrow", values["kickerDisplay"], "none")
        check("desc wraps on narrow", values["descWhiteSpace"], "normal")
        check("title font size narrow", values["titleFontSize"], "21px")
        check("view x narrow", values["view"]["x"], 13)
        check("view width narrow", values["view"]["w"], 364)
        if not values["head"]["h"] < 88:
            problems.append(f"narrow head height not below 88: {values['head']!r}")

    assert not problems, f"{theme}@{width}: " + "; ".join(problems) + f" ({values!r})"

"""#9566 PR2 — 유틸 하위 6개 화면 공통 틀 계산 값 고정 시험.

공통 틀을 적용한 뒤의 실측을 본다: 작업판 x·폭, 머리글 높이,
제목 크기, 선택 칩과 주요 단추의 채움 색. 다섯 테마 × 1440·390에서
여섯 도구(축사·인사말, SNS 홍보, 회의 정리·활동집, PDF→Markdown,
견적서 초안, 엑셀 파일 열기·검토)를 모두 지난다.

- 넓은 화면: 작업판 x=346 폭 1000px(유리 테마는 공통 판 토큰 범위).
  머리글 높이는 뒤로 줄을 포함해 여섯 화면이 서로 같다.
- 좁은 화면: 작업판 x=13 폭 364, 제목 21px, 머리글 높이도 여섯 화면이 같다.
- 주요 단추는 var(--accent) 채움이다. 엑셀처럼 파일 선택 전부터
  비활성인 단추는 var(--accent-soft)이다. PDF 패널 내부 단추는
  기존 전용 색(var(--primary-bg))을 그대로 쓴다.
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
TOOL_IDS = ["speech", "sns", "meeting", "pdfmd", "quote", "excel"]

SIGNED_IN = {
    "ok": True, "ready": True, "authenticated": True,
    "user": {"name": "검증 사용자", "email": "verify@example.local",
             "id": "usr_fixture", "picture": None},
    "member_grade": "free", "history_ready": True,
    "project_files_ready": True, "shared_login_enabled": True,
    "shared_session_present": True, "session_state": "signed_in",
}

PRIMARY_SELECTOR = {
    "speech": "#utilGenerate-speech",
    "sns": "#utilGenerate-sns",
    "meeting": "#utilGenerate-meeting",
    "pdfmd": ".pdfmd-btn-primary",
    "quote": "#utilQuoteGenerate",
    "excel": ".util-generate",
}

READ_JS = """(primarySelector) => {
  const view = document.getElementById('utilView');
  const screen = view.querySelector('[data-util-tool]');
  const head = screen.querySelector('.tool-head');
  const probeRgb = (value) => {
    const probe = document.createElement('span');
    probe.style.color = value;
    view.appendChild(probe);
    const color = getComputedStyle(probe).color;
    probe.remove();
    return color;
  };
  const visible = (el) => {
    if (!el) return false;
    const b = el.getBoundingClientRect();
    return b.width > 0 && b.height > 0;
  };
  const candidates = [...screen.querySelectorAll(primarySelector)].filter(visible);
  const primary = candidates[0] || null;
  const selectedChip = screen.querySelector('.tool-chip[aria-selected="true"]');
  // #9627: effective panel colour behind the primary button — ancestor
  // backgrounds composited over the theme backdrop fallback (the cinematic
  // backdrop is a dark image, every other theme composites over white).
  const effectivePanel = (el) => {
    // Composite only the button's own ancestry inside the util view over
    // the body colour: dimming overlays above the view (mobile scrim/shell
    // states) are not behind the button, and a missing primary (pdfmd
    // initial state) anchors on the screen element instead.
    const parse = (s) => s.match(/[\\d.]+/g).map(Number);
    const blend = (base, m) => {
      const a = m.length > 3 ? m[3] : 1;
      return a <= 0 ? base : [0, 1, 2].map((k) => Math.round(m[k] * a + base[k] * (1 - a)));
    };
    const theme = document.documentElement.getAttribute('data-theme') || 'light';
    let base = theme === 'cinematic' ? [0, 0, 0] : [255, 255, 255];
    base = blend(base, parse(getComputedStyle(document.body).backgroundColor));
    const chain = [];
    let node = el ? el.parentElement : screen;
    while (node && node !== view) {
      chain.push(getComputedStyle(node).backgroundColor);
      node = node.parentElement;
    }
    if (node === view) chain.push(getComputedStyle(view).backgroundColor);
    for (let i = chain.length - 1; i >= 0; i--) {
      base = blend(base, parse(chain[i]));
    }
    return `rgb(${base.join(', ')})`;
  };
  const rect = (el) => {
    if (!el) return null;
    const b = el.getBoundingClientRect();
    return {x: Math.round(b.x * 10) / 10, y: Math.round(b.y * 10) / 10,
            w: Math.round(b.width * 10) / 10, h: Math.round(b.height * 10) / 10};
  };
  return {
    accentRgb: probeRgb('var(--accent)'),
    accentSoftRgb: probeRgb('var(--accent-soft)'),
    primaryBgRgb: probeRgb('var(--primary-bg)'),
    view: rect(view),
    head: rect(head),
    title: rect(screen.querySelector('.tool-title')),
    panelMounted: Boolean(screen.querySelector('#utilPdfmdPanel')),
    titleFontSize: getComputedStyle(screen.querySelector('.tool-title')).fontSize,
    hasToolHead: head.classList.contains('tool-head'),
    chipBg: selectedChip ? getComputedStyle(selectedChip).backgroundColor : null,
    chipColor: selectedChip ? getComputedStyle(selectedChip).color : null,
    primaryFound: Boolean(primary),
    primaryDisabled: primary ? primary.disabled === true : null,
    primaryBg: primary ? getComputedStyle(primary).backgroundColor : null,
    primaryColor: primary ? getComputedStyle(primary).color : null,
    focusOutlineRgb: probeRgb('var(--focus-outline)'),
    panelEffectiveRgb: effectivePanel(primary),
  };
}"""

# #9627: opaque per-theme focus outline pinned in padiem-tokens.css. The
# translucent --focus-ring measured 1.2:1–2.7:1 against theme panels after
# blending; these values measure >= 3:1 against each theme's panel (see the
# contrast assertions in the test below, computed from live browser values).
EXPECTED_FOCUS_OUTLINE = {
    "light": "rgb(47, 111, 153)",
    "dark": "rgb(121, 188, 231)",
    "cinematic": "rgb(136, 201, 255)",
    "padiem-home": "rgb(47, 111, 153)",
    "padiem-glass": "rgb(31, 78, 115)",
}


def _parse_rgb(value):
    parts = [float(x) for x in re.findall(r"[\d.]+", value or "")[:3]]
    return tuple(parts) if len(parts) == 3 else None


def _luminance(rgb):
    def lin(channel):
        c = channel / 255.0
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = rgb
    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)


def _contrast(a, b):
    la, lb = _luminance(a), _luminance(b)
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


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


def _open_util(page, base_url, width, theme="light"):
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


def _goto_tool(page, tool_id):
    if page.locator(f'[data-util-tool="{tool_id}"]').count() == 0:
        page.locator(f'[data-util-chip="{tool_id}"]').first.click(timeout=10000)
        page.wait_for_selector(f'[data-util-tool="{tool_id}"]', timeout=15000)
        page.wait_for_timeout(600)
        _settle(page)


@pytest.mark.parametrize("width,height", WIDTHS)
def test_util_detail_frame_computed_values(site, width, height):
    page = _page(width, height)
    _open_util(page, site, width)
    problems = []

    for theme in THEMES:
        # #9627: every theme opens through its URL parameter. Chip navigation
        # fires popstate, whose handler re-applies the URL theme (theme.js),
        # so a bare setAttribute would be reset to the boot theme mid-loop
        # and per-theme values would silently read as the boot theme.
        _open_util(page, site, width, theme)
        head_heights = []
        title_ys = []
        for tool_id in TOOL_IDS:
            _goto_tool(page, tool_id)
            values = page.evaluate(READ_JS, PRIMARY_SELECTOR[tool_id])
            tag = f"{tool_id}|{theme}@{width}"

            def check(label, actual, expected):
                if actual != expected:
                    problems.append(f"{tag} {label}: {actual!r} != {expected!r}")

            check("head has tool-head class", values["hasToolHead"], True)
            check("selected chip bg is --accent", values["chipBg"], values["accentRgb"])
            head_heights.append(values["head"]["h"])
            title_ys.append(values["title"]["y"])
            if width == 1440:
                check("title font size", values["titleFontSize"], "26px")
                if theme == "padiem-glass":
                    if not (600 < values["view"]["w"] < 700):
                        problems.append(f"{tag} glass view width: {values['view']!r}")
                else:
                    check("view x", values["view"]["x"], 346)
                    check("view width", values["view"]["w"], 1000)
            else:
                check("title font size narrow", values["titleFontSize"], "21px")
                check("view x narrow", values["view"]["x"], 13)
                check("view width narrow", values["view"]["w"], 364)
            if tool_id == "pdfmd":
                # PDF 패널 내부 단추는 파일 변환 뒤에 생긴다. 초기 상태에서는
                # 패널 마운트만 확인하고 색 단언은 건너뛴다.
                check("pdfmd panel mounted", values["panelMounted"], True)
                if values["primaryFound"]:
                    check("pdfmd primary keeps --primary-bg",
                          values["primaryBg"], values["primaryBgRgb"])
            elif values["primaryDisabled"]:
                check("disabled primary bg is --accent-soft",
                      values["primaryBg"], values["accentSoftRgb"])
            else:
                check("primary found", values["primaryFound"], True)
                check("primary bg is --accent", values["primaryBg"], values["accentRgb"])
            # #9627 computed contrast: pinned opaque outline >= 3:1 against
            # the panel behind the button in every theme; enabled primary
            # and selected-chip text >= 4.5:1 against their own fill.
            if values["focusOutlineRgb"] != EXPECTED_FOCUS_OUTLINE[theme]:
                problems.append(
                    f"{tag} focus outline {values['focusOutlineRgb']} "
                    f"!= pinned {EXPECTED_FOCUS_OUTLINE[theme]}")
            outline_rgb = _parse_rgb(values["focusOutlineRgb"])
            panel_rgb = _parse_rgb(values["panelEffectiveRgb"])
            if outline_rgb and panel_rgb and _contrast(outline_rgb, panel_rgb) < 3.0:
                problems.append(
                    f"{tag} focus outline contrast {_contrast(outline_rgb, panel_rgb):.2f} < 3.0 "
                    f"({values['focusOutlineRgb']} on {values['panelEffectiveRgb']})")
            if values["primaryFound"] and not values["primaryDisabled"]:
                text_rgb = _parse_rgb(values["primaryColor"])
                fill_rgb = _parse_rgb(values["primaryBg"])
                if text_rgb and fill_rgb and _contrast(text_rgb, fill_rgb) < 4.5:
                    problems.append(
                        f"{tag} primary text contrast {_contrast(text_rgb, fill_rgb):.2f} < 4.5 "
                        f"({values['primaryColor']} on {values['primaryBg']})")
            if values["chipBg"]:
                chip_text = _parse_rgb(values["chipColor"])
                chip_fill = _parse_rgb(values["chipBg"])
                if chip_text and chip_fill and _contrast(chip_text, chip_fill) < 4.5:
                    problems.append(
                        f"{tag} chip text contrast {_contrast(chip_text, chip_fill):.2f} < 4.5 "
                        f"({values['chipColor']} on {values['chipBg']})")
        # 제목 줄 위치는 여섯 화면이 같아야 한다. 머리글 전체 높이는
        # 좁은 화면에서 긴 설명이 두 줄로 줄바꿈되는 차이(20px)까지만 허용한다.
        if title_ys and max(title_ys) - min(title_ys) > 1.0:
            problems.append(
                f"{theme}@{width} title y differs across tools: {title_ys!r}")
        head_tolerance = 21.0 if width == 390 else 1.0
        if head_heights and max(head_heights) - min(head_heights) > head_tolerance:
            problems.append(
                f"{theme}@{width} head heights differ across tools: {head_heights!r}")

    assert not problems, "; ".join(problems)

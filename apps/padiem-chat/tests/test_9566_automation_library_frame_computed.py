"""#9566 PR4·PR5 — 자동화·라이브러리 화면 공통 틀 계산 값 고정 시험.

실제 제품 화면에서 잰다. 다섯 테마 × 1440·390에서 다음을 고정한다.

- 두 화면 모두 공통 틀 클래스(tool-view·tool-head·tool-title)를 쓰고,
  제목은 넓은 화면 26px, 좁은 화면 21px이며 머리표는 좁은 화면에서 숨는다.
- 자동화 만들기 단추는 공통 주요 단추(44px, var(--accent) 채움)이고 빈
  목록 안내는 공통 빈 상태 상자로 보인다.
- 라이브러리 탭은 공통 밑줄 탭이고 항목 단추는 공통 보조 단추 높이를 쓴다.
- 제목·주요 단추·선택 탭 글자의 바탕 대비를 계산값으로 확인한다.
- 390에서 가로 넘침이 없다.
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
RULE = {
    "rule_id": "rule-1", "name": "매일 아침 알림 요약", "enabled": True,
    "schedule_expression": "0 9 * * *", "schedule_timezone": "Asia/Seoul",
    "target_source": "workspace", "output_type": "chat",
    "authority_status": "canonical", "background_eligible": True,
}
FILES = [
    {"id": "file-1", "name": "봄 공연 견적서.pdf", "project_id": "proj-1",
     "kind": "document", "size": 12345},
]
STATE = {"rules": [RULE], "files": FILES}


def _handle_route(route):
    url = route.request.url
    if "127.0.0.1" not in url:
        route.abort()
        return
    if "/api/auth/status" in url:
        body = SIGNED_IN
    elif "/api/claw/automation/rules" in url:
        body = {"ok": True, "rules": STATE["rules"]}
    elif "/api/project-files" in url:
        body = {"ok": True, "files": STATE["files"], "has_more": False,
                "next_cursor": None}
    elif "/api/" in url:
        body = {"ok": True, "conversations": [], "items": [], "list": []}
    else:
        route.continue_()
        return
    route.fulfill(status=200, content_type="application/json",
                  body=json.dumps(body, ensure_ascii=False))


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


def _open_screen(page, base_url, theme, width, nav_selector, view_selector):
    page.goto(f"{base_url}?theme={theme}", wait_until="load", timeout=30000)
    page.wait_for_selector(".app-shell", timeout=15000)
    page.evaluate("t => document.documentElement.setAttribute('data-theme', t)", theme)
    page.wait_for_timeout(600)
    if width <= 920:
        menu = page.locator("#mobileMenu")
        if menu.is_visible() and menu.get_attribute("aria-expanded") != "true":
            menu.click(timeout=5000)
            page.wait_for_timeout(400)
    page.click(nav_selector, timeout=10000)
    page.wait_for_selector(view_selector, state="visible", timeout=15000)
    page.wait_for_timeout(900)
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


READ_JS = r"""(kind) => {
  const view = document.getElementById(kind === 'automation' ? 'automationView' : 'libraryView');
  const q = (s) => view.querySelector(s);
  const rect = (el) => {
    if (!el) return null;
    const b = el.getBoundingClientRect();
    return {x: Math.round(b.x * 10) / 10, y: Math.round(b.y * 10) / 10,
            w: Math.round(b.width * 10) / 10, h: Math.round(b.height * 10) / 10};
  };
  const parse = (s) => (s.match(/[\d.]+/g) || []).map(Number);
  const blend = (base, m) => {
    const a = m.length > 3 ? m[3] : 1;
    return a <= 0 ? base : [0, 1, 2].map((k) => Math.round(m[k] * a + base[k] * (1 - a)));
  };
  const effectiveBg = (el) => {
    const theme = document.documentElement.getAttribute('data-theme') || 'light';
    let base = theme === 'cinematic' ? [0, 0, 0] : [255, 255, 255];
    base = blend(base, parse(getComputedStyle(document.body).backgroundColor));
    const chain = [];
    let node = el;
    while (node && node !== document.body) {
      chain.push(getComputedStyle(node).backgroundColor);
      node = node.parentElement;
    }
    for (let i = chain.length - 1; i >= 0; i--) base = blend(base, parse(chain[i]));
    return `rgb(${base.join(', ')})`;
  };
  const probeRgb = (value) => {
    const probe = document.createElement('span');
    probe.style.color = value;
    view.appendChild(probe);
    const color = getComputedStyle(probe).color;
    probe.remove();
    return color;
  };
  const head = q('.tool-head');
  const title = q('.tool-title');
  const kicker = q('.tool-kicker');
  const out = {
    hasToolView: view.classList.contains('tool-view'),
    hasToolHead: head ? head.classList.contains('tool-head') : false,
    view: rect(view),
    head: rect(head),
    titleFontSize: getComputedStyle(title).fontSize,
    titleFontWeight: getComputedStyle(title).fontWeight,
    kickerDisplay: kicker ? getComputedStyle(kicker).display : null,
    titleColor: getComputedStyle(title).color,
    titleEffectiveBg: effectiveBg(title),
    kickerColor: kicker ? getComputedStyle(kicker).color : null,
    accentStrongRgb: probeRgb('var(--accent-strong)'),
    accentRgb: probeRgb('var(--accent)'),
    accentContrastRgb: probeRgb('var(--accent-contrast)'),
    docOverflowX: document.documentElement.scrollWidth - document.documentElement.clientWidth,
    viewOverflowX: view.scrollWidth - view.clientWidth,
  };
  if (kind === 'automation') {
    const primary = document.getElementById('clawAutomationCreateOpen');
    const empty = document.getElementById('clawAutomationEmpty');
    out.primaryHasTool = primary.classList.contains('tool-primary');
    out.primaryRect = rect(primary);
    out.primaryBg = getComputedStyle(primary).backgroundColor;
    out.primaryColor = getComputedStyle(primary).color;
    out.emptyHasTool = empty.classList.contains('tool-empty');
    out.emptyHidden = empty.hidden;
    out.emptyBorderTopStyle = getComputedStyle(empty).borderTopStyle;
    out.emptyText = empty.textContent.trim();
  } else {
    const tab = document.getElementById('libraryFilesTab');
    const action = q('.library-item-action');
    out.tabHasTool = tab.classList.contains('tool-tab');
    out.tabsHasTool = q('.library-tabs, .tool-tabs')?.classList.contains('tool-tabs') || false;
    out.tabSelected = tab.getAttribute('aria-selected');
    out.tabColor = getComputedStyle(tab).color;
    out.tabAfterBg = getComputedStyle(tab, '::after').backgroundColor;
    out.tabRect = rect(tab);
    out.tabEffectiveBg = effectiveBg(tab);
    out.actionHasTool = action ? action.classList.contains('tool-secondary') : null;
    out.actionRect = rect(action);
  }
  return out;
}"""

READ_LIBRARY_EMPTY_JS = r"""() => {
  const note = document.getElementById('libraryNote');
  return {
    noteHidden: note ? note.hidden : null,
    noteText: note ? note.textContent.trim() : null,
  };
}"""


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


def _check_contrast(problems, tag, label, fg, bg, minimum):
    fg_rgb, bg_rgb = _parse_rgb(fg), _parse_rgb(bg)
    if not fg_rgb or not bg_rgb:
        problems.append(f"{tag} {label} 색을 읽지 못함: {fg!r} on {bg!r}")
        return
    ratio = _contrast(fg_rgb, bg_rgb)
    if ratio < minimum:
        problems.append(f"{tag} {label} 대비 {ratio:.2f} < {minimum} ({fg} on {bg})")


def _common_checks(values, problems, tag, theme, width):
    def check(label, actual, expected):
        if actual != expected:
            problems.append(f"{tag} {label}: {actual!r} != {expected!r}")

    check("tool-view", values["hasToolView"], True)
    check("tool-head", values["hasToolHead"], True)
    check("title font size", values["titleFontSize"], "26px" if width > 920 else "21px")
    check("title font weight", values["titleFontWeight"], "750")
    if width > 920:
        check("kicker shown", values["kickerDisplay"] != "none", True)
        # 머리표 잉크는 공통 토큰과 같은 값인지 본다. 칠해진 픽셀 대비는
        # 기존 261124 행렬 시험이 화면 캡처로 재고 있다.
        check("kicker color is accent-strong", values["kickerColor"],
              values["accentStrongRgb"])
    else:
        check("kicker hidden on narrow", values["kickerDisplay"], "none")
    _check_contrast(problems, tag, "title contrast",
                    values["titleColor"], values["titleEffectiveBg"], 3.0)
    if values["docOverflowX"] > 1 or values["viewOverflowX"] > 1:
        problems.append(
            f"{tag} horizontal overflow doc={values['docOverflowX']!r} "
            f"view={values['viewOverflowX']!r}")


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("width,height", WIDTHS)
def test_automation_frame_computed_values(site, theme, width, height):
    page = _page(width, height)
    STATE["rules"] = [RULE]
    _open_screen(page, site, theme, width, "#automationNavButton", "#automationView")
    page.wait_for_selector("#clawAutomationList .claw-inbox-card", timeout=15000)
    values = page.evaluate(READ_JS, "automation")
    problems = []
    tag = f"automation {theme}@{width}"
    _common_checks(values, problems, tag, theme, width)

    def check(label, actual, expected):
        if actual != expected:
            problems.append(f"{tag} {label}: {actual!r} != {expected!r}")

    check("primary has tool-primary", values["primaryHasTool"], True)
    check("primary bg is accent", values["primaryBg"], values["accentRgb"])
    check("primary text is accent-contrast", values["primaryColor"],
          values["accentContrastRgb"])
    if values["primaryRect"]["h"] < 44:
        problems.append(f"{tag} primary height {values['primaryRect']!r} < 44px")
    _check_contrast(problems, tag, "primary text contrast",
                    values["primaryColor"], values["primaryBg"], 4.5)
    assert not problems, "; ".join(problems) + f" ({values!r})"


@pytest.mark.parametrize("width,height", WIDTHS)
def test_automation_empty_state_is_the_frame_empty_box(site, width, height):
    page = _page(width, height)
    STATE["rules"] = []
    try:
        _open_screen(page, site, "light", width, "#automationNavButton", "#automationView")
        page.wait_for_selector("#clawAutomationEmpty", state="visible", timeout=15000)
        values = page.evaluate(READ_JS, "automation")
    finally:
        STATE["rules"] = [RULE]
    problems = []
    tag = f"automation empty@{width}"
    if values["emptyHasTool"] is not True:
        problems.append(f"{tag} empty has no tool-empty: {values!r}")
    if values["emptyHidden"] is not False:
        problems.append(f"{tag} empty is hidden: {values!r}")
    if values["emptyBorderTopStyle"] != "dashed":
        problems.append(f"{tag} empty border style {values['emptyBorderTopStyle']!r}")
    if not values["emptyText"]:
        problems.append(f"{tag} empty text is blank")
    assert not problems, "; ".join(problems)


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("width,height", WIDTHS)
def test_library_frame_computed_values(site, theme, width, height):
    page = _page(width, height)
    STATE["files"] = FILES
    _open_screen(page, site, theme, width, "#filesNavButton", "#libraryView")
    page.wait_for_selector(".library-item", timeout=15000)
    values = page.evaluate(READ_JS, "library")
    problems = []
    tag = f"library {theme}@{width}"
    _common_checks(values, problems, tag, theme, width)

    def check(label, actual, expected):
        if actual != expected:
            problems.append(f"{tag} {label}: {actual!r} != {expected!r}")

    check("tabs has tool-tabs", values["tabsHasTool"], True)
    check("tab has tool-tab", values["tabHasTool"], True)
    check("tab selected", values["tabSelected"], "true")
    check("tab color is accent-strong", values["tabColor"], values["accentStrongRgb"])
    check("tab underline is accent", values["tabAfterBg"], values["accentRgb"])
    if values["tabRect"]["h"] < 44:
        problems.append(f"{tag} tab height {values['tabRect']!r} < 44px")
    if theme != "padiem-glass":
        _check_contrast(problems, tag, "tab contrast",
                        values["tabColor"], values["tabEffectiveBg"], 4.5)
    if theme == "padiem-glass":
        # 유리 판은 그라디언트 바탕이라 계산색 합성이 어둡게 빗나간다.
        # 탭 안쪽 여백의 실제 칠해진 픽셀을 읽어 같은 대비를 잰다.
        import io

        from PIL import Image

        rect = values["tabRect"]
        shot = page.screenshot(clip={
            "x": rect["x"], "y": rect["y"],
            "width": rect["w"], "height": rect["h"],
        })
        image = Image.open(io.BytesIO(shot)).convert("RGB")
        bg_pixel = image.getpixel((3, max(0, int(rect["h"] // 2))))
        _check_contrast(problems, tag, "tab painted contrast",
                        values["tabColor"],
                        f"rgb({bg_pixel[0]}, {bg_pixel[1]}, {bg_pixel[2]})", 4.5)
    check("action has tool-secondary", values["actionHasTool"], True)
    if values["actionRect"] is None or values["actionRect"]["h"] < 44:
        problems.append(f"{tag} action height {values['actionRect']!r} < 44px")
    assert not problems, "; ".join(problems) + f" ({values!r})"


@pytest.mark.parametrize("width,height", WIDTHS)
def test_library_empty_list_shows_guidance(site, width, height):
    page = _page(width, height)
    STATE["files"] = []
    try:
        _open_screen(page, site, "light", width, "#filesNavButton", "#libraryView")
        page.wait_for_timeout(1200)
        values = page.evaluate(READ_LIBRARY_EMPTY_JS)
    finally:
        STATE["files"] = FILES
    problems = []
    tag = f"library empty@{width}"
    if values["noteHidden"] is not False:
        problems.append(f"{tag} note is hidden: {values!r}")
    if not values["noteText"]:
        problems.append(f"{tag} note text is blank: {values!r}")
    assert not problems, "; ".join(problems)

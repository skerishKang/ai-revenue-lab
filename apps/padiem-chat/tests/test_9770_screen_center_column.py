"""#9770 — chat column centred on the screen, not inside the panel.

Representative decision (2026-12-11): with the sidebar expanded the
conversation column must centre on the viewport, at the same 770px text
measure. Below the boundary width it falls back to the previous
panel-centred placement so nothing slides under the sidebar.

Boundary derivation: the visible column (message rows and composer) is
860px wide and the expanded rail is 252px, so the smallest viewport that
centres the column without overlap is 860 + 2 * 252 = 1364px. At 1280
expanded, screen-centring the 770px text column would hide the avatar
and the composer's left edge behind the rail (measured), so 1280
expanded keeps the panel-centred fallback; 1280 collapsed centres.

Glass keeps its portrait composition and is out of scope here; a glass
case pins that exclusion. Browser cases run only when Playwright is
installed in the lane.
"""
from __future__ import annotations

import json
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

try:
    from playwright.sync_api import sync_playwright  # noqa: E402
except ImportError:  # UI lanes without a browser still collect these tests.
    sync_playwright = None

pytestmark = pytest.mark.skipif(
    sync_playwright is None,
    reason="playwright is not installed in this lane",
)

STATIC = Path(__file__).resolve().parents[1] / "static"
BOUNDARY = 1364

GUEST_STATUS = {
    "ready": True, "authenticated": False, "user": None,
    "session_state": "guest", "shared_login_enabled": False,
    "shared_session_present": False, "status_reachable": True,
    "history_ready": False, "project_files_ready": False,
    "model_requires_session": False,
}

FETCH_STUB = """
(() => {
  const realFetch = window.fetch ? window.fetch.bind(window) : null;
  const answer = (body, status) => Promise.resolve(new Response(JSON.stringify(body), {
    status, statusText: 'OK', headers: { 'content-type': 'application/json' },
  }));
  const offline = () => Promise.resolve(new Response('{"ok":false}', {
    status: 404, statusText: 'Not Found', headers: { 'content-type': 'application/json' },
  }));
  window.fetch = (input, init) => {
    const url = String(typeof input === 'string' ? input : (input && input.url) || '');
    if (!url.includes('/api/')) return realFetch ? realFetch(input, init) : offline();
    if (url.includes('/api/auth/status')) return answer(__AUTH__, 200);
    return offline();
  };
})();
""".replace("__AUTH__", json.dumps(GUEST_STATUS))

FILL_JS = """() => {
  const shell = document.querySelector('.app-shell');
  shell.dataset.state = 'chat';
  const empty = document.getElementById('emptyState');
  if (empty) empty.style.display = 'none';
  const list = document.getElementById('messageList');
  if (!list) return { list: false };
  list.hidden = false;
  const user = document.getElementById('userMessageTemplate').content.firstElementChild.cloneNode(true);
  const bubble = user.querySelector('.message-bubble');
  if (bubble) bubble.textContent = '안녕하세요, 오늘 일정을 요약해 주세요.';
  list.appendChild(user);
  const assistant = document.getElementById('assistantMessageTemplate').content.firstElementChild.cloneNode(true);
  const content = assistant.querySelector('.assistant-content');
  if (content) content.textContent = '네, 오늘 일정은 세 가지입니다.';
  list.appendChild(assistant);
  return { ready: true };
}"""

MEASURE_JS = """() => {
  const geo = (sel) => {
    const el = document.querySelector(sel);
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return { x: r.x, w: r.width, cx: r.x + r.width / 2 };
  };
  const dur = (sel, prop) => {
    const el = document.querySelector(sel);
    if (!el) return null;
    const cs = getComputedStyle(el);
    return { duration: cs.getPropertyValue('transition-duration'), property: cs.getPropertyValue('transition-property') };
  };
  return {
    vw: window.innerWidth,
    token: getComputedStyle(document.documentElement).getPropertyValue('--padiem-screen-center-column-min-width').trim(),
    shift: getComputedStyle(document.querySelector('.app-shell')).getPropertyValue('--chat-center-shift').trim(),
    theme: document.documentElement.dataset.theme,
    sidebar: geo('#sidebar'),
    conv: geo('.conversation'),
    list: geo('#messageList'),
    content: geo('.assistant-content'),
    wrap: geo('.composer-wrap'),
    shell: geo('.app-shell'),
    convTransition: dur('.conversation', 'margin-left'),
    wrapTransition: dur('.composer-wrap', 'left'),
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


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as playwright:
        instance = playwright.chromium.launch(headless=True)
        yield instance
        instance.close()


def _measure(browser, site, theme, width, collapsed, reduced_motion=False, force_gutter=False):
    context = browser.new_context(
        viewport={"width": width, "height": 900},
        reduced_motion="reduce" if reduced_motion else "no-preference",
    )
    page = context.new_page()
    page.add_init_script(FETCH_STUB)
    page.goto(f"{site}?theme={theme}", wait_until="load", timeout=30000)
    page.wait_for_selector(".app-shell", timeout=15000)
    assert page.evaluate(FILL_JS) == {"ready": True}
    if collapsed:
        page.evaluate(
            "document.querySelector('.app-shell').classList.add('sidebar-collapsed')"
        )
    if force_gutter:
        # Reserve a classic-scrollbar gutter so 100vw and the visible
        # width differ, as on Windows with classic scrollbars.
        page.evaluate(
            "() => { document.documentElement.style.scrollbarGutter = 'stable';"
            " document.documentElement.style.overflowY = 'scroll';"
            " document.body.style.minHeight = '200vh'; }"
        )
        page.wait_for_timeout(600)
    page.wait_for_timeout(400)
    data = page.evaluate(MEASURE_JS)
    if theme == "padiem-glass":
        # Compare to the unshifted portrait layout, including positions of
        # descendants: a zero translate still creates a containing block.
        data["unshifted"] = page.evaluate("""() => {
          const nodes = ['.conversation', '#messageList', '.assistant-content', '.composer-wrap']
            .map(selector => document.querySelector(selector));
          const rects = () => nodes.map(node => node.getBoundingClientRect().toJSON());
          const before = rects();
          for (const node of [nodes[0], nodes[3]]) {
            node.style.transitionProperty = 'none';
            node.style.translate = 'none';
          }
          return {before, after: rects()};
        }""")
    context.close()
    assert data["theme"] == theme
    return data


def _diff(geo, vw):
    return geo["cx"] - vw / 2


@pytest.mark.parametrize("width", [1440, BOUNDARY])
@pytest.mark.parametrize("collapsed", [False, True])
def test_column_centres_on_screen_at_and_above_boundary(browser, site, width, collapsed):
    data = _measure(browser, site, "light", width, collapsed)
    vw = data["vw"]
    for key in ("conv", "list", "wrap"):
        assert abs(_diff(data[key], vw)) <= 2, (width, collapsed, key, data[key])
    assert abs(data["content"]["w"] - 770) <= 1, data["content"]


def test_1280_collapsed_centres_and_expanded_falls_back_without_overlap(browser, site):
    collapsed = _measure(browser, site, "light", 1280, True)
    assert abs(_diff(collapsed["conv"], 1280)) <= 2
    assert abs(collapsed["content"]["w"] - 770) <= 1

    expanded = _measure(browser, site, "light", 1280, False)
    # Below the boundary the column keeps the panel-centred placement:
    # its centre stays half a rail (126px) right of the screen centre.
    assert abs(_diff(expanded["conv"], 1280) - 126) <= 2
    sidebar_right = expanded["sidebar"]["x"] + expanded["sidebar"]["w"]
    assert expanded["list"]["x"] >= sidebar_right
    assert expanded["content"]["x"] >= sidebar_right
    assert expanded["wrap"]["x"] >= sidebar_right


def test_1024_expanded_falls_back_without_overlap(browser, site):
    data = _measure(browser, site, "light", 1024, False)
    assert abs(_diff(data["conv"], 1024) - 126) <= 2
    sidebar_right = data["sidebar"]["x"] + data["sidebar"]["w"]
    assert data["list"]["x"] >= sidebar_right
    assert data["content"]["x"] >= sidebar_right


def test_390_layout_unchanged(browser, site):
    data = _measure(browser, site, "light", 390, False)
    assert abs(data["conv"]["w"] - 366) <= 1, data["conv"]
    assert abs(_diff(data["conv"], 390)) <= 2
    assert abs(data["content"]["w"] - 325) <= 1, data["content"]


def test_boundary_token_is_the_named_minimum_width(browser, site):
    data = _measure(browser, site, "light", BOUNDARY, False)
    assert data["token"] == f"{BOUNDARY}px"
    assert abs(_diff(data["conv"], BOUNDARY)) <= 2


def test_reduced_motion_removes_the_column_transition(browser, site):
    normal = _measure(browser, site, "light", 1440, False)
    assert normal["convTransition"]["duration"] == "0.15s"
    assert normal["wrapTransition"]["duration"] == "0.15s"
    reduced = _measure(browser, site, "light", 1440, False, reduced_motion=True)
    # The global reduced-motion rule in styles.css floors every transition
    # duration at .001ms with !important, so the computed duration
    # serialises as 1e-06s; no visible transition runs.
    for key in ("convTransition", "wrapTransition"):
        assert reduced[key]["duration"] in ("0s", "1e-06s"), reduced[key]
    # Centring itself still applies under reduced motion.
    assert abs(_diff(reduced["conv"], 1440)) <= 2


def test_glass_theme_geometry_is_unchanged(browser, site):
    data = _measure(browser, site, "padiem-glass", 1440, False)
    # Glass keeps its portrait composition: the column stays left of the
    # screen centre by the portrait reservation, exactly as before.
    assert abs(_diff(data["conv"], 1440) + 99.6) <= 3


@pytest.mark.parametrize("theme", ["light", "dark", "padiem-home", "padiem-glass"])
@pytest.mark.parametrize("width", [1440, BOUNDARY, 1280, 390])
@pytest.mark.parametrize("collapsed", [False, True], ids=["expanded", "collapsed"])
@pytest.mark.parametrize("force_gutter", [False, True], ids=["normal", "gutter"])
def test_center_shift_by_theme_and_viewport(browser, site, theme, width, collapsed, force_gutter):
    data = _measure(browser, site, theme, width, collapsed, force_gutter=force_gutter)
    if force_gutter:
        assert data["shell"]["w"] < width
    if theme == "padiem-glass":
        assert data["shift"] == "0px"
        assert data["unshifted"]["before"] == data["unshifted"]["after"]
        return
    assert data["shift"]
    panel_offset = 126 if width == 1280 and not collapsed else 0
    for key in ("conv", "list", "wrap"):
        assert abs(data[key]["cx"] - data["shell"]["cx"] - panel_offset) <= 2, (key, data)
    if width >= 1280:
        assert abs(data["content"]["w"] - 770) <= 1


def test_centring_uses_visible_width_when_a_scrollbar_gutter_is_present(browser, site):
    # With a reserved scrollbar gutter the visible width is narrower than
    # 100vw; centring must follow the visible width (app-shell box), not vw.
    data = _measure(browser, site, "light", 1440, False, force_gutter=True)
    visible_centre = data["shell"]["cx"]
    assert abs(data["conv"]["cx"] - visible_centre) <= 2, data["conv"]
    assert abs(data["wrap"]["cx"] - visible_centre) <= 2, data["wrap"]

    below = _measure(browser, site, "light", 1280, False, force_gutter=True)
    visible_centre = below["shell"]["cx"]
    # Below the boundary the fallback is panel-centred on the visible
    # basis: half a rail right of the visible centre, not of 100vw.
    assert abs((below["conv"]["cx"] - visible_centre) - 126) <= 2, below["conv"]

"""#5297 first screen: the composer does not move while the first screen settles.

The composer action row is not complete at the first paint. The voice
affordance and model selector arrive later and must not move the composer.

The tools row is the free space of the action row, so on a phone it is 182px
wide and can wrap. The voice control narrows that row when it mounts; the tier
pill keeps its reserved first-screen slot until the selector is ready.

These regressions assert (a) the composer reserves the space of everything that
lands after the first paint, (b) the first screen does not shift while it
settles, and (c) the settled composer is the composer of today - the same
rects, the same control states.

No new component, screen, endpoint, hidden control or delay is introduced, and
the #5014 clearance contract, the #5222 selection contract and the #4379
attachment contracts are untouched by this file.
"""
from __future__ import annotations

import http.server
import io
import json
import re
import threading
from pathlib import Path

import pytest

# The static contract tests below must run everywhere (the required CI lane
# installs no browser), so Playwright is optional here and only the real
# browser checks are skipped when it is absent.
try:  # pragma: no cover - environment dependent
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover - environment dependent
    sync_playwright = None

requires_browser = pytest.mark.skipif(
    sync_playwright is None, reason="playwright is not installed in this environment"
)

# #8060: shipped reads live in _support; the CSS and browser checks stay.
from _support import first_screen_layout_shift_source as sheets

# The phone and the desktop of the report.
WINDOWS = ((390, 844), (1440, 900))

# The deployment capability of the running service, and a signed-in account, so
# the late arrivals of the first screen really happen.
HEALTH = {
    "web_tools_ready": True,
    "deep_research_ready": False,
    "auth_configured": True,
    "history_store_bound": True,
    "projects_code_ready": True,
    "projects_code_store_bound": True,
    "saved_outputs_code_ready": True,
    "saved_output_store_bound": True,
}
AUTH = {
    "ready": True,
    "authenticated": True,
    "user": {"name": "Padiem Owner", "email": "owner@example.invalid"},
    "session_state": "active",
    "history_ready": True,
    "project_files_ready": True,
    "methods": {"google": True, "password": False},
}

# How long the capability takes, so the late arrival lands inside the test.
CAPABILITY_DELAY_SECONDS = 1.5

MIME = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".json": "application/json",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".webp": "image/webp",
    ".woff2": "font/woff2",
    ".ico": "image/x-icon",
}


def preview_rules() -> str:
    """The reservations without the comments, so a rule body is a rule body."""
    css = sheets.sheet("attachments.css").split("/* END COMPOSER RESERVATIONS */", 1)[0]
    return re.sub(r"/\*.*?\*/", "", css, flags=re.S)


class Handler(http.server.SimpleHTTPRequestHandler):
    """The static page plus the two endpoints the first screen waits for."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=sheets.static_dir(), **kwargs)

    def log_message(self, *_args):
        pass

    def do_GET(self):
        path = self.path.split("?", 1)[0].split("#", 1)[0]
        if path == "/health":
            import time

            time.sleep(CAPABILITY_DELAY_SECONDS)
            return self._json(HEALTH)
        if path == "/api/auth/status":
            return self._json(AUTH)
        return super().do_GET()

    def _json(self, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True


@pytest.fixture(scope="module")
def server():
    with Server(("127.0.0.1", 0), Handler) as web:
        thread = threading.Thread(target=web.serve_forever, daemon=True)
        thread.start()
        yield f"http://127.0.0.1:{web.server_address[1]}/index.html?theme=padiem-glass"
        web.shutdown()


@pytest.fixture(scope="module")
def browser():
    if sync_playwright is None:
        pytest.skip("playwright is not installed in this environment")
    with sync_playwright() as pw:
        instance = pw.chromium.launch(headless=True)
        yield instance
        instance.close()


# ---------------------------------------------------------------------------
# Static contracts (always run)
# ---------------------------------------------------------------------------


def test_the_tier_pill_keeps_its_slot_before_the_tier_control_is_installed():
    """The pill is hidden by the first-use rule until the tier control exists.

    The slot is reserved with the pill's own box, so the tier control's
    installation does not re-wrap the tools row.
    """
    css = preview_rules()
    rule = re.search(
        r"#composerForm \.composer-tools \.model-pill\s*\{(?P<body>[^}]*)\}", css
    )
    assert rule is not None, "the tier pill reservation is missing"
    body = rule.group("body")
    # The first-use rule hides the pill; the reservation keeps its box.
    assert "display: inline-flex;" in body
    assert "visibility: hidden" in body
    assert "width: 116px" in body


def test_web_search_slot_is_removed_while_the_tier_slot_remains():
    css = preview_rules()
    assert "webSearchButton" not in css
    assert "#composerForm .composer-tools .model-pill" in css
    assert "width: 116px" in css
    assert 'id="webSearchButton"' not in sheets.sheet("index.html")

def test_the_voice_controls_space_is_reserved_and_given_back():
    """The voice control is mounted after the first paint.

    Its space is reserved while it is missing, and the reservation is given
    back when it is there, so the settled composer is laid out exactly as it
    is today. #5561: the voice waveform shares the send button's slot, so the
    microphone is the only separate voice control.
    """
    css = preview_rules()
    rule = re.search(
        r"\.composer-actions:not\(:has\(> #voiceMicButton\)\)"
        r" #sendButton\s*\{(?P<body>[^}]*)\}",
        css,
    )
    assert rule is not None, "the voice control space reservation is missing"
    assert "margin-left" in rule.group("body")
    assert "calc(44px + 10px)" in rule.group("body")


def test_no_control_is_hidden_from_the_user_by_the_reservations():
    """A reservation is not a removal.

    The tier pill stays hidden until product-capabilities.js installs its
    model control. No reservation rule may remove a control the product shows;
    the search and research controls are absent by product decision.
    """
    css = preview_rules()
    assert "display: none" not in css, "a reservation may not remove a control"
    # The pill is shown again as soon as the model control exists.
    shown = re.search(
        r"#composerForm \.composer-tools \.model-pill\[data-mode-control=\"true\"\]\s*"
        r"\{(?P<body>[^}]*)\}",
        css,
    )
    assert shown is not None, "the tier pill is never shown again"
    assert "visibility: visible" in shown.group("body")


# ---------------------------------------------------------------------------
# Browser contracts
# ---------------------------------------------------------------------------

FIRST_SCREEN = r"""
(() => {
  window.__b = {cls: 0, entries: [], composer: [], tools: [], form: []};
  const isComposer = (node) => Boolean(node) && (
    node.id === 'composerForm' || node.id === 'messageInput' ||
    node.classList && (node.className || '').toString().split(' ').some(
      (name) => ['composer-wrap', 'composer-tools', 'model-pill'].includes(name)));
  new PerformanceObserver((list) => {
    list.getEntries().forEach((entry) => {
      if (entry.hadRecentInput) return;
      const hits = (entry.sources || []).filter((s) => isComposer(s.node));
      if (!hits.length) return;
      window.__b.cls += entry.value;
      window.__b.entries.push(Number(entry.value.toFixed(5)));
    });
  }).observe({type: 'layout-shift', buffered: true});
  const rect = (el) => {
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)];
  };
  const snap = () => {
    const wrap = document.querySelector('.composer-wrap');
    const form = document.getElementById('composerForm');
    const tools = document.querySelector('.composer-tools');
    const input = document.getElementById('messageInput');
    const send = document.getElementById('sendButton');
    if (!wrap || !form || !tools || !input || !send) return null;
    const r = wrap.getBoundingClientRect();
    if (r.height < 2) return null;
    return {
      top: Math.round(r.y),
      height: Math.round(r.height),
      tools: rect(tools),
      form: rect(form),
      input: rect(input),
      send: rect(send),
    };
  };
  const tick = () => {
    const now = snap();
    if (now) {
      const last = window.__b.composer[window.__b.composer.length - 1];
      if (!last || last.top !== now.top || last.height !== now.height) {
        window.__b.composer.push(now);
      }
    }
    requestAnimationFrame(tick);
  };
  requestAnimationFrame(tick);
})()
"""


@requires_browser
@pytest.mark.parametrize("width,height", WINDOWS)
def test_the_first_screen_does_not_shift_while_it_settles(browser, server, width, height):
    """The defect itself: the composer must not move on the first screen.

    The composer is sampled every frame from the first frame to the settled
    screen, and every layout shift that touches the composer is recorded, so
    a late arrival still shows up here.
    """
    page = browser.new_page(viewport={"width": width, "height": height})
    page.add_init_script(FIRST_SCREEN)
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(server, wait_until="domcontentloaded")
    page.wait_for_timeout(int(CAPABILITY_DELAY_SECONDS * 1000) + 3000)

    state = page.evaluate("() => window.__b")
    samples = state["composer"]
    assert samples, "the composer was never sampled"
    heights = {sample["height"] for sample in samples}
    tops = {sample["top"] for sample in samples}
    assert len(heights) == 1, ("the composer height changed on the first screen", samples)
    assert len(tops) == 1, ("the composer top edge moved on the first screen", samples)
    assert state["cls"] == 0, ("composer-attributed layout shift", state, samples)
    assert not errors, errors
    page.close()


@requires_browser
def test_the_settled_composer_is_the_composer_of_today(browser, server):
    """The reservation changes the first screen, not the settled composer.

    Every control the deployment serves is in its final place and visible, and
    the composer keeps the size the settled screen has.
    """
    page = browser.new_page(viewport={"width": 390, "height": 844})
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(server, wait_until="domcontentloaded")
    page.wait_for_timeout(int(CAPABILITY_DELAY_SECONDS * 1000) + 3000)

    state = page.evaluate(
        """() => {
          const rect = (sel) => {
            const el = document.querySelector(sel);
            if (!el) return null;
            const r = el.getBoundingClientRect();
            return [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)];
          };
          const pill = document.querySelector('.composer-tools .model-pill');
          return {
            tools: rect('.composer-tools'),
            form: rect('#composerForm'),
            send: rect('#sendButton'),
            pillVisible: Boolean(pill) && getComputedStyle(pill).visibility === 'visible',
            pillModeControl: pill ? pill.getAttribute('data-mode-control') : null,
            webControlsAbsent: !document.getElementById('webSearchButton') && !document.getElementById('deepResearchButton'),
            micMounted: Boolean(document.getElementById('voiceMicButton')),
            waveMounted: Boolean(document.querySelector('#sendButton .send-waveform-icon')),
          };
        }"""
    )
    # The tier control is installed and the tier pill is shown.
    assert state["pillModeControl"] == "true", state
    assert state["pillVisible"] is True, state
    # Search controls remain absent; the tier control still occupies its reserved slot.
    assert state["webControlsAbsent"] is True, state
    # The voice controls are mounted and the composer is laid out. #5561: the
    # waveform shares the send button's slot, so the slot carries the icon.
    assert state["micMounted"] is True, state
    assert state["waveMounted"] is True, state
    # #5561: the voice waveform shares the send button's slot, so the action
    # row holds one voice control less. The tools row keeps its own width and
    # now fits on one line at 390px, so the settled composer is more compact.
    assert state["tools"] is not None and state["tools"][3] == 44, state
    assert state["form"] is not None, state
    # The tools row stays inside the composer: no control is pushed out of
    # the frame.
    assert state["tools"][0] + state["tools"][2] <= state["form"][0] + state["form"][2], state
    assert not errors, errors
    page.close()


AVATAR_THEMES = ("light", "dark", "cinematic", "padiem-home", "padiem-glass")
AVATAR_PALETTE = """node => {
    const {color, backgroundColor} = getComputedStyle(node);
    const canvas = document.createElement('canvas');
    canvas.width = 2;
    canvas.height = 1;
    const ctx = canvas.getContext('2d', {willReadFrequently: true});
    ctx.fillStyle = color;
    ctx.fillRect(0, 0, 1, 1);
    ctx.fillStyle = backgroundColor;
    ctx.fillRect(1, 0, 1, 1);
    return [[...ctx.getImageData(0, 0, 1, 1).data], [...ctx.getImageData(1, 0, 1, 1).data]];
}"""


def _avatar_contrast(foreground, background):
    def luminance(rgb):
        def linear(channel):
            channel /= 255
            return channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4

        r, g, b = (linear(channel) for channel in rgb)
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    low, high = sorted((luminance(foreground), luminance(background)))
    return (high + 0.05) / (low + 0.05)


@requires_browser
@pytest.mark.parametrize("theme", AVATAR_THEMES)
@pytest.mark.parametrize("width,height", ((1440, 950), (390, 844)))
def test_sidebar_avatar_text_contrast_is_at_least_4_5(browser, server, theme, width, height):
    """Read the real signed-in initial and sample the composited avatar face."""
    from PIL import Image

    page = browser.new_page(viewport={"width": width, "height": height}, reduced_motion="reduce")
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    try:
        page.route("**/health", lambda route: route.fulfill(json=HEALTH))
        page.goto(server.partition("?")[0] + "?theme=" + theme, wait_until="load")
        avatar = page.locator(".sidebar-account[data-account-state='signed_in'] > .account-avatar:not([hidden])")
        avatar.wait_for(state="visible")
        if width == 390:
            page.locator("#mobileMenu").click()
            page.wait_for_function("document.getElementById('sidebar').getBoundingClientRect().left >= -0.1")
        page.wait_for_function("document.fonts.status === 'loaded'")
        assert avatar.inner_text() == AUTH["user"]["name"][0]
        assert page.locator("html").get_attribute("data-theme") == theme
        foreground, _ = avatar.evaluate(AVATAR_PALETTE)
        assert foreground[3] == 255
        with Image.open(io.BytesIO(avatar.screenshot(animations="disabled"))) as capture:
            image = capture.convert("RGB")
            # The sides of the face at mid-height are clear of the initial and border.
            patches = [image.getpixel((x, image.height // 2)) for x in (8, image.width - 9)]
        ratios = [_avatar_contrast(foreground[:3], patch) for patch in patches]
        assert min(ratios) >= 4.5, (theme, width, foreground, patches, ratios)
        assert not errors, errors
    finally:
        page.close()


@requires_browser
@pytest.mark.parametrize("theme", AVATAR_THEMES)
@pytest.mark.parametrize("account_state", ("guest", "expired"))
def test_sidebar_avatar_fallback_palette_contrast(browser, server, theme, account_state):
    """The default and expired palettes keep the opaque plate and legible ink."""
    page = browser.new_page()
    try:
        page.route("**/health", lambda route: route.fulfill(json=HEALTH))
        page.goto(server.partition("?")[0] + "?theme=" + theme, wait_until="load")
        page.evaluate("""state => {
            const row = document.createElement('div');
            row.className = 'sidebar-account';
            row.dataset.accountState = state;
            const avatar = document.createElement('span');
            avatar.id = 'avatarFallbackFixture';
            avatar.className = 'account-avatar';
            row.append(avatar);
            document.querySelector('.sidebar').append(row);
        }""", account_state)
        foreground, background = page.locator("#avatarFallbackFixture").evaluate(AVATAR_PALETTE)
        assert foreground[3] == background[3] == 255
        assert _avatar_contrast(foreground[:3], background[:3]) >= 4.5
    finally:
        page.close()


@requires_browser
def test_help_anchor_has_no_underline_and_keeps_keyboard_focus(browser, server):
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    try:
        page.goto(server, wait_until="domcontentloaded")
        page.wait_for_timeout(int(CAPABILITY_DELAY_SECONDS * 1000) + 150)
        link = page.locator("#helpNavLink")
        link.hover()
        assert page.eval_on_selector("#helpNavLink", "el => getComputedStyle(el).textDecorationLine") == "none"
        page.evaluate(
            """() => {
                const link = document.getElementById('helpNavLink');
                const items = [...document.querySelectorAll('a[href],button:not(:disabled)')]
                    .filter(el => el.getClientRects().length);
                const index = items.indexOf(link);
                if (index <= 0) throw new Error('help link has no preceding keyboard target');
                items[index - 1].focus();
            }"""
        )
        page.keyboard.press("Tab")
        value = page.evaluate(
            """() => {
                const link = document.getElementById('helpNavLink');
                const style = getComputedStyle(link);
                return {active: document.activeElement === link,
                    focusVisible: link.matches(':focus-visible'),
                    outline: style.outlineStyle,
                    boxShadow: style.boxShadow,
                    decoration: style.textDecorationLine};
            }"""
        )
        assert value["active"] and value["focusVisible"], value
        assert value["decoration"] == "none", value
        assert value["outline"] != "none" or value["boxShadow"] != "none", value
    finally:
        page.close()


@requires_browser
@pytest.mark.parametrize("width,height", WINDOWS)
def test_attachment_to_model_pill_uses_the_standard_composer_gap(browser, server, width, height):
    page = browser.new_page(viewport={"width": width, "height": height})
    try:
        page.goto(server, wait_until="domcontentloaded")
        page.wait_for_function(
            """() => {
                const pill = document.querySelector('.composer-tier-trigger[data-mode-control="true"]');
                return pill && document.getElementById('attachmentButton');
            }""",
            timeout=10_000,
        )
        value = page.evaluate(
            """() => {
                const tools = document.querySelector('.composer-tools');
                const attachment = document.getElementById('attachmentButton').getBoundingClientRect();
                const model = document.querySelector('.composer-tier-trigger').getBoundingClientRect();
                const style = getComputedStyle(tools);
                return {gap: parseFloat(style.columnGap), distance: model.left - attachment.right,
                    sameRow: Math.abs((model.top + model.height / 2) - (attachment.top + attachment.height / 2)) < 4,
                    overflow: document.documentElement.scrollWidth > document.documentElement.clientWidth + 1};
            }"""
        )
        assert value["sameRow"], value
        assert abs(value["distance"] - value["gap"]) <= 1.5, value
        assert not value["overflow"], value
    finally:
        page.close()

"""Live thought/work-title shimmer: parsed CSS and actual browser colours."""
from __future__ import annotations

import http.server
import io
import json
import math
import threading
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from css_rules import declaration, find_rules_with_selector, rules_for_sheet

STATIC = Path(__file__).resolve().parents[1] / "static"
THEMES = ("light", "dark", "cinematic", "padiem-home", "padiem-glass")
THOUGHT = '.assistant-message[data-lifecycle="streaming"]:not([data-answer-started="true"]) .orchestration-thought-summary > summary'
WORK = '.assistant-message[data-lifecycle="streaming"] .capability-kit-header:has(> .capability-current.padiem-activity-sweep:not([hidden])) > strong'
ANIMATION = "padiem-active-title-shimmer"
TARGETS = ("#shimmerFixture .orchestration-thought-summary > summary",
           "#shimmerFixture .capability-kit-header > strong")


def test_title_animation_is_limited_to_existing_live_state_and_motion_preference():
    rules = rules_for_sheet("active-title-shimmer.css")
    for selector in (THOUGHT, WORK):
        matching = find_rules_with_selector(rules, selector)
        assert len(matching) == 1
        rule = matching[0]
        assert "prefers-reduced-motion: no-preference" in rule.media
        assert "forced-colors: none" in rule.media
        assert declaration(rule, "background-clip") == "text"
        assert declaration(rule, "animation") == f"{ANIMATION} 2.4s linear infinite"
        assert declaration(rule, "color") == "transparent"
        assert all("!important" not in value for value in rule.declarations.values())


class StaticHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC), **kwargs)

    def log_message(self, *_args):
        pass


@pytest.fixture(scope="module")
def shimmer_site():
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), StaticHandler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/index.html"
        finally:
            server.shutdown()
            worker.join(timeout=5)


@pytest.fixture(scope="module")
def shimmer_browser():
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            yield browser
        finally:
            browser.close()


AUTH = {
    "ready": True, "authenticated": True,
    "user": {"name": "Test owner", "email": "owner@example.invalid"},
    "session_state": "active", "history_ready": True, "project_files_ready": True,
    "methods": {"google": True, "password": False},
}
HEALTH = {"web_tools_ready": True, "auth_configured": True,
          "history_store_bound": True, "projects_code_ready": True,
          "projects_code_store_bound": True, "saved_outputs_code_ready": True,
          "saved_output_store_bound": True}

MOUNT = r"""() => {
  const article = document.querySelector('.capability-kit').closest('article');
  article.id = 'shimmerFixture';
  delete article.dataset.capabilityPreview;
  article.querySelectorAll('[data-orchestration-ui]').forEach(node => node.remove());
  const api = window.PadiemChatLifecycle;
  api.set(article, api.states.STREAMING);
  api.renderTaskStatus(article);
  window.PadiemChatThoughtPanel.handleFrame(article,
    {event: 'thought', data: JSON.stringify({text:'Test thought'})},
    {activeLabel:'Thinking'});
  return article.dataset.lifecycle;
}"""

READ_STYLE = r"""el => {
  const style = getComputedStyle(el);
  return {animation: style.animationName, clip: style.backgroundClip,
          image: style.backgroundImage, color: style.color};
}"""

READ_GRADIENT = r"""el => {
  const style = getComputedStyle(el);
  const stops = style.backgroundImage.match(/(?:rgba?|color)\([^()]+\)/g) || [];
  const canvas = document.createElement('canvas');
  canvas.width = canvas.height = 1;
  const ctx = canvas.getContext('2d');
  const colors = stops.map(stop => {
    ctx.clearRect(0, 0, 1, 1);
    ctx.fillStyle = stop;
    ctx.fillRect(0, 0, 1, 1);
    return [...ctx.getImageData(0, 0, 1, 1).data];
  });
  const animation = el.getAnimations().find(a => a.animationName === 'padiem-active-title-shimmer');
  animation.pause();
  animation.currentTime = 0;
  const start = getComputedStyle(el).backgroundPositionX;
  animation.currentTime = 1200;
  const middle = getComputedStyle(el).backgroundPositionX;
  const range = document.createRange();
  range.selectNodeContents(el);
  const rects = [...range.getClientRects()].map(r =>
    ({left:r.left,top:r.top,right:r.right,bottom:r.bottom}));
  return {colors, start, middle, rects, image:style.backgroundImage};
}"""


def luminance(rgb):
    def linear(value):
        c = value / 255.0
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    return sum(w * linear(c) for w, c in zip((0.2126, 0.7152, 0.0722), rgb))


def ratio(a, b):
    low, high = sorted((a, b))
    return (high + 0.05) / (low + 0.05)


def measure_title(page, selector):
    image_module = pytest.importorskip("PIL.Image")
    title = page.locator(selector)
    title.scroll_into_view_if_needed()
    style = title.evaluate(READ_STYLE)
    assert style["animation"] == ANIMATION, style
    assert style["clip"] == "text", style
    assert style["color"] == "rgba(0, 0, 0, 0)", style
    gradient = title.evaluate(READ_GRADIENT)
    colors = gradient["colors"]
    assert len(colors) == 3 and colors[0] == colors[2] and colors[0] != colors[1], gradient
    assert all(c[3] == 255 for c in colors), gradient
    assert float(gradient["start"].rstrip("%")) > float(gradient["middle"].rstrip("%")), gradient
    # The gradient uses sRGB interpolation. Every channel is monotone between
    # these stops, so the darkest and brightest stops bound all intermediate
    # luminances; measure both against every real background pixel.
    darkest, brightest = sorted(colors[:2], key=luminance)
    assert all(a <= b for a, b in zip(darkest[:3], brightest[:3])), colors
    title.evaluate("el => { el.style.visibility = 'hidden'; }")
    try:
        screenshot = image_module.open(io.BytesIO(page.screenshot())).convert("RGB")
    finally:
        title.evaluate("el => { el.style.removeProperty('visibility'); }")
    backgrounds = set()
    for rect in gradient["rects"]:
        x1, y1 = max(0, math.floor(rect["left"])), max(0, math.floor(rect["top"]))
        x2, y2 = min(screenshot.width, math.ceil(rect["right"])), min(screenshot.height, math.ceil(rect["bottom"]))
        if x2 > x1 and y2 > y1:
            backgrounds.update(screenshot.crop((x1, y1, x2, y2)).getdata())
    assert backgrounds, gradient
    # A luminance within the gradient range would permit a 1:1 instant.
    bounds = luminance(darkest), luminance(brightest)
    bg_luminance = [luminance(pixel) for pixel in backgrounds]
    assert all(not bounds[0] <= bg <= bounds[1] for bg in bg_luminance), (colors, gradient)
    dark_ratios = [ratio(bounds[0], bg) for bg in bg_luminance]
    bright_ratios = [ratio(bounds[1], bg) for bg in bg_luminance]
    evidence = {"darkest_rgb": darkest[:3], "brightest_rgb": brightest[:3],
                "darkest_min": round(min(dark_ratios), 3),
                "brightest_min": round(min(bright_ratios), 3),
                "max": round(max(dark_ratios + bright_ratios), 3)}
    assert min(dark_ratios + bright_ratios) >= 4.5, evidence
    return evidence


def assert_plain(page, selector):
    style = page.locator(selector).evaluate(READ_STYLE)
    assert style["animation"] == "none", style
    assert style["image"] == "none", style
    assert style["color"] not in ("transparent", "rgba(0, 0, 0, 0)"), style


def set_lifecycle(page, state):
    page.evaluate("""state => {
      const article = document.getElementById('shimmerFixture');
      const api = window.PadiemChatLifecycle;
      api.set(article, state);
      api.renderTaskStatus(article);
    }""", state)


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("width", (390, 1440))
def test_live_titles_and_contrast_in_real_page(shimmer_browser, shimmer_site, theme, width):
    page = shimmer_browser.new_page(viewport={"width": width, "height": 900},
                                   device_scale_factor=1, reduced_motion="no-preference")

    def offline(route):
        path = urlsplit(route.request.url).path
        if not route.request.url.startswith(shimmer_site.rsplit("/", 1)[0] + "/"):
            return route.abort()
        if path == "/api/auth/status":
            return route.fulfill(json=AUTH)
        if path == "/health":
            return route.fulfill(json=HEALTH)
        if path.startswith("/api/") or route.request.method != "GET":
            return route.fulfill(status=404, json={"ok": False})
        return route.continue_()

    page.route("**/*", offline)
    try:
        page.goto(f"{shimmer_site}?theme={theme}&capability-preview=synthetic", wait_until="domcontentloaded")
        page.locator(".capability-kit").first.wait_for(timeout=15000)
        assert page.evaluate("document.documentElement.dataset.theme") == theme
        assert page.evaluate(MOUNT) == "streaming"
        page.evaluate("async () => await document.fonts.ready")
        page.wait_for_function("() => document.querySelector('#shimmerFixture .capability-kit-header > strong') && getComputedStyle(document.querySelector('#shimmerFixture .capability-kit-header > strong')).animationName === 'padiem-active-title-shimmer'")
        evidence = {name: measure_title(page, selector) for name, selector in zip(("thought", "work"), TARGETS)}
        print("SHIMMER_CONTRAST", json.dumps({"theme": theme, "width": width, **evidence}))
        page.evaluate("document.getElementById('shimmerFixture').dataset.answerStarted = 'true'")
        assert_plain(page, TARGETS[0])
        assert page.locator(TARGETS[1]).evaluate(READ_STYLE)["animation"] == ANIMATION
        page.evaluate("delete document.getElementById('shimmerFixture').dataset.answerStarted")
        for state in ("completed", "failed", "cancelled", "timed_out", "waiting_for_approval"):
            set_lifecycle(page, state)
            # The thought summary stays on the finished turn and goes plain.
            assert_plain(page, TARGETS[0])
            if state == "waiting_for_approval":
                assert_plain(page, TARGETS[1])
            else:
                # #9071: a finished plain turn has no stages or evidence to
                # disclose, so the work card itself is removed (its outcome
                # stays in the meta-row badge), not kept as plain text.
                assert page.locator("#shimmerFixture .capability-kit").count() == 0
                assert page.locator(TARGETS[1]).count() == 0
            set_lifecycle(page, "streaming")
        page.emulate_media(reduced_motion="reduce")
        for selector in TARGETS:
            assert_plain(page, selector)
        page.emulate_media(reduced_motion="no-preference")
        for selector in TARGETS:
            assert page.locator(selector).evaluate(READ_STYLE)["animation"] == ANIMATION
    finally:
        page.close()

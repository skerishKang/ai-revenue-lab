"""#9646: stop button replaces send in the same slot; background motion setting.

The stop control must occupy the send button's box (same position and size,
send hidden), with a centered square icon legible in every theme, keyboard
focus kept, and the existing cancel behavior untouched. The Glass portrait
background keeps moving by default, freezes when the user turns background
motion off (read order: bgmotion URL parameter, then the reviewed
localStorage choice, then on), and never moves while the OS
reduced-motion setting is on, whatever the toggle says.
"""
from __future__ import annotations

import re
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "static"
THEMES = ("light", "dark", "cinematic", "padiem-home", "padiem-glass")


@pytest.fixture(scope="module")
def site():
    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(STATIC), **kwargs)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


def _rgb(value):
    if value.startswith("#") and len(value) == 7:
        return [int(value[i:i + 2], 16) for i in (1, 3, 5)], 1
    nums = [float(x) for x in re.findall(r"[\d.]+", value)]
    assert len(nums) in (3, 4), value
    return nums[:3], nums[3] if len(nums) == 4 else 1


def _composite(fg, bg):
    front, opacity = _rgb(fg)
    back, _ = _rgb(bg)
    return [opacity * a + (1 - opacity) * b for a, b in zip(front, back)]


def _contrast(fg, bg):
    def luminance(rgb):
        c = [v / 255 for v in rgb]
        c = [v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4 for v in c]
        return sum(a * b for a, b in zip(c, (.2126, .7152, .0722)))

    a, b = sorted((luminance(fg), luminance(bg)), reverse=True)
    return (a + .05) / (b + .05)


def _show_stop(page):
    """Paint the stop control the way the in-flight composer shows it."""
    page.locator("#cancelStreamButton").evaluate("(b)=>{b.hidden=false;b.disabled=false}")


def _stable_box(page, selector):
    """Wait until the box stops moving between two reads (boot layout settles)."""
    locator = page.locator(selector)
    previous = locator.bounding_box()
    for _ in range(20):
        page.wait_for_timeout(150)
        current = locator.bounding_box()
        if current is not None and previous is not None and current == previous:
            return current
        previous = current
    raise AssertionError(f"box never settled: {selector} -> {previous}")


@pytest.mark.parametrize("width", (1440, 390))
@pytest.mark.parametrize("theme", THEMES)
def test_stop_occupies_send_slot_same_box_centered_icon_and_focus(site, width, theme):
    sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": width, "height": 900}, service_workers="block")
        try:
            page.goto(site + "/?theme=" + theme, wait_until="domcontentloaded")
            page.wait_for_selector("#sendButton", timeout=6000)
            # The flight status line grows the composer by its own height when
            # an answer starts; measure both buttons with that chrome present
            # so the comparison isolates the slot, not the status line.
            page.evaluate("""() => {
              const s = document.getElementById('composerInteractionStatus');
              if (s) s.hidden = false;
            }""")
            send_box = _stable_box(page, "#sendButton")
            _show_stop(page)
            page.wait_for_timeout(200)
            stop = page.locator("#cancelStreamButton")
            stop_box = stop.bounding_box()
            assert stop_box is not None
            # Same slot, same size: the stop control replaces send exactly.
            assert abs(stop_box["x"] - send_box["x"]) < 1, (theme, width, send_box, stop_box)
            assert abs(stop_box["y"] - send_box["y"]) < 1, (theme, width, send_box, stop_box)
            assert abs(stop_box["width"] - send_box["width"]) < 1, (theme, width, send_box, stop_box)
            assert abs(stop_box["height"] - send_box["height"]) < 1, (theme, width, send_box, stop_box)
            assert page.locator("#sendButton").evaluate("(b)=>getComputedStyle(b).display") == "none"
            # Centered square icon: a block pseudo-element in a centering grid.
            icon = stop.evaluate("""(b) => {
              const p = getComputedStyle(b, '::before');
              const s = getComputedStyle(b);
              return {content: p.content, display: p.display, width: p.width, height: p.height,
                      placeItems: s.placeItems, display2: s.display};
            }""")
            assert icon["content"] == '""', (theme, width, icon)
            assert icon["display"] == "block" and icon["width"] == "12px" and icon["height"] == "12px", (theme, width, icon)
            assert icon["display2"] == "grid" and "center" in icon["placeItems"], (theme, width, icon)
            # Existing wording and keyboard focus stay.
            assert stop.get_attribute("aria-label") == "답변 만들기 취소"
            page.keyboard.press("Tab")
            stop.evaluate("(b)=>b.focus()")
            focused = stop.evaluate("""(b) => ({
              active: document.activeElement === b,
              focusVisible: b.matches(':focus-visible'),
              outlineWidth: getComputedStyle(b).outlineWidth,
            })""")
            assert focused["active"] and focused["focusVisible"], (theme, width, focused)
            assert focused["outlineWidth"] not in ("0px", ""), (theme, width, focused)
            # Behavior unchanged: activating it starts the existing cancel path.
            # The idle page's own sync re-disables the painted stop control, so
            # enable and click in one task, as the in-flight composer would.
            stop.evaluate("(b)=>{b.disabled=false;b.click();}")
            assert stop.evaluate("(b)=>b.textContent") == "취소 중…"
            assert stop.evaluate("(b)=>b.disabled") is True
            assert stop.evaluate("(b)=>b.getAttribute('aria-busy')") == "true"
        finally:
            browser.close()


@pytest.mark.parametrize("width", (1440, 390))
@pytest.mark.parametrize("theme", THEMES)
def test_stop_icon_contrast_at_least_3_to_1_all_themes(site, width, theme):
    sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": width, "height": 900}, service_workers="block")
        try:
            page.goto(site + "/?theme=" + theme, wait_until="domcontentloaded")
            _show_stop(page)
            info = page.locator("#cancelStreamButton").evaluate("""(b) => {
              const body = getComputedStyle(document.body);
              const style = getComputedStyle(b);
              const pseudo = getComputedStyle(b, '::before');
              const backdrop = getComputedStyle(b.parentElement);
              return {fg: style.color, iconBg: pseudo.backgroundColor,
                bg: style.backgroundColor, parent: backdrop.backgroundColor,
                body: body.backgroundColor,
                rootBg: getComputedStyle(document.documentElement).getPropertyValue('--bg').trim()};
            }""")
            base = info["body"] if _rgb(info["body"])[1] > 0 else info["rootBg"]
            back = _composite(info["parent"], base)
            canvas = "rgb(" + ",".join(str(x) for x in back) + ")"
            bg = _composite(info["bg"], canvas)
            fg, _ = _rgb(info["fg"])
            # The square icon paints in the button color on the button face.
            assert _rgb(info["iconBg"])[0] == fg, (theme, width, info)
            assert _contrast(fg, bg) >= 3.0, (theme, width, info, _contrast(fg, bg))
        finally:
            browser.close()


def _motion_sample(page):
    return page.evaluate("""() => {
      const root = document.documentElement;
      const panel = document.querySelector('.main-panel');
      return {
        progress: window.__padiemGlassShell ? window.__padiemGlassShell.progress() : null,
        pointer: root.style.getPropertyValue('--glass-pointer-reveal'),
        artX: root.style.getPropertyValue('--glass-art-x'),
        transform: panel ? getComputedStyle(panel, '::before').transform : null,
        setting: root.getAttribute('data-glass-bg-motion'),
      };
    }""")


def test_background_motion_off_freezes_and_persists_after_reload(site):
    sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1440, "height": 900}, service_workers="block")
        try:
            page.goto(site + "/?theme=padiem-glass", wait_until="domcontentloaded")
            page.wait_for_function("window.__padiemGlassShell && document.getElementById('glassBgMotionToggle')", timeout=10000)
            # Default is on: moving the pointer into the portrait peels the shell.
            assert page.evaluate("() => document.documentElement.getAttribute('data-glass-bg-motion')") == "on"
            page.mouse.move(1440 - 80, 300)
            page.wait_for_function("window.__padiemGlassShell.progress() < 0.9", timeout=6000)
            # Turn it off in Settings; the choice persists in the URL parameter.
            # The sidebar entry is not painted on this surface, so dispatch
            # the same click its handler listens for.
            page.locator("#settingsButton").evaluate("(b)=>b.click()")
            toggle = page.locator("#glassBgMotionToggle")
            toggle.wait_for(state="visible", timeout=6000)
            assert toggle.get_attribute("aria-checked") == "true"
            assert page.locator("#glassBgMotionLabel").inner_text() == "배경 움직임"
            toggle.click()
            assert page.evaluate("() => document.documentElement.getAttribute('data-glass-bg-motion')") == "off"
            assert "bgmotion=off" in page.url, page.url
            assert toggle.get_attribute("aria-checked") == "false"
            page.wait_for_timeout(900)  # let the settling transition finish
            page.mouse.move(120, 300)
            page.mouse.move(1440 - 80, 300)
            page.wait_for_timeout(700)
            first = _motion_sample(page)
            page.mouse.move(120, 300)
            page.mouse.move(1440 - 80, 300)
            page.wait_for_timeout(700)
            second = _motion_sample(page)
            assert first == second, (first, second)
            assert first["progress"] == 1 and float(first["pointer"] or 0) == 0, first
            # Reload: the off choice and the freeze survive.
            page.reload(wait_until="domcontentloaded")
            page.wait_for_function("window.__padiemGlassShell && document.getElementById('glassBgMotionToggle')", timeout=10000)
            assert page.evaluate("() => document.documentElement.getAttribute('data-glass-bg-motion')") == "off"
            page.locator("#settingsButton").evaluate("(b)=>b.click()")
            assert page.locator("#glassBgMotionToggle").get_attribute("aria-checked") == "false"
            page.keyboard.press("Escape")
            page.mouse.move(1440 - 80, 300)
            page.wait_for_timeout(700)
            after_reload = _motion_sample(page)
            assert after_reload["progress"] == 1 and float(after_reload["pointer"] or 0) == 0, after_reload
        finally:
            browser.close()


def test_reduced_motion_freezes_background_even_when_setting_on(site):
    sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context(
            viewport={"width": 1440, "height": 900},
            service_workers="block",
            reduced_motion="reduce",
        )
        page = context.new_page()
        try:
            page.goto(site + "/?theme=padiem-glass&bgmotion=on", wait_until="domcontentloaded")
            page.wait_for_function("window.__padiemGlassShell && document.getElementById('glassBgMotionToggle')", timeout=10000)
            # The stored choice says on; the OS setting still wins.
            assert page.evaluate("() => document.documentElement.getAttribute('data-glass-bg-motion')") == "on"
            page.mouse.move(1440 - 80, 300)
            page.wait_for_timeout(800)
            first = _motion_sample(page)
            page.mouse.move(120, 300)
            page.mouse.move(1440 - 80, 300)
            page.wait_for_timeout(800)
            second = _motion_sample(page)
            assert first == second, (first, second)
            assert first["progress"] == 1 and float(first["pointer"] or 0) == 0, first
            assert first["artX"] == "0px", first
        finally:
            browser.close()


def test_background_motion_off_persists_without_url_param(site):
    # ⑤: toggling off writes the reviewed storage key, so a fresh page
    # opened without any bgmotion parameter still starts off.
    sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1440, "height": 900}, service_workers="block")
        try:
            page.goto(site + "/?theme=padiem-glass", wait_until="domcontentloaded")
            page.wait_for_function("window.__padiemGlassShell && document.getElementById('glassBgMotionToggle')", timeout=10000)
            page.locator("#settingsButton").evaluate("(b)=>b.click()")
            toggle = page.locator("#glassBgMotionToggle")
            toggle.wait_for(state="visible", timeout=6000)
            toggle.click()
            assert page.evaluate("() => localStorage.getItem('padiem.glass.bgMotion')") == "off"
            page.goto(site + "/?theme=padiem-glass", wait_until="domcontentloaded")
            page.wait_for_function("window.__padiemGlassShell && document.getElementById('glassBgMotionToggle')", timeout=10000)
            assert "bgmotion=" not in page.url, page.url
            assert page.evaluate("() => document.documentElement.getAttribute('data-glass-bg-motion')") == "off"
            assert page.evaluate("() => window.__padiemTheme.getGlassBgMotion()") is False
            page.locator("#settingsButton").evaluate("(b)=>b.click()")
            assert page.locator("#glassBgMotionToggle").get_attribute("aria-checked") == "false"
        finally:
            browser.close()


def test_background_motion_storage_blocked_works_as_on(site):
    # ⑥: when storage access throws, reads and writes are guarded and the
    # choice behaves as on, with the URL parameter still carrying toggles.
    sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1440, "height": 900}, service_workers="block")
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        try:
            page.add_init_script(
                "Object.defineProperty(window, 'localStorage', {configurable: true,"
                " get() { throw new Error('storage blocked'); }});"
            )
            page.goto(site + "/?theme=padiem-glass", wait_until="domcontentloaded")
            page.wait_for_function("window.__padiemGlassShell && document.getElementById('glassBgMotionToggle')", timeout=10000)
            assert page.evaluate("() => document.documentElement.getAttribute('data-glass-bg-motion')") == "on"
            assert page.evaluate("() => window.__padiemTheme.getGlassBgMotion()") is True
            page.locator("#settingsButton").evaluate("(b)=>b.click()")
            toggle = page.locator("#glassBgMotionToggle")
            toggle.wait_for(state="visible", timeout=6000)
            toggle.click()
            assert page.evaluate("() => document.documentElement.getAttribute('data-glass-bg-motion')") == "off"
            assert "bgmotion=off" in page.url, page.url
            assert not any("storage blocked" in message for message in errors), errors
        finally:
            browser.close()


def test_url_bgmotion_on_beats_stored_off(site):
    # ⑦: an explicit bgmotion=on beats a stored off, and reading it does
    # not overwrite the stored choice.
    sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1440, "height": 900}, service_workers="block")
        try:
            page.add_init_script(
                "try { localStorage.setItem('padiem.glass.bgMotion', 'off'); } catch (e) {}"
            )
            page.goto(site + "/?theme=padiem-glass&bgmotion=on", wait_until="domcontentloaded")
            page.wait_for_function("window.__padiemGlassShell && document.getElementById('glassBgMotionToggle')", timeout=10000)
            assert page.evaluate("() => document.documentElement.getAttribute('data-glass-bg-motion')") == "on"
            assert page.evaluate("() => window.__padiemTheme.getGlassBgMotion()") is True
            assert page.evaluate("() => localStorage.getItem('padiem.glass.bgMotion')") == "off"
        finally:
            browser.close()

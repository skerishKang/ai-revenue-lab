"""#9565 (owner decision 2026-12-10): text shows in the fallback font until the web font arrives.

The SUIT and SUITE stylesheets on jsDelivr declare their faces without font-display, so the browser
hid every piece of text until a ~0.5MB font file had downloaded. Chat now declares the two faces
itself with font-display: swap. What matters is what the browser does, so the tests run the real
first screen in Chromium with every third-party file held back (the font files and the Manrope
stylesheet never arrive) and read the result:

- the browser's own face list has exactly one face per SUIT/SUITE family and it is swap
  (a second face with the same descriptors, for example one from a third-party stylesheet linked
  again, keeps the hiding behaviour even when a swap face exists);
- the first screen paints about as soon as when every third-party file is refused outright (the
  first contentful paint time of the two loads is compared). A third-party stylesheet that holds the
  first paint back (the Manrope @import did) adds seconds.

The third-party stylesheets are answered with their real content, so a stylesheet that brings the
non-swap faces back is caught here. The test ends by itself: the selector wait has a 10s timeout and
the paint waits are capped at 7s.
"""
from __future__ import annotations

import json
import threading
from http.server import SimpleHTTPRequestHandler

import pytest

from _support import boot_requests_9565_source as shipped

# What the jsDelivr stylesheets really contain (no font-display descriptor).
THIRD_PARTY_SUIT = (
    "@font-face {\n\tfont-family: 'SUIT Variable';\n\tfont-weight: 100 900;\n"
    "\tsrc: url('./SUIT-Variable.woff2') format('woff2-variations');\n}\n"
)
THIRD_PARTY_SUITE = (
    "@font-face {\n\tfont-family: 'SUITE Variable';\n\tfont-weight: 300 900;\n"
    "\tsrc: url('./SUITE-Variable.woff2') format('woff2-variations');\n}\n"
)
FAMILIES = ("SUIT Variable", "SUITE Variable")

# Records the time of the first contentful paint, from the start of the document.
FIRST_PAINT_PROBE = """
(() => {
  window.__firstPaintAt = null;
  new PerformanceObserver((list) => {
    for (const entry of list.getEntries()) {
      if (entry.name === 'first-contentful-paint') window.__firstPaintAt = entry.startTime;
    }
  }).observe({ type: 'paint', buffered: true });
})();
"""


class _Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(shipped.static_dir()), **kwargs)

    def log_message(self, *args) -> None:
        pass

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path.startswith("/api/") or path == "/health":
            raw = json.dumps({"ok": True}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        super().do_GET()


def _third_party_css(route) -> None:
    url = route.request.url
    body = THIRD_PARTY_SUITE if "SUITE" in url else THIRD_PARTY_SUIT if "SUIT" in url else ""
    route.fulfill(status=200, content_type="text/css", body=body)


def _open_first_screen(browser, port: int, third_party: str, held: list, timeout_error):
    """Open the first screen. third_party is 'held' (never arrives) or 'refused' (fails at once).

    Returns the page and the time of its first contentful paint (None if it never painted).
    """
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    page.bring_to_front()
    page.add_init_script(FIRST_PAINT_PROBE)
    page.route("https://cdn.jsdelivr.net/**/*.css", _third_party_css)
    if third_party == "held":
        # Nothing third-party arrives: neither the font files nor the Manrope stylesheet.
        page.route("https://cdn.jsdelivr.net/**/*.woff2", lambda route: held.append(route))
        page.route("https://fonts.googleapis.com/**", lambda route: held.append(route))
    else:
        page.route("https://cdn.jsdelivr.net/**/*.woff2", lambda route: route.abort())
        page.route("https://fonts.googleapis.com/**", lambda route: route.abort())
    # Held files keep the load event (and a blocking stylesheet keeps DOMContentLoaded)
    # from firing, so the page is judged by what is on screen, not by those events.
    page.goto(f"http://127.0.0.1:{port}/index.html", wait_until="commit", timeout=30000)
    try:
        page.wait_for_function("() => window.__firstPaintAt !== null", polling=50, timeout=7000)
    except timeout_error:
        return page, None
    return page, page.evaluate("() => window.__firstPaintAt")


@pytest.fixture()
def first_screens():
    """(page with every third-party file held back, its first paint time, the first paint time of
    the same load with every third-party file refused outright)."""
    # Only the browser jobs have Playwright; every other job skips these.
    playwright = pytest.importorskip("playwright.sync_api")
    httpd = shipped.bind_local_server(_Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    held: list = []
    with playwright.sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            port = httpd.server_address[1]
            refused_page, refused_at = _open_first_screen(browser, port, "refused", held, playwright.TimeoutError)
            # A page behind another one in the same browser is not painted; keep one page at a time.
            refused_page.close()
            held_page, held_at = _open_first_screen(browser, port, "held", held, playwright.TimeoutError)
            yield held_page, held_at, refused_at
        finally:
            for route in held:
                route.abort()
            browser.close()
            httpd.shutdown()


def test_each_suit_family_has_one_face_and_it_swaps(first_screens) -> None:
    held_page, _held_at, _refused_at = first_screens
    faces = held_page.evaluate(
        "() => [...document.fonts].map((face) => ({ family: face.family, display: face.display }))")
    for family in FAMILIES:
        own = [face for face in faces if face["family"].strip("'\"") == family]
        assert [face["display"] for face in own] == ["swap"], f"{family}: {own}"


def test_first_paint_does_not_wait_for_any_third_party_file(first_screens) -> None:
    """Held back, the first screen paints about when it paints with the files refused outright.

    Both loads run on the same machine and server, so a slow machine slows both alike; a third-party
    stylesheet that holds the first paint (the Manrope @import did) adds seconds on top. The text
    itself is covered by the face test above: a face that is not swap hides it, and paint timing
    cannot tell hidden text from other content.
    """
    _held_page, held_at, refused_at = first_screens
    if refused_at is None:
        pytest.skip("the browser reported no first paint for the control load, nothing to compare with")
    assert held_at is not None, "the first screen never paints while third-party files are pending"
    assert held_at - refused_at < 2000, (
        f"the first paint waited {held_at - refused_at:.0f}ms longer for pending third-party files "
        f"({held_at:.0f}ms against {refused_at:.0f}ms)")

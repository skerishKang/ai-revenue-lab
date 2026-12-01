"""#8863: streaming cancellation remains legible against each theme's composer."""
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
        return [int(value[i:i+2], 16) for i in (1, 3, 5)], 1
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
        c = [v / 12.92 if v <= .04045 else ((v + .055) / 1.055)**2.4 for v in c]
        return sum(a * b for a, b in zip(c, (.2126, .7152, .0722)))
    a, b = sorted((luminance(fg), luminance(bg)), reverse=True)
    return (a+.05) / (b+.05)


@pytest.mark.parametrize("width", (390, 1440))
@pytest.mark.parametrize("theme", THEMES)
def test_stream_cancel_meets_text_contrast_without_new_copy(site, width, theme):
    sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width":width,"height":800})
        try:
            page.goto(site+"/?theme="+theme, wait_until="domcontentloaded")
            # The local test only paints the existing control while no API or
            # real model generation is running.
            button = page.locator("#cancelStreamButton")
            button.evaluate("(b)=>{b.hidden=false;b.disabled=false}")
            info = button.evaluate("""(b) => {
              const body=getComputedStyle(document.body);
              const style=getComputedStyle(b);
              const backdrop=getComputedStyle(b.parentElement);
              return {fg:style.color,bg:style.backgroundColor,
                parent:backdrop.backgroundColor,body:body.backgroundColor,
                rootBg:getComputedStyle(document.documentElement).getPropertyValue('--bg').trim(),
                height:b.getBoundingClientRect().height,
                copy:b.textContent,theme:document.documentElement.dataset.theme};
            }""")
            assert info["theme"] == theme
            base = info["body"] if _rgb(info["body"])[1] > 0 else info["rootBg"]
            back = _composite(info["parent"], base)
            canvas = "rgb("+",".join(str(x) for x in back)+")"
            bg = _composite(info["bg"], canvas)
            fg, _ = _rgb(info["fg"])
            assert _contrast(fg, bg) >= 4.5, (theme, width, info, _contrast(fg,bg))
        finally:
            browser.close()

"""#8885: public legal/help pages should retain the selected theme and distinct routes."""
from __future__ import annotations

import re
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "static"


@pytest.fixture(scope="module")
def public_site():
    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(STATIC), **kwargs)

        def log_message(self, *args):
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
    if value.startswith("color(srgb "):
        nums = [float(num) for num in re.findall(r"[\d.]+", value[11:])[:3]]
        assert len(nums) == 3, value
        return nums
    nums = [float(num) for num in re.findall(r"[\d.]+", value)[:3]]
    assert len(nums) == 3, value
    return [v / 255 for v in nums]


def _contrast(a, b):
    def luminance(css):
        linear = [c / 12.92 if c <= .04045 else ((c + .055) / 1.055) ** 2.4
                  for c in _rgb(css)]
        return sum(x * k for x, k in zip(linear, (.2126, .7152, .0722)))
    x, y = sorted((luminance(a), luminance(b)), reverse=True)
    return (x + .05) / (y + .05)


@pytest.mark.parametrize("filename,expected", (
    ("terms.html", "이용약관"),
    ("privacy.html", "개인정보처리방침"),
    ("help.html", "이렇게 말해 보세요"),
))
@pytest.mark.parametrize("width", (390, 1440))
def test_public_documents_apply_theme_without_changing_copy(public_site, filename, expected, width, tmp_path):
    sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": width, "height": 900}, reduced_motion="reduce")
            painted = {}
            for theme in ("light", "dark", "cinematic", "padiem-home", "padiem-glass"):
                page.goto(f"{public_site}/{filename}?theme={theme}", wait_until="load")
                heading = page.locator("h1").first
                assert expected in heading.inner_text()
                props = page.evaluate("""() => {
                    const heading = document.querySelector('h1');
                    const body = document.body;
                    return {
                        theme: document.documentElement.getAttribute('data-theme'),
                        bg: getComputedStyle(body).backgroundColor,
                        ink: getComputedStyle(body).color,
                        heading: getComputedStyle(heading).color,
                        probeInk: getComputedStyle(document.querySelector('.chat-help-toc a, .legal-back')).color,
                        probeBg: getComputedStyle(document.querySelector('.chat-help-toc') || body).backgroundColor,
                        width: document.documentElement.scrollWidth,
                        scheme: document.querySelector('meta[name="color-scheme"]')?.content || '',
                        links: [...document.querySelectorAll('a[href]')]
                            .filter(a => a.getAttribute('href')?.includes('privacy.html')
                                      || a.getAttribute('href')?.includes('terms.html'))
                            .map(a => a.href),
                    };
                }""")
                assert props["theme"] == theme
                assert _contrast(props["ink"], props["bg"]) >= 4.5, (filename, theme, props)
                assert _contrast(props["heading"], props["bg"]) >= 4.5, (filename, theme, props)
                assert _contrast(props["probeInk"], props["probeBg"]) >= 4.5, (filename, theme, props)
                assert props["width"] <= width, (filename, width, theme, props)
                if theme in ("dark", "cinematic"):
                    assert props["scheme"] == "dark"
                assert all(f"theme={theme}" in href for href in props["links"])
                painted[theme] = props["bg"]
                if width == 390 and theme in ("light", "dark", "padiem-glass"):
                    page.screenshot(path=tmp_path / f"{filename}-{width}-{theme}.png")
            assert painted["light"] != painted["dark"]
            assert painted["light"] != painted["padiem-glass"]
            assert painted["dark"] != painted["cinematic"]
        finally:
            browser.close()


def test_same_origin_referrer_keeps_theme_on_direct_document_navigation(public_site):
    sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 390, "height": 900})
            page.goto(f"{public_site}/terms.html?theme=dark", wait_until="load")
            page.evaluate("(href) => { location.href = href; }", f"{public_site}/privacy.html")
            page.wait_for_url(f"{public_site}/privacy.html")
            assert page.locator("h1").first.inner_text() == "개인정보처리방침"
            assert page.locator("html").get_attribute("data-theme") == "dark"
        finally:
            browser.close()

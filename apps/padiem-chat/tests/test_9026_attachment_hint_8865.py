"""#8865: format help should not cover the composer once files are attached."""
from __future__ import annotations

import json
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "static"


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
        yield f"http://127.0.0.1:{server.server_port}/"
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


@pytest.mark.parametrize("width", (390, 1440))
@pytest.mark.parametrize("theme", ("light", "dark", "cinematic", "padiem-home", "padiem-glass"))
def test_attachment_format_hint_is_muted_while_files_are_selected(site, width, theme):
    sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": 844})
        try:
            def route_request(route):
                url = route.request.url
                if "/api/auth/status" in url:
                    route.fulfill(json={"ready": True, "authenticated": True, "history_ready": True,
                                         "user": {"name": "Fixture", "email": "fixture@example.invalid",
                                                  "tier": "plus"},
                                         "model_requires_session": False})
                elif "/health" in url:
                    route.fulfill(json={"status": "ok", "app": "padiem-chat", "runtime": "fixture"})
                elif any(part in url for part in (
                        "/api/conversations", "/api/projects", "/api/connectors", "/api/claw/runs")):
                    route.fulfill(json={"items": []})
                else:
                    route.continue_()

            page.route("**/*", route_request)
            page.goto(site+"?theme="+theme, wait_until="domcontentloaded")
            button = page.locator("#attachmentButton")
            button.wait_for(state="visible", timeout=15000)
            name = button.get_attribute("aria-label")
            assert name and button.get_attribute("data-padiem-tooltip")
            button.focus()
            page.wait_for_function("""() => {
              const el=document.getElementById('padiem-shared-tooltip');
              return el && el.dataset.padiemTooltipState === 'visible';
            }""", timeout=10000)
            files = [
                {"name": "first.txt", "mimeType": "text/plain", "buffer": b"first"},
                {"name": "second.txt", "mimeType": "text/plain", "buffer": b"second"},
            ]
            page.locator("#attachmentFileInput").set_input_files(files)
            page.locator(".attachment-chip").nth(1).wait_for(state="visible", timeout=15000)
            assert button.get_attribute("data-padiem-tooltip-muted") == "true"
            page.evaluate("document.getElementById('attachmentButton').blur()")
            button.focus()
            page.wait_for_timeout(240)
            assert page.locator("#padiem-shared-tooltip").get_attribute("data-padiem-tooltip-state") == "hidden"
            assert button.get_attribute("aria-label") == name
            # On removing the last file, the format hint is available again.
            for _ in range(2):
                page.locator(".attachment-remove").first.click()
            assert page.locator(".attachment-chip").count() == 0
            assert button.get_attribute("data-padiem-tooltip-muted") is None
            page.evaluate("document.getElementById('attachmentButton').blur()")
            button.focus()
            page.wait_for_function("""() => document.getElementById('padiem-shared-tooltip')
              ?.dataset.padiemTooltipState === 'visible'""", timeout=10000)
        finally:
            browser.close()

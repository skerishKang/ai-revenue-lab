"""Static-browser fixtures for the #9407 layout contracts.

This support module is not named as a test: importing it must not add a
test-to-test import edge to the structure ratchet.
"""
from __future__ import annotations

import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[2] / "static"
AUTH = {
    "ready": True,
    "authenticated": True,
    "history_ready": True,
    "user": {"email": "fixture@example.invalid", "name": "Fixture", "picture": ""},
}


class StaticHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC), **kwargs)

    def log_message(self, *_args):
        return


@pytest.fixture(scope="module")
def calendar_site():
    with ThreadingHTTPServer(("127.0.0.1", 0), StaticHandler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_address[1]}/index.html"
        finally:
            server.shutdown()
            thread.join(timeout=5)


@pytest.fixture(scope="module")
def calendar_browser():
    sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            yield browser
        finally:
            browser.close()

"""#261223: the external AI connection screen shows the recommended address.

Headless browser checks at 1440 and 390: the address comes from the server's
settings response when the deployment names it, the browser origin's /api/mcp
stays the fallback, the copy button copies the address actually shown, and
nothing overflows the screen.
"""
from __future__ import annotations

import json
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import pytest

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import sync_playwright  # noqa: E402

STATIC = Path(__file__).resolve().parents[1] / "static"
RECOMMENDED = "https://mcp.padiem.net/api/mcp"
AUTH = {"ready": True, "authenticated": True, "history_ready": True,
        "user": {"email": "member@example.invalid", "name": "Member"}}
PAIRING = {"link_id": "pclink_fixture", "mesh_node_id": "mesh_fixture",
           "label": "QA PC", "state": "active", "online": True}


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC), **kwargs)

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def site():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as pw:
        b = pw.chromium.launch(headless=True)
        try:
            yield b
        finally:
            b.close()


def _mock_api(page, *, recommended: bool) -> None:
    def answer(route):
        path = urlsplit(route.request.url).path
        if path == "/api/auth/status":
            body = AUTH
        elif path == "/api/pc/pairings":
            body = {"ok": True, "links": [PAIRING], "codes": []}
        elif path == "/api/account/mcp/tokens":
            body = {"ok": True, "tokens": []}
            if recommended:
                body["recommended_endpoint"] = RECOMMENDED
        elif path == "/api/account/mcp/approvals":
            body = {"ok": True, "approvals": []}
        elif path == "/api/account/mcp/oauth/clients":
            body = {"ok": True, "clients": []}
        else:
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"ok": True}))
            return
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))

    page.route("**/api/**", answer)


def _open_ai_settings(page, site: str, width: int) -> None:
    page.goto(site + "/index.html", wait_until="domcontentloaded")
    page.locator(".sidebar-account[data-account-state='signed_in']").wait_for(timeout=12000)
    if width == 390:
        page.locator("#mobileMenu").click(timeout=8000)
    page.locator("#accountProfileButton").click(timeout=8000)
    page.locator("#settingsButton").click(timeout=8000)
    page.locator("#settingsAdvancedOpen").click(timeout=8000)
    page.locator('[data-advanced-menu="ai"]').click(timeout=8000)
    page.locator("#mcpGatewayEndpoint").wait_for(state="visible", timeout=12000)


@pytest.mark.parametrize("width", (1440, 390))
@pytest.mark.parametrize("lang", ("ko", "en"))
@pytest.mark.parametrize("recommended", (True, False))
def test_address_shown_and_copied_is_the_server_address_or_the_current_origin(
    browser, site, width, lang, recommended,
):
    page = browser.new_page(viewport={"width": width, "height": 844}, reduced_motion="reduce")
    page.add_init_script("""
      Object.defineProperty(navigator, "clipboard", {
        configurable: true,
        value: { writeText: async (text) => { (window.__copied ||= []).push(String(text)); } },
      });
    """)
    _mock_api(page, recommended=recommended)
    try:
        _open_ai_settings(page, site, width)
        if lang == "en":
            page.evaluate("() => window.__padiemLocale.apply('en', false)")
        endpoint = page.locator("#mcpGatewayEndpoint")
        expected = RECOMMENDED if recommended else site + "/api/mcp"
        page.wait_for_function(
            "(expected) => document.querySelector('#mcpGatewayEndpoint')?.value === expected",
            arg=expected, timeout=8000,
        )
        assert endpoint.input_value() == expected
        copy = page.locator("#mcpGatewayEndpointCopy")
        copy.wait_for(state="visible", timeout=8000)
        expected_label = "Copy URL" if lang == "en" else "주소 복사"
        assert copy.inner_text().strip() == expected_label
        copy.click()
        page.wait_for_function("() => (window.__copied || []).length === 1", timeout=4000)
        assert page.evaluate("() => window.__copied") == [expected]
        measured = page.evaluate("""() => {
          const input = document.querySelector('#mcpGatewayEndpoint');
          const button = document.querySelector('#mcpGatewayEndpointCopy');
          const box = (el) => el.getBoundingClientRect();
          return {
            vw: window.innerWidth,
            scrollWidth: document.documentElement.scrollWidth,
            inputLeft: box(input).left, inputRight: box(input).right,
            buttonLeft: box(button).left, buttonRight: box(button).right,
            inputScrollWidth: input.scrollWidth, inputClientWidth: input.clientWidth,
          };
        }""")
        assert measured["scrollWidth"] <= measured["vw"], measured
        assert measured["inputLeft"] >= -0.5 and measured["inputRight"] <= measured["vw"] + 0.5, measured
        assert measured["buttonLeft"] >= -0.5 and measured["buttonRight"] <= measured["vw"] + 0.5, measured
        assert measured["inputScrollWidth"] <= measured["inputClientWidth"] + 1, measured
    finally:
        page.close()

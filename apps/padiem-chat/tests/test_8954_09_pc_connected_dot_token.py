"""#8954-9: verified PC-connected status bullet uses the composer's success token."""
from __future__ import annotations

import json
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from _support.claw_static import sheet
from css_rules import parse_rules

STATIC = Path(__file__).resolve().parents[1] / "static"
THEMES = ("light", "dark", "cinematic", "padiem-glass", "padiem-home")
SIGNED_IN = {"ready": True, "authenticated": True, "history_ready": True,
             "user": {"email": "member@example.invalid", "name": "Member"}}
CONNECTED = {"ok": True, "links": [{"link_id": "pc-test", "state": "active",
                                    "online": True, "connection_state": "ready",
                                    "label": "Test PC"}], "codes": []}
DISCONNECTED = {"ok": True, "links": [], "codes": []}


def test_existing_css_rule_count_and_connected_composer_token():
    # No new rule in an existing sheet: test_structure_ratchet owns the
    # actual main-vs-head rule-count comparison (33 must remain 33).
    assert "pcConnectedMark" not in sheet("pc-connect-flow.css")
    assert "::first-letter" not in sheet("pc-connect-flow.css")
    assert "!important" not in sheet("pc-connect-flow.css")
    composer = parse_rules(sheet("claw-composer-connection-status.css"))
    values = [r.declarations["background"] for r in composer
              if '.composer-pc-status[data-state="connected"] .composer-pc-status-dot'
              in r.selectors and "background" in r.declarations]
    assert values == ["var(--success)"]


def test_the_starter_word_and_colour_come_from_the_one_display_table():
    source = sheet("pc-connect-flow.js")
    assert "window.PadiemPcConnectionDisplay" in source
    assert "api.of(shown)" in source
    assert "line.textContent = display ? display.label : fallback;" in source
    assert "line.style.color = display.color;" in source
    assert "chip.dataset.pcConnect = currentState;" in source


@pytest.fixture(scope="module")
def site():
    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(STATIC), **kwargs)
        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 9434), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/index.html"
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


@pytest.fixture(scope="module")
def browser():
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as pw:
        instance = pw.chromium.launch(headless=True)
        try:
            yield instance
        finally:
            instance.close()


@pytest.mark.parametrize("width", (390, 1440))
@pytest.mark.parametrize("theme", THEMES)
def test_connected_dot_color_and_unconnected_fallback(browser, site, width, theme):
    page = browser.new_page(viewport={"width": width, "height": 844},
                            reduced_motion="reduce")
    mocked = {"pairings": CONNECTED}
    page.route("**/api/auth/status", lambda r: r.fulfill(
        status=200, content_type="application/json", body=json.dumps(SIGNED_IN)))
    page.route("**/api/pc/pairings", lambda r: r.fulfill(
        status=200, content_type="application/json", body=json.dumps(mocked["pairings"])))
    try:
        page.goto(f"{site}?theme={theme}", wait_until="domcontentloaded")
        page.wait_for_function("""() => window.PadiemPcConnectFlow?.current?.().state === 'ready'
            && document.querySelector('#pcConnectStarter [data-pc-connect-state]')
              ?.textContent.trim() === '연결됨'""",
                               timeout=12000)
        page.evaluate("async () => await window.PadiemPcConnectFlow.refresh()")
        page.wait_for_function("""() =>
            document.querySelector('#composerPcStatus')?.dataset.state === 'ready'""",
                               timeout=12000)
        result = page.evaluate("""() => {
            const label = document.querySelector('#pcConnectStarter [data-pc-connect-state]');
            const composer = document.querySelector('#composerPcStatus .composer-pc-status-dot');
            return {text: label.textContent.trim(),
                labelColor: getComputedStyle(label).color,
                composerColor: getComputedStyle(composer).backgroundColor};
        }""")
        assert result["text"] == "연결됨", (theme, width, result)
        assert result["labelColor"] == result["composerColor"], (theme, width, result)

        mocked["pairings"] = DISCONNECTED
        page.evaluate("async () => await window.PadiemPcConnectFlow.refresh()")
        page.wait_for_function("""() => window.PadiemPcConnectFlow.current().state === 'none'
            && document.querySelector('#pcConnectStarter [data-pc-connect-state]')
              ?.textContent.trim() === '연결 안 됨'""",
                               timeout=12000)
        neutral = page.evaluate("""() => ({
            text: document.querySelector('#pcConnectStarter [data-pc-connect-state]').textContent.trim()
        })""")
        assert neutral["text"] == "연결 안 됨", (theme, width, neutral)
    finally:
        page.close()

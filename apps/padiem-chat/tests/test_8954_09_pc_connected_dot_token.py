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
                                    "online": True, "label": "Test PC"}], "codes": []}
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


def test_card_mark_is_only_ever_painted_for_confirmed_online_pc():
    source = sheet("pc-connect-flow.js")
    assert 'if (shown === "connected" && statusText.startsWith("●"))' in source
    assert 'mark.style.color = "var(--success)";' in source
    assert 'line.replaceChildren(mark, words);' in source
    assert 'line.textContent = statusText;' in source
    assert 'chip.dataset.pcConnect = "connected";' in source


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
        page.wait_for_function("""() => window.PadiemPcConnectFlow?.current?.().state === 'connected'
            && !!document.querySelector('#pcConnectStarter [data-pc-connected-mark]')""",
                               timeout=12000)
        # The shared directory can publish an older transient state during boot.
        # Refresh the mocked pairing GET so both actual surfaces show connected.
        page.evaluate("async () => await window.PadiemPcConnectFlow.refresh()")
        page.wait_for_function("""() =>
            document.querySelector('#composerPcStatus')?.dataset.state === 'connected'""",
                               timeout=12000)
        result = page.evaluate("""() => {
            const label = document.querySelector('#pcConnectStarter [data-pc-connect-state]');
            const dot = label.querySelector('[data-pc-connected-mark]');
            const composer = document.querySelector('#composerPcStatus .composer-pc-status-dot');
            return {text: label.textContent, mark: dot?.textContent,
                markColor: getComputedStyle(dot).color,
                composerColor: getComputedStyle(composer).backgroundColor,
                labelColor: getComputedStyle(label).color,
                word: dot?.nextSibling?.textContent};
        }""")
        assert result["mark"] == "●", (theme, width, result)
        assert result["text"] == "●" + result["word"], (theme, width, result)
        assert result["markColor"] == result["composerColor"], (theme, width, result)
        assert result["markColor"] != result["labelColor"], (theme, width, result)

        mocked["pairings"] = DISCONNECTED
        page.evaluate("async () => await window.PadiemPcConnectFlow.refresh()")
        page.wait_for_function("""() => window.PadiemPcConnectFlow.current().state === 'disconnected'
            && !document.querySelector('#pcConnectStarter [data-pc-connected-mark]')""",
                               timeout=12000)
        neutral = page.evaluate("""() => ({
            text: document.querySelector('#pcConnectStarter [data-pc-connect-state]').textContent,
            markCount: document.querySelectorAll('#pcConnectStarter [data-pc-connected-mark]').length
        })""")
        assert neutral["markCount"] == 0
        assert neutral["text"].startswith("○"), (theme, width, neutral)
    finally:
        page.close()

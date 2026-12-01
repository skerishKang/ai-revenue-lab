"""#8873 release_386: synthetic connector states, 10 s deadline, and safe confirmation.
Fictional account and PC only. Every API call is intercepted; no writes are issued.
Optional PNG captures go outside the public repo via PADIEM_8873_EVIDENCE_DIR.
"""
import json
import os
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import pytest

STATIC = Path(__file__).resolve().parents[1] / "static"
AUTH = {"ready": True, "authenticated": True, "history_ready": True,
        "user": {"email": "fixture@example.invalid", "name": "Fixture"}}
LINK = {"link_id": "fixture_8873", "mesh_node_id": "fake_device",
        "label": "QA PC", "state": "active", "online": True}
STATUS = {"static_support_vs_workspace_state_separated": True,
          "send_write_authorized": False,
          "connectors": [
              {"connector_id": "connector:google:drive@1", "read_availability": "complete",
               "workspace_state": "connected"},
              {"connector_id": "connector:google:gmail@1", "read_availability": "complete",
               "workspace_state": "not_connected"},
              {"connector_id": "connector:google:calendar@1", "read_availability": "complete",
               "workspace_state": "not_connected"},
              {"connector_id": "connector:telegram:bot@1", "read_availability": "deferred",
               "workspace_state": "unverified",
               "workspace_reason": "no_trusted_b62_workspace_state_projection"},
              {"connector_id": "connector:slack:workspace@1", "read_availability": "deferred",
               "workspace_state": "unverified",
               "workspace_reason": "no_trusted_b62_workspace_state_projection"},
          ]}
THEMES = ("light", "dark", "cinematic", "padiem-glass", "padiem-home")


@pytest.fixture(scope="module")
def site():
    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(STATIC), **kwargs)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/index.html"
    finally:
        server.shutdown()
        worker.join(timeout=5)
        server.server_close()


@pytest.fixture(scope="module")
def browser():
    pw = pytest.importorskip("playwright.sync_api")
    with pw.sync_playwright() as instance:
        b = instance.chromium.launch(headless=True)
        try:
            yield b
        finally:
            b.close()


def page_for(browser, site, width, theme, *, with_pc=True):
    page = browser.new_page(viewport={"width": width, "height": 844},
                            reduced_motion="reduce")
    requests = []
    dialogs = []
    page.on("dialog", lambda dialog: (dialogs.append(dialog.type), dialog.dismiss()))

    def route(reply):
        path = urlsplit(reply.request.url).path
        method = reply.request.method
        if "/api/" in path:
            requests.append((method, path))
        status = STATUS if with_pc else {
            **STATUS,
            "connectors": [
                {**row, "workspace_state": "not_connected"}
                if row["connector_id"] == "connector:google:drive@1"
                else row
                for row in STATUS["connectors"]
            ],
        }
        known = {"/api/auth/status": AUTH,
                 "/api/pc/pairings": {
                     "ok": True, "links": [LINK] if with_pc else [], "codes": [],
                 },
                 "/api/connectors/status": status}
        success = method == "GET" and path in known
        reply.fulfill(status=200 if success else 404,
                      content_type="application/json",
                      body=json.dumps(known.get(path, {"ok": False})))

    page.route("**/api/**", route)
    page.goto(f"{site}?theme={theme}", wait_until="domcontentloaded")
    page.locator(".sidebar-account[data-account-state='signed_in']").wait_for(timeout=12000)
    return page, requests, dialogs


def capture(page, state, width, theme):
    root = os.getenv("PADIEM_8873_EVIDENCE_DIR")
    if root:
        target = Path(root)
        target.mkdir(parents=True, exist_ok=True)
        page.evaluate("async () => await document.fonts.ready")
        page.screenshot(path=str(target / f"연결-{state}-{width}-{theme}.png"),
                        animations="disabled")


@pytest.mark.parametrize("width", (390, 1440))
@pytest.mark.parametrize("theme", THEMES)
def test_connected_unconnected_and_unverified_settle(browser, site, width, theme):
    page, requests, dialogs = page_for(browser, site, width, theme)
    try:
        page.evaluate("document.getElementById('connectorsNavButton').click()")
        page.locator("#connectorsView").wait_for(state="visible")
        page.wait_for_function("""() => {
          const cards=[...document.querySelectorAll('#connectorsGrid [data-connector-id]')];
          return cards.length===5 && cards.every(c=>!['loading','connecting','preparing'].includes(c.dataset.connectorStatus));
        }""", timeout=12000)
        states = page.evaluate("""() => Object.fromEntries(
          [...document.querySelectorAll('#connectorsGrid [data-connector-id]')]
          .map(c=>[c.dataset.connector,c.dataset.connectorStatus]))""")
        assert states == {"google-drive": "connected", "gmail": "not_connected",
                          "telegram": "unverified", "slack": "unverified",
                          "google-calendar": "not_connected"}
        assert not page.locator("#connectorsLoading").is_visible()
        capture(page, "연결됨", width, theme)
        assert not dialogs and all(method == "GET" for method, _ in requests)
        if theme in ("light", "padiem-glass"):
            page.evaluate("""() => document.querySelector(
              '#pcPairingSection .pc-pairing-menu-revoke')?.click()""")
            page.locator("#confirmDialog[open]").wait_for(state="visible", timeout=8000)
            capture(page, "연결삭제확인", width, theme)
            assert not dialogs and all(method == "GET" for method, _ in requests)
    finally:
        page.close()


@pytest.mark.parametrize("width", (390, 1440))
@pytest.mark.parametrize("theme", ("light", "padiem-glass"))
def test_initially_unconnected_cards_are_not_loading(browser, site, width, theme):
    page, requests, dialogs = page_for(
        browser, site, width, theme, with_pc=False,
    )
    try:
        page.evaluate("document.getElementById('connectorsNavButton').click()")
        page.wait_for_function("""() => {
          const cards=[...document.querySelectorAll('#connectorsGrid [data-connector-id]')];
          return cards.length===5 && cards.every(c=>c.dataset.connectorStatus!=='loading');
        }""", timeout=12000)
        states = page.evaluate("""() => Object.fromEntries(
          [...document.querySelectorAll('#connectorsGrid [data-connector-id]')]
          .map(c=>[c.dataset.connector,c.dataset.connectorStatus]))""")
        assert states["google-drive"] == "not_connected", states
        assert states["gmail"] == "not_connected", states
        capture(page, "연결전", width, theme)
        assert not dialogs and all(method == "GET" for method, _ in requests)
    finally:
        page.close()


def test_hanging_status_finishes_at_deadline(browser, site):
    page, requests, dialogs = page_for(browser, site, 390, "light")
    try:
        page.evaluate("""() => {
          // Transport is frozen: replace the namespace, not its readonly method.
          window.PadiemChatTransport = Object.freeze({
            ...window.PadiemChatTransport,
            fetchStatusWithRetry: () => new Promise(() => {})
          });
          document.getElementById('connectorsNavButton').click();
        }""")
        try:
            page.wait_for_function("""() => {
              const cards=[...document.querySelectorAll('#connectorsGrid [data-connector-id]')];
              return cards.length===5 && cards.every(c=>c.dataset.connectorStatus==='unavailable');
            }""", timeout=13000)
        except Exception:
            diagnostic = page.evaluate("""() => ({
              state: document.querySelector('#connectorsView')?.hidden,
              loading: document.querySelector('#connectorsLoading')?.hidden,
              retry: document.querySelector('#connectorsRetry')?.hidden,
              statuses:[...document.querySelectorAll('#connectorsGrid [data-connector-id]')]
                .map(c=>[c.dataset.connector,c.dataset.connectorStatus]),
              cardCount: document.querySelectorAll('#connectorsGrid [data-connector-id]').length
            })""")
            print("CONNECTOR_DEADLINE_DIAGNOSTIC", diagnostic)
            raise
        assert page.locator("#connectorsRetry").is_visible()
        capture(page, "확인실패", 390, "light")
        assert not dialogs and all(method == "GET" for method, _ in requests)
    finally:
        page.close()

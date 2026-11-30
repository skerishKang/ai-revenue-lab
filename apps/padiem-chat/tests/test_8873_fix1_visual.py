"""#8873 follow-up: visual affordances only, with mocked GET-only browser routes."""
import json
import os
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import pytest

STATIC = Path(__file__).resolve().parents[1] / "static"
THEMES = ("light", "dark", "cinematic", "padiem-glass", "padiem-home")
AUTH = {"ready": True, "authenticated": True, "history_ready": True,
        "user": {"email": "fixture@example.invalid", "name": "Fixture"}}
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


@pytest.fixture(scope="module")
def site():
    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(STATIC), **kwargs)
        def log_message(self, *args):
            pass
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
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
    pw = pytest.importorskip("playwright.sync_api")
    with pw.sync_playwright() as instance:
        b = instance.chromium.launch(headless=True)
        try:
            yield b
        finally:
            b.close()


@pytest.mark.parametrize("width", (390, 1440))
@pytest.mark.parametrize("theme", THEMES)
def test_connectors_fix1_visual(browser, site, width, theme):
    page = browser.new_page(viewport={"width": width, "height": 844},
                            reduced_motion="reduce")
    methods = []
    dialogs = []
    page.on("dialog", lambda dialog: (dialogs.append(dialog.type), dialog.dismiss()))
    def route(reply):
        path = urlsplit(reply.request.url).path
        method = reply.request.method
        methods.append(method)
        known = {
            "/api/auth/status": AUTH,
            "/api/pc/pairings": {"ok": True, "links": [], "codes": []},
            "/api/connectors/status": STATUS,
        }
        ok = method == "GET" and path in known
        reply.fulfill(status=200 if ok else 404, content_type="application/json",
                      body=json.dumps(known.get(path, {"ok": False})))
    page.route("**/api/**", route)
    try:
        page.goto(f"{site}?theme={theme}", wait_until="domcontentloaded")
        page.locator(".sidebar-account[data-account-state='signed_in']").wait_for(timeout=12000)
        page.evaluate("document.getElementById('connectorsNavButton').click()")
        page.locator("#connectorsView").wait_for(state="visible")
        page.wait_for_function("""() => {
          const c=[...document.querySelectorAll('#connectorsGrid .connector-tile')];
          return c.length===7 && c.every(x=>!['loading','connecting','preparing'].includes(x.dataset.connectorStatus));
        }""", timeout=12000)
        visual = page.evaluate("""() => {
          const disconnected=document.querySelector('#connectorsGrid [data-connector="gmail"]');
          const unverified=document.querySelector('#connectorsGrid [data-connector="telegram"] .connector-tile-status');
          const nav=document.querySelector('#workspaceNav');
          const file=document.querySelector('#filesNavButton');
          const n=nav.getBoundingClientRect(), f=file.getBoundingClientRect();
          return {
            arrow:getComputedStyle(disconnected,'::after').content,
            dot:getComputedStyle(unverified,'::before').content,
            dotColor:getComputedStyle(unverified,'::before').color,
            navOverflow:getComputedStyle(nav).overflowY,
            fileVisible:f.bottom<=n.bottom+1 && f.top>=n.top-1,
          };
        }""")
        assert "›" in visual["arrow"], (theme, width, visual)
        assert "●" in visual["dot"], (theme, width, visual)
        if width == 1440:
            assert visual["navOverflow"] == "visible", (theme, visual)
            assert visual["fileVisible"], (theme, visual)
        target = os.environ.get("PADIEM_8873_FIX1_CAPTURES")
        if target:
            out=Path(target); out.mkdir(parents=True, exist_ok=True)
            page.evaluate("async () => await document.fonts.ready")
            page.screenshot(path=str(out/f"연결-연결전-점표시-{width}-{theme}.png"),
                            animations="disabled")
        # Keep the original localized sentence and tile click routing.
        page.evaluate("""() => {
          document.querySelector('#connectorsGrid [data-connector="gmail"]')
            .dataset.connectorStatus='unavailable';
        }""")
        page.wait_for_function("""() => {
          const card=document.querySelector('#connectorsGrid [data-connector="gmail"]');
          return card.dataset.connectorStatus==='unavailable' &&
            card.querySelector('.connector-tile-status').textContent.includes('다시 시도');
        }""", timeout=5000)
        retry=page.evaluate("""() => {
          const card=document.querySelector('#connectorsGrid [data-connector="gmail"]');
          const el=card.querySelector('.connector-tile-status');
          const a=getComputedStyle(el);
          const b=getComputedStyle(document.querySelector('#connectorsRetry'));
          return {
            sentence:el.textContent,
            bg:a.backgroundColor, shadow:a.boxShadow,
            radius:a.borderTopLeftRadius, headerRadius:b.borderTopLeftRadius,
            height:el.getBoundingClientRect().height
          };
        }""")
        assert "다시 시도" in retry["sentence"], retry
        assert retry["bg"] != "rgba(0, 0, 0, 0)", retry
        assert retry["shadow"] != "none", retry
        assert retry["radius"] == retry["headerRadius"], retry
        assert retry["height"] <= 20, retry
        if target:
            page.screenshot(path=str(out/f"연결-다시시도-{width}-{theme}.png"),
                            animations="disabled")
        page.locator('#connectorsGrid [data-connector="gmail"]').click()
        page.locator('#connectorDetail').wait_for(state="visible", timeout=5000)
        assert not dialogs
        assert all(method=="GET" for method in methods), methods
    finally:
        page.close()

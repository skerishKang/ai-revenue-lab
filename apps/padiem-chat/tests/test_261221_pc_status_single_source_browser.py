"""#10201 — every PC status surface reads the one pairing-list state.

At 390 px (headless Chromium) the four visible PC status surfaces are
checked against the same server answer:

  home card        #pcConnectStarter [data-pc-connect-state]
  app detail card  #connectorComputerCard #clawComputerLiveStatus
  Claw home card   #clawPcCardStatus
  composer chip    #composerPcStatus .composer-pc-status-label

Zero links -> all four say 연결 안 됨.
An online link -> all four say 연결됨.
A failed read -> all four say the fixed failure line, never stay at 확인 중…
"""
from __future__ import annotations

import http.server
import json
import re
import threading
from pathlib import Path

import pytest

try:  # pragma: no cover - environment dependent
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover - environment dependent
    sync_playwright = None

pytestmark = pytest.mark.skipif(
    sync_playwright is None, reason="playwright is not installed in this environment"
)

STATIC = Path(__file__).resolve().parents[1] / "static"
WIDTH = 390
HEIGHT = 844
SIGNED_IN = {
    "ok": True,
    "ready": True,
    "authenticated": True,
    "history_ready": True,
    "user": {"email": "member@example.invalid", "name": "Member"},
}
DIRECTORY_UNCONFIGURED = {
    "ok": True,
    "available": False,
    "reason": "device_directory_unconfigured",
    "scopeStatus": "not_configured",
    "brokerScope": "product_fallback",
}
ONLINE_LINK = {
    "link_id": "link." + "a" * 32,
    "state": "active",
    "online": True,
    "connection_state": "ready",
    "label": "테스트 PC",
    "mesh_node_id": "node//mesh-1",
}

SURFACES = {
    "home": "#pcConnectStarter [data-pc-connect-state]",
    "detail": "#connectorComputerCard #clawComputerLiveStatus",
    "claw_home": "#clawPcCardStatus",
    "composer": "#composerPcStatus .composer-pc-status-label",
}
EXPECTED = {
    "disconnected": {
        "home": "연결 안 됨",
        "detail": "연결 안 됨",
        "claw_home": "연결 안 됨",
        "composer": "연결 안 됨",
    },
    "connected": {
        "home": "연결됨",
        "detail": "연결됨",
        "claw_home": "연결됨",
        "composer": "연결됨",
    },
    "failed": {
        "home": "확인 실패 · 다시 시도",
        "detail": "확인 실패 · 다시 시도",
        "claw_home": "확인 실패 · 다시 시도",
        "composer": "확인 실패 · 다시 시도",
    },
}


class _Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC), **kwargs)

    def log_message(self, *_args):
        pass


class _Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128


@pytest.fixture(scope="module")
def site():
    with _Server(("127.0.0.1", 0), _Handler) as web:
        thread = threading.Thread(target=web.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{web.server_address[1]}/index.html"
        finally:
            web.shutdown()


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as pw:
        instance = pw.chromium.launch(headless=True)
        try:
            yield instance
        finally:
            instance.close()


def _open(page, site: str, pairings) -> None:
    page.set_viewport_size({"width": WIDTH, "height": HEIGHT})

    def generic(route):
        route.fulfill(status=200, content_type="application/json", body="{}")

    page.route(re.compile(r".*/api/.*$"), generic)
    page.route(re.compile(r".*/api/auth/status$"), lambda route: route.fulfill(
        status=200, content_type="application/json",
        body=json.dumps(SIGNED_IN, ensure_ascii=False)))
    page.route(re.compile(r".*/api/claw/local-access/devices$"), lambda route: route.fulfill(
        status=200, content_type="application/json",
        body=json.dumps(DIRECTORY_UNCONFIGURED, ensure_ascii=False)))
    if callable(pairings):
        page.route(re.compile(r".*/api/pc/pairings$"), pairings)
    else:
        page.route(re.compile(r".*/api/pc/pairings$"), lambda route: route.fulfill(
            status=200, content_type="application/json",
            body=json.dumps(pairings, ensure_ascii=False)))

    page.goto(site, wait_until="domcontentloaded")
    page.wait_for_function(
        "() => window.PadiemAuthGate?.authenticated?.() === true", timeout=15000)
    page.evaluate("""() => {
      const shell = document.querySelector('.app-shell');
      shell.setAttribute('data-state', 'claw');
      const ws = document.getElementById('clawWorkspace');
      if (ws) { ws.hidden = false; ws.setAttribute('data-view', 'general'); }
    }""")


def _texts(page) -> dict[str, str]:
    return page.evaluate("""(surfaces) => Object.fromEntries(
      Object.entries(surfaces).map(([key, selector]) => {
        const node = document.querySelector(selector);
        return [key, node ? node.textContent.trim() : null];
      })
    )""", SURFACES)


@pytest.mark.parametrize("scenario,pairings,shape", [
    ("disconnected", {"ok": True, "links": [], "codes": []}, EXPECTED["disconnected"]),
    ("connected", {"ok": True, "links": [ONLINE_LINK], "codes": []}, EXPECTED["connected"]),
    ("failed", "FAIL", EXPECTED["failed"]),
    ("failed_503", "FAIL503", EXPECTED["failed"]),
])
def test_all_four_pc_status_surfaces_share_the_one_pairing_state(
        browser, site, scenario, pairings, shape):
    page = browser.new_page(viewport={"width": WIDTH, "height": HEIGHT})
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    try:
        def pairings_route(route):
            if pairings in ("FAIL", "FAIL503"):
                route.fulfill(
                    status=503 if pairings == "FAIL503" else 500,
                    content_type="application/json",
                    body=json.dumps({"ok": False, "error": {"code": "internal_error"}}))
                return
            route.fulfill(
                status=200, content_type="application/json",
                body=json.dumps(pairings, ensure_ascii=False))

        _open(page, site, pairings_route)

        def settled() -> bool:
            values = _texts(page)
            return values == shape

        page.wait_for_function(
            """([surfaces, expected]) => {
              const current = {};
              for (const [key, selector] of Object.entries(surfaces)) {
                const node = document.querySelector(selector);
                current[key] = node ? node.textContent.trim() : null;
              }
              return Object.entries(expected).every(([key, want]) => current[key] === want);
            }""",
            arg=[SURFACES, shape], timeout=12000)
        values = _texts(page)
        assert values == shape, (scenario, values, _texts(page))
        assert all("확인 중" not in value for value in values.values()), values
        if scenario == "disconnected":
            assert page.locator("#composerPcStatus").get_attribute("data-state") == "none"
        if scenario == "connected":
            assert page.locator("#composerPcStatus").get_attribute("data-state") == "ready"
        if scenario == "failed":
            assert page.locator("#composerPcStatus").get_attribute("data-state") == "check_failed"
        assert not errors, errors
    finally:
        page.close()

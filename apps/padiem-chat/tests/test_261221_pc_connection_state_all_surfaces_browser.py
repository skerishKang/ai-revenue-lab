"""#10228 — every PC status surface shows the same server connection_state word.

The server's six verdicts (ready, preparing, offline, paused, none,
check_failed) are checked at 390 px and 1440 px on all five surfaces:

  first-screen starter   #pcConnectStarter [data-pc-connect-state]
  composer chip          #composerPcStatus .composer-pc-status-label
  Connectors PC card     #connectorComputerCard #clawComputerLiveStatus
  Claw home card         #clawPcCardStatus
  connection toggle      [data-claw-connection="pc"] .claw-connection-label
  device manager         #clawDeviceManagerStatus / row .claw-device-manager-state

The broker directory is mocked as unconfigured and watched: with the pairing
list answering, neither the device manager nor the chips may depend on it, and
a linked PC must never make the device manager say "설정되지 않았습니다".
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
WIDTHS = (390, 1440)
HEIGHT = 900
SIGNED_IN = {
    "ok": True, "ready": True, "authenticated": True, "history_ready": True,
    "session_state": "signed_in",
    "user": {"email": "member@example.invalid", "name": "Member"},
}
DIRECTORY_UNCONFIGURED = {
    "ok": True, "available": False,
    "reason": "device_directory_unconfigured",
    "scopeStatus": "not_configured", "brokerScope": "product_fallback",
}
LABELS = {
    "ready": "연결됨",
    "preparing": "연결 준비 중",
    "offline": "현재 연결 끊김",
    "paused": "일시 중지",
    "none": "연결 안 됨",
    "check_failed": "확인 실패 · 다시 시도",
}


def _link(state: str) -> dict:
    base = {
        "link_id": "link." + "a" * 32,
        "mesh_node_id": "node//mesh-1",
        "label": "테스트 PC",
        "device_kind": "pc",
        "state": "active",
        "online": state in ("ready", "preparing"),
        "connection_state": state,
        "last_seen_at": "2026-12-21T01:00:00Z",
        "command_ready": "ready" if state == "ready" else "unknown",
        "drivesStatus": "pending",
    }
    if state == "paused":
        base["state"] = "paused"
    return base


def _pairings(state: str) -> dict:
    links = [] if state == "none" else [_link(state)]
    return {"ok": True, "links": links, "codes": []}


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
        threading.Thread(target=web.serve_forever, daemon=True).start()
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


def _open(page, site: str, state: str) -> list[str]:
    directory_calls: list[str] = []
    pairings = _pairings(state)
    generic = lambda route: route.fulfill(
        status=200, content_type="application/json", body="{}")
    page.route(re.compile(r".*/api/.*$"), generic)
    page.route(re.compile(r".*/api/auth/status$"), lambda route: route.fulfill(
        status=200, content_type="application/json",
        body=json.dumps(SIGNED_IN, ensure_ascii=False)))
    page.route(re.compile(r".*/api/pc/pairings$"), lambda route: route.fulfill(
        status=200, content_type="application/json",
        body=json.dumps(pairings, ensure_ascii=False)))
    page.route(re.compile(r".*/api/claw/local-access/devices$"), lambda route: (
        directory_calls.append(route.request.url),
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps(DIRECTORY_UNCONFIGURED, ensure_ascii=False)),
    ))
    page.goto(site, wait_until="domcontentloaded")
    page.wait_for_function(
        "() => window.PadiemAuthGate?.authenticated?.() === true", timeout=15000)
    page.wait_for_function(
        "() => window.PadiemPcConnectFlow?.current?.().read === 'ok'", timeout=12000)
    page.evaluate("""() => {
      const shell = document.querySelector('.app-shell');
      shell.setAttribute('data-state', 'claw');
      const ws = document.getElementById('clawWorkspace');
      if (ws) { ws.hidden = false; ws.setAttribute('data-view', 'general'); }
    }""")
    page.locator("#composerPcStatus").wait_for(state="visible", timeout=10000)
    page.evaluate("document.getElementById('clawDeviceManagerToggle').click()")
    page.locator("#clawDeviceManagerList li").first.wait_for(
        state="attached", timeout=10000) if state != "none" else page.wait_for_function(
            "() => document.getElementById('clawDeviceManagerStatus')"
            "?.textContent?.trim() === '연결 안 됨'", timeout=10000)
    return directory_calls


def _surface_texts(page) -> dict[str, str]:
    return page.evaluate("""() => {
      const text = (selector) => {
        const node = document.querySelector(selector);
        return node ? node.textContent.trim() : null;
      };
      const row = document.querySelector(
        '#clawDeviceManagerList .claw-device-manager-state');
      return {
        starter: text('#pcConnectStarter [data-pc-connect-state]'),
        composer: text('#composerPcStatus .composer-pc-status-label'),
        connector: text('#connectorComputerCard #clawComputerLiveStatus'),
        claw_home: text('#clawPcCardStatus'),
        toggle: text('[data-claw-connection="pc"] .claw-connection-label'),
        device_manager: row ? row.textContent.trim()
          : text('#clawDeviceManagerStatus'),
      };
    }""")


@pytest.mark.parametrize("width", WIDTHS)
def test_claw_toggle_pauses_and_resumes_the_link_not_the_broker(browser, site, width):
    page = browser.new_page(viewport={"width": width, "height": HEIGHT})
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    current = {"state": "ready"}
    directory_calls: list[str] = []
    pause_calls: list[str] = []

    def pairings_body():
        if current["state"] == "none":
            return {"ok": True, "links": [], "codes": []}
        return _pairings(current["state"])

    def action(route):
        url = route.request.url
        pause_calls.append(url)
        if url.endswith("/pause"):
            current["state"] = "paused"
            link = _link("paused")
        else:
            current["state"] = "ready"
            link = _link("ready")
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps({"ok": True, "link": link}, ensure_ascii=False))

    try:
        generic = lambda route: route.fulfill(
            status=200, content_type="application/json", body="{}")
        page.route(re.compile(r".*/api/.*$"), generic)
        page.route(re.compile(r".*/api/auth/status$"), lambda route: route.fulfill(
            status=200, content_type="application/json",
            body=json.dumps(SIGNED_IN, ensure_ascii=False)))
        page.route(re.compile(r".*/api/pc/pairings$"), lambda route: route.fulfill(
            status=200, content_type="application/json",
            body=json.dumps(pairings_body(), ensure_ascii=False)))
        page.route(re.compile(r".*/api/pc/pairings/[^/]+/(?:pause|resume)$"), action)
        page.route(re.compile(r".*/api/claw/local-access/devices$"), lambda route: (
            directory_calls.append(route.request.url),
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(DIRECTORY_UNCONFIGURED, ensure_ascii=False)),
        ))
        page.goto(site, wait_until="domcontentloaded")
        page.wait_for_function(
            "() => window.PadiemAuthGate?.authenticated?.() === true", timeout=15000)
        page.wait_for_function(
            "() => window.PadiemPcConnectFlow?.current?.().read === 'ok'", timeout=12000)
        page.evaluate("""() => {
          const shell = document.querySelector('.app-shell');
          shell.setAttribute('data-state', 'claw');
          const ws = document.getElementById('clawWorkspace');
          if (ws) { ws.hidden = false; ws.setAttribute('data-view', 'general'); }
        }""")
        page.locator("#composerPcStatus").wait_for(state="visible", timeout=10000)
        page.evaluate("""() => {
          const owner = document.querySelector('.sidebar-account');
          if (owner) owner.dataset.accountState = 'signed_in';
        }""")
        page.wait_for_function(
            "() => document.getElementById('clawPcCardStatus').textContent.trim() === '연결됨'",
            timeout=12000)
        page.evaluate("document.querySelector('[data-claw-connection=\"pc\"]').click()")
        page.wait_for_function(
            "() => document.getElementById('clawPcCardStatus').textContent.trim() === '일시 중지'",
            timeout=12000)
        assert page.locator('[data-claw-connection="pc"]').get_attribute("data-pc-paused") == "true"
        page.evaluate("document.querySelector('[data-claw-connection=\"pc\"]').click()")
        page.wait_for_function(
            "() => document.getElementById('clawPcCardStatus').textContent.trim() === '연결됨'",
            timeout=12000)
        assert any(url.endswith("/pause") for url in pause_calls), pause_calls
        assert any(url.endswith("/resume") for url in pause_calls), pause_calls
        assert all(url.startswith("http://127.0.0.1") and "/api/pc/pairings/" in url
                   for url in pause_calls), pause_calls
        assert not any("/api/claw/local-access/devices" in url for url in pause_calls)
        assert not directory_calls, directory_calls
        assert not errors, errors
    finally:
        page.close()


@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("state", list(LABELS))
def test_six_server_states_share_one_word_on_every_surface(browser, site, state, width):
    page = browser.new_page(viewport={"width": width, "height": HEIGHT})
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    try:
        directory_calls = _open(page, site, state)
        expected = LABELS[state]
        page.wait_for_function(
            """(expected) => {
              const nodes = [
                document.querySelector('#pcConnectStarter [data-pc-connect-state]'),
                document.querySelector('#composerPcStatus .composer-pc-status-label'),
                document.querySelector('#connectorComputerCard #clawComputerLiveStatus'),
                document.querySelector('#clawPcCardStatus'),
                document.querySelector('[data-claw-connection="pc"] .claw-connection-label'),
                document.querySelector('#clawDeviceManagerList .claw-device-manager-state'),
              ].filter(Boolean);
              return nodes.length >= 5 && nodes.every((n) => n.textContent.trim() === expected);
            }""",
            arg=expected, timeout=12000,
        )
        texts = _surface_texts(page)
        assert all(value == expected for value in texts.values()), (state, width, texts)
        assert page.locator("#clawDeviceManagerPanel").get_by_text(
            "설정되지 않았습니다", exact=False).count() == 0
        if state != "none":
            assert page.locator("#clawDeviceManagerList li").count() == 1
            assert not directory_calls, ("broker directory was read", directory_calls)
        assert page.evaluate(
            "window.PadiemPcConnectionDisplay.of(window.PadiemPcConnectFlow.current().state).label"
        ) == expected
        assert not errors, errors
    finally:
        page.close()

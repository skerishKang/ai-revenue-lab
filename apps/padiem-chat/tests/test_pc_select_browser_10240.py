"""#10240: choose the work PC on a connection-record row (390 px and 1440 px).

The device manager reads /api/pc/pairings (never the broker directory here),
restores the saved selection, sends the existing device_id hint with the next
Chat request, and disables a paused PC's select button. A phone row has no
select button. With one PC and no saved choice the request stays unchanged.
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

STATIC = Path(__file__).resolve().parents[1] / "static"
WIDTHS = (390, 1440)
HEIGHT = 900
NODE_A = "node//mesh-pc-a"
NODE_B = "node//mesh-pc-b"
NODE_C = "node//mesh-pc-c"
PHONE = "phone-1"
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


def _link(node: str, label: str, *, state: str = "active",
          connection_state: str = "ready", kind: str = "pc") -> dict:
    return {
        "link_id": "link." + node.rsplit("-", 1)[-1] * 32,
        "mesh_node_id": node,
        "label": label,
        "device_kind": kind,
        "state": state,
        "paused": state == "paused",
        "connection_state": connection_state,
        "online": connection_state in ("ready", "preparing"),
        "command_ready": "ready" if connection_state == "ready" else "unknown",
        "drivesStatus": "pending",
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
        threading.Thread(target=web.serve_forever, daemon=True).start()
        try:
            yield f"http://127.0.0.1:{web.server_address[1]}/index.html"
        finally:
            web.shutdown()


@pytest.fixture(scope="module")
def browser():
    if sync_playwright is None:
        pytest.skip("playwright is not installed in this environment")
    with sync_playwright() as pw:
        instance = pw.chromium.launch(headless=True)
        try:
            yield instance
        finally:
            instance.close()


def _open(page, site: str, links: list[dict], selected: dict, posts: list[dict],
          chat_bodies: list[dict], directories: list[str]) -> None:
    def pairings(route):
        payload = {"ok": True, "links": links, "codes": [],
                   "selectedDeviceId": selected["value"]}
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps(payload, ensure_ascii=False))

    def select(route):
        body = json.loads(route.request.post_data or "{}")
        posts.append(body)
        device = body.get("device_id")
        if device in (NODE_C, PHONE):
            route.fulfill(status=409, content_type="application/json",
                          body=json.dumps({"ok": False, "error": {
                              "code": "pc_selection_not_online"}}))
            return
        selected["value"] = device
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps({"ok": True, "selectedDeviceId": device,
                                       "selectedUsable": True, "selectedState": "ACTIVE"}))

    def chat(route):
        chat_bodies.append(json.loads(route.request.post_data or "{}"))
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps({"answer": "확인했습니다."}))

    def directory(route):
        directories.append(route.request.url)
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps(DIRECTORY_UNCONFIGURED))

    page.route(re.compile(r".*/api/.*$"), lambda route: route.fulfill(
        status=200, content_type="application/json", body="{}"))
    page.route(re.compile(r".*/api/auth/status$"), lambda route: route.fulfill(
        status=200, content_type="application/json",
        body=json.dumps(SIGNED_IN, ensure_ascii=False)))
    page.route(re.compile(r".*/api/pc/pairings$"), pairings)
    page.route(re.compile(r".*/api/claw/local-access/devices/select$"), select)
    page.route(re.compile(r".*/api/chat$"), chat)
    page.route(re.compile(r".*/api/claw/local-access/devices$"), directory)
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
    page.wait_for_function("""() => {
      const shell = document.querySelector('.app-shell');
      return shell.dataset.state === 'claw'
        && (window.innerWidth > 600 || shell.dataset.clawComposerCollapsed === 'true');
    }""", timeout=8000)
    page.locator("#composerPcStatus").wait_for(state="visible", timeout=10000)
    # On a 390 px screen the general view starts with the optional composer
    # panels collapsed; the real entry expands them before opening the manager.
    page.evaluate("""() => {
      const shell = document.querySelector('.app-shell');
      if (shell.dataset.clawComposerCollapsed === 'true') {
        document.getElementById('clawMobileComposerToggle')?.click();
      }
      document.getElementById('clawDeviceManagerToggle').click();
    }""")
    page.locator("#clawDeviceManagerList li").first.wait_for(
        state="visible", timeout=10000)


def _row(page, name: str):
    return page.locator("#clawDeviceManagerList li").filter(has_text=name)


def _send_chat(page) -> bool:
    return page.evaluate("""async () => {
      await window.PadiemChatTransport.requestCompleted(
        {messages: [{role: 'user', content: 'PC 작업'}], tier: 'plus'},
      );
      return true;
    }""")


@pytest.mark.parametrize("width", WIDTHS)
def test_choose_pc_on_pairing_rows_and_send_hint(browser, site, width):
    page = browser.new_page(viewport={"width": width, "height": HEIGHT})
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    posts: list[dict] = []
    chat_bodies: list[dict] = []
    directories: list[str] = []
    selected = {"value": NODE_B}
    links = [
        _link(NODE_A, "시험PC-A", connection_state="ready"),
        _link(NODE_B, "시험PC-B", connection_state="preparing"),
        _link(NODE_C, "시험PC-C", state="paused", connection_state="paused"),
        _link(PHONE, "내 휴대폰", connection_state="ready", kind="phone"),
    ]
    try:
        _open(page, site, links, selected, posts, chat_bodies, directories)
        page.wait_for_function(
            "(expected) => window.padiemSelectedDeviceId() === expected",
            arg=NODE_B, timeout=8000)
        assert page.evaluate("window.PadiemPcConnectFlow.current().selectedDeviceId") == NODE_B
        assert page.locator("#clawDeviceManagerList li").count() == 4

        row_a, row_b = _row(page, "시험PC-A"), _row(page, "시험PC-B")
        row_c, row_phone = _row(page, "시험PC-C"), _row(page, "내 휴대폰")
        button_a = row_a.locator(".claw-device-manager-select")
        button_b = row_b.locator(".claw-device-manager-select")
        button_c = row_c.locator(".claw-device-manager-select")
        assert button_a.count() == 1 and button_b.count() == 1
        assert button_c.count() == 1 and button_c.is_disabled()
        assert row_phone.locator(".claw-device-manager-select").count() == 0
        assert button_a.get_attribute("aria-pressed") == "false"
        assert button_b.get_attribute("aria-pressed") == "true"
        assert button_c.get_attribute("aria-pressed") == "false"

        # The restored server choice is the existing device_id hint.
        yield_ok = _send_chat(page)
        assert yield_ok is True
        assert chat_bodies[-1].get("device_id") == NODE_B
        assert not posts

        # Select the other PC: POST carries only the existing device_id field,
        # the choice becomes the next request's hint, and the row repaints.
        button_a.click()
        page.wait_for_function(
            "(expected) => window.padiemSelectedDeviceId() === expected",
            arg=NODE_A, timeout=8000)
        assert posts == [{"device_id": NODE_A}]
        page.wait_for_function(
            """() => {
              const rows = [...document.querySelectorAll('#clawDeviceManagerList li')];
              const byName = (name) => rows.find((row) => row.textContent.includes(name));
              return byName('시험PC-A')?.querySelector('.claw-device-manager-select')
                  ?.getAttribute('aria-pressed') === 'true'
                && byName('시험PC-B')?.querySelector('.claw-device-manager-select')
                  ?.getAttribute('aria-pressed') === 'false';
            }""", timeout=8000)
        _send_chat(page)
        assert chat_bodies[-1].get("device_id") == NODE_A

        # A paused row stays disabled and never becomes the target.
        button_c.evaluate("(node) => node.click()")
        page.wait_for_timeout(150)
        assert posts == [{"device_id": NODE_A}]
        assert page.evaluate("window.padiemSelectedDeviceId()") == NODE_A

        # Both widths keep the panel and the 44 px select button inside the screen.
        panel = page.locator("#clawDeviceManagerPanel")
        box = panel.bounding_box()
        assert box is not None
        assert box["x"] >= -1 and box["x"] + box["width"] <= width + 1
        assert panel.evaluate("(node) => node.scrollWidth <= node.clientWidth + 1")
        button_box = button_a.bounding_box()
        assert button_box is not None and button_box["height"] >= 44
        assert button_box["x"] >= -1 and button_box["x"] + button_box["width"] <= width + 1
        assert not directories, directories
        assert not errors, errors
    finally:
        page.close()


@pytest.mark.parametrize("width", WIDTHS)
def test_single_pc_without_saved_choice_stays_as_before(browser, site, width):
    page = browser.new_page(viewport={"width": width, "height": HEIGHT})
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    posts: list[dict] = []
    chat_bodies: list[dict] = []
    directories: list[str] = []
    selected = {"value": None}
    links = [_link(NODE_A, "하나뿐인 PC", connection_state="ready")]
    try:
        _open(page, site, links, selected, posts, chat_bodies, directories)
        page.wait_for_function(
            "() => window.PadiemPcConnectFlow.current().selectedDeviceId === null",
            timeout=8000)
        assert page.locator("#clawDeviceManagerList li").count() == 1
        row = _row(page, "하나뿐인 PC")
        button = row.locator(".claw-device-manager-select")
        assert button.count() == 1 and not button.is_disabled()
        assert button.get_attribute("aria-pressed") == "false"
        assert page.evaluate("window.padiemSelectedDeviceId()") is None

        _send_chat(page)
        assert "device_id" not in chat_bodies[-1]
        button.click()
        page.wait_for_function(
            "(expected) => window.padiemSelectedDeviceId() === expected",
            arg=NODE_A, timeout=8000)
        assert posts == [{"device_id": NODE_A}]
        _send_chat(page)
        assert chat_bodies[-1].get("device_id") == NODE_A
        assert not directories, directories
        assert not errors, errors
    finally:
        page.close()

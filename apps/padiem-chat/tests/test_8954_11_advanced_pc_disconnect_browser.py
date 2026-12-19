"""#8954-11: advanced My PC disconnect is a danger outline with confirmation.

Never click the disconnect control. All browser requests are GET-only fixtures.
"""
from __future__ import annotations
import json
import os
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from _support.claw_static import sheet

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

STATIC = Path(__file__).resolve().parents[1] / "static"
THEMES = ("light", "dark", "cinematic", "padiem-glass", "padiem-home")
AUTH = {"ready": True, "authenticated": True, "history_ready": True,
        "user": {"email": "member@example.invalid", "name": "Member"}}
PAIRING = {"link_id": "pclink_fixture", "mesh_node_id": "mesh_fixture",
           "label": "QA PC", "state": "active", "online": True}
API = {
    "/api/auth/status": AUTH,
    "/api/pc/pairings": {"ok": True, "links": [PAIRING], "codes": []},
    "/api/account/mcp/tokens": {"ok": True, "tokens": []},
    "/api/account/mcp/approvals": {"ok": True, "approvals": []},
    "/api/account/mcp/oauth/clients": {"ok": True, "clients": []},
}


def test_disconnection_requires_accepted_confirmation_before_any_delete():
    source = sheet("mcp-gateway-settings.js")
    start = source.index("async function disconnectLink(link) {")
    end = source.index("async function revokeClient(client)", start)
    code = source[start:end]
    assert code.index('await dialog.confirm(') < code.index('if (!confirmed')
    assert code.index('if (!confirmed') < code.index('"DELETE"')
    assert '"pc-links-disconnect-confirm"' in code
    assert 'confirmLabel: copy("pc-links-disconnect")' in code
    assert 'cancelLabel: copy("cancel")' in code
    assert 'typeof fallback === "function" ? Boolean(fallback(message)) : false' in code
    assert 'state.links.some((item) => item.link_id === link.link_id && item.state === "active")' in code
    assert 'encodeURIComponent(link.link_id)' in code
    assert 'if (body.revoked !== true) return false;' in code
    # Not an auto-triggered network write or a duplicate click handler.
    assert source.count('actionButton("pc-links-disconnect", () => { void disconnectLink(link); })') == 1


def test_disconnect_copy_is_existing_pairing_card_warning_in_both_languages():
    source = sheet("locale-pc-connect.js")
    original = sheet("pc-pairing-card.js")
    for message in (
        "이 PC와의 연결을 끊을까요? 이 PC의 폴더 범위도 함께 사라집니다.",
        "Disconnect this PC? Its folder scope is removed with it.",
    ):
        assert source.count(message) == 1
        assert message in original


@pytest.fixture(scope="module")
def site():
    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(STATIC), **kwargs)
        def log_message(self, *args):
            pass

    port = int(os.getenv("CGI_8954_PORT", "0"))
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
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
    if sync_playwright is None:
        pytest.skip("Playwright unavailable")
    with sync_playwright() as pw:
        b = pw.chromium.launch(headless=True)
        try:
            yield b
        finally:
            b.close()


@pytest.mark.parametrize("width", (390, 1440))
def test_expiry_choice_in_settings_is_sent_as_selected(browser, site, width):
    from urllib.parse import urlsplit
    page = browser.new_page(viewport={"width": width, "height": 844}, reduced_motion="reduce")
    issued = []

    def answer(route):
        path = urlsplit(route.request.url).path
        if route.request.method == "POST" and path == "/api/account/mcp/tokens":
            issued.append(route.request.post_data_json)
            body = {"ok": True, "id": "mcp_fixture", "name": "fixture", "device_id": "mesh_fixture",
                    "token": "synthetic-only", "expires_at": "2030-01-01T00:00:00Z"}
            route.fulfill(status=201, content_type="application/json", body=json.dumps(body))
        else:
            route.fulfill(status=200, content_type="application/json", body=json.dumps(API.get(path, {"ok": False})))

    page.route("**/api/**", answer)
    try:
        page.goto(site, wait_until="domcontentloaded")
        page.locator(".sidebar-account[data-account-state='signed_in']").wait_for(timeout=12000)
        if width == 390:
            page.locator("#mobileMenu").click()
        page.locator("#accountProfileButton").click()
        page.locator("#settingsButton").click()
        page.locator("#settingsAdvancedOpen").click()
        page.locator('[data-advanced-menu="ai"]').click()
        expiry = page.locator("#mcpGatewayExpiry")
        expiry.wait_for(state="visible")
        assert expiry.input_value() == "90"
        assert expiry.locator("option").evaluate_all("items => items.map(item => item.value)") == ["30", "90", "365"]
        page.locator("#mcpGatewayName").fill("fixture")
        expiry.select_option("30")
        page.locator("#mcpGatewayIssue").click()
        page.wait_for_function("document.querySelector('#mcpGatewayIssued').hidden === false")
        assert issued == [{"name": "fixture", "device_id": "mesh_fixture", "expires_in_days": 30}]
    finally:
        page.close()


@pytest.mark.parametrize("width", (390, 1440))
@pytest.mark.parametrize("theme", THEMES)
def test_advanced_pc_disconnect_outline_without_click_or_write(browser, site, width, theme):
    from urllib.parse import urlsplit
    page = browser.new_page(viewport={"width": width, "height": 844},
                            reduced_motion="reduce")
    requests = []
    def answer(route):
        method = route.request.method
        path = urlsplit(route.request.url).path
        requests.append((method, path))
        status = 200 if method == "GET" and path in API else 409
        route.fulfill(status=status, content_type="application/json",
                      body=json.dumps(API.get(path, {"ok": False})))
    page.route("**/api/**", answer)
    try:
        page.goto(f"{site}?theme={theme}", wait_until="domcontentloaded")
        page.locator(".sidebar-account[data-account-state='signed_in']").wait_for(timeout=12000)
        if width == 390:
            page.locator("#mobileMenu").click(timeout=8000)
        page.locator("#accountProfileButton").click(timeout=8000)
        page.locator("#settingsButton").click(timeout=8000)
        page.locator("#settingsAdvancedOpen").click(timeout=8000)
        page.locator("#mcpGatewayPcLinks .mcp-settings-actions button").wait_for(
            state="visible", timeout=12000)
        result = page.evaluate("""() => {
            const b=document.querySelector('#mcpGatewayPcLinks .mcp-settings-actions button');
            const s=getComputedStyle(b);
            const probe=document.createElement('span');
            probe.style.color='var(--danger)';
            probe.style.borderRadius='var(--radius-sm)';
            document.body.append(probe);
            const danger=getComputedStyle(probe).color;
            const radius=getComputedStyle(probe).borderRadius;
            probe.remove();
            return {text:b.textContent.trim(),dangerClass:b.classList.contains('settings-action-danger'),
                bg:s.backgroundColor,ink:s.color,edge:s.borderTopColor,
                radius:s.borderRadius,expectedRadius:radius,shadow:s.boxShadow,
                width:b.getBoundingClientRect().width,height:b.getBoundingClientRect().height,
                danger,confirmAvailable:typeof window.PadiemConfirmDialog?.confirm==='function'};
        }""")
        assert result["text"] == "연결 끊기", (theme, width, result)
        assert result["dangerClass"] and result["confirmAvailable"], (theme,width,result)
        assert result["bg"] == "rgba(0, 0, 0, 0)", (theme,width,result)
        assert result["ink"] == result["edge"] == result["danger"], (theme,width,result)
        assert result["radius"] == result["expectedRadius"], (theme,width,result)
        assert result["shadow"] == "none", (theme,width,result)
        assert result["height"] >= 44, (theme,width,result)
        assert all(method == "GET" for method, _ in requests), requests
        assert not any(path.startswith("/api/pc/pairings/") for _,path in requests), requests
    finally:
        page.close()

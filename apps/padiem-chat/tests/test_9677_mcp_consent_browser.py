"""#9677: MCP consent screen — account switch and completion notice contracts.

Real Chromium (headless), static consent page served locally, OAuth endpoints
stubbed at the browser route layer. No real provider, credential or account
is exercised.

Pinned behaviors:
- "다른 계정으로 로그인" sends the sign-out POST once, applies its cookie
  clearing, and lands back on the same OAuth request (same parameters).
- "허락하고 연결" disables both buttons at once, never sends twice, and
  shows the completion notice while the return navigation is still pending
  (the destination may never answer).
"""
from __future__ import annotations

import http.server
import json
import threading
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest

# Full B62 core runners intentionally do not install Playwright. Skip this
# optional browser suite there instead of aborting pytest collection.
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright

ROOT = Path(__file__).resolve().parents[1] / "static"

PARAMS = {
    "response_type": "code",
    "client_id": "mcpc_" + "a" * 32,
    "redirect_uri": "http://127.0.0.1:8765/callback",
    "code_challenge": "A" * 43,
    "code_challenge_method": "S256",
    "resource": "https://chat.example.test/api/mcp",
    "scope": "mcp:pc",
    "state": "state_fixture_9677",
}
# The approve stub returns a same-document URL (fragment only): Playwright
# cannot query the DOM while a provisional navigation is pending, so the
# held-open real-destination navigation would make the notice unobservable
# even though a user sees it. A fragment-only assign keeps the consent DOM
# on screen exactly as a hanging destination does.


def _authorize_path() -> str:
    return "/oauth/authorize?" + urlencode(PARAMS)


def _switch_path() -> str:
    return "/oauth/switch-account?" + urlencode({"next": _authorize_path()})


def _info_payload() -> dict:
    return {
        "client_name": "Fixture AI",
        "account": {"display": "first@example.test"},
        "switch_account_url": _switch_path(),
        "redirect_uri": PARAMS["redirect_uri"],
        "scope": PARAMS["scope"],
        "resource": PARAMS["resource"],
        "issuer": "https://chat.example.test",
        "pcs": [{
            "device_id": "dev_fixture_9677", "label": "Fixture PC",
            "name": "Fixture PC", "id6": "fixture", "online": True,
        }],
    }


class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def log_message(self, *_args):
        pass


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True


@pytest.fixture(scope="module")
def server():
    with Server(("127.0.0.1", 0), Handler) as web:
        t = threading.Thread(target=web.serve_forever, daemon=True)
        t.start()
        yield f"http://127.0.0.1:{web.server_address[1]}"
        web.shutdown()


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as pw:
        b = pw.chromium.launch(headless=True)
        yield b
        b.close()


def _fresh_seen() -> dict:
    return {"switch_routes": [], "decide": [], "authorize_get": [], "callback": []}


def _install_stubs(page, seen, base) -> None:
    same_document = (
        base + "/mcp-oauth-consent.html?" + urlencode(PARAMS) + "#connected"
    )
    def handler(route):
        request = route.request
        url = request.url
        path = urlsplit(url).path
        if path == "/oauth/authorize/info":
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps(_info_payload()))
        elif path == "/oauth/switch-account":
            # Held open: the test fulfills it when it chooses, so requests
            # issued in the meantime (a second click) stay observable.
            seen["switch_routes"].append((url, route))
        elif path == "/oauth/authorize" and request.method == "POST":
            seen["decide"].append(request.post_data)
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"redirect_url": same_document}))
        elif path == "/oauth/authorize" and request.method == "GET":
            seen["authorize_get"].append(url)
            route.fulfill(status=200, content_type="text/html",
                          body="<html><body>authorize-again</body></html>")
        elif url.startswith("http://127.0.0.1:8765/"):
            # Never answered: the return navigation stays pending, exactly
            # like a local client that does not respond.
            seen["callback"].append(url)
        else:
            route.continue_()

    page.route("**/*", handler)


def _open_consent(browser, base, seen, *, session_cookie=False):
    context = browser.new_context()
    if session_cookie:
        context.add_cookies([{
            "name": "fixture_session", "value": "abc", "url": base + "/",
        }])
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    _install_stubs(page, seen, base)
    page.goto(base + "/mcp-oauth-consent.html?" + urlencode(PARAMS),
              wait_until="domcontentloaded")
    page.locator("#mcpOauthContent").wait_for(state="visible", timeout=5000)
    assert "first@example.test" in page.locator("#mcpOauthAccount").inner_text()
    return context, page, errors


def test_switch_account_signs_out_once_and_returns_to_same_request(browser, server):
    seen = _fresh_seen()
    context, page, errors = _open_consent(browser, server, seen, session_cookie=True)
    try:
        page.locator("#mcpOauthSwitch").click()
        page.evaluate("() => document.getElementById('mcpOauthSwitch').click()")
        page.wait_for_timeout(300)
        assert len(seen["switch_routes"]) == 1
        for url, route in seen["switch_routes"]:
            carried_next = parse_qs(urlsplit(url).query)["next"][0]
            route.fulfill(status=302, headers={
                "Location": carried_next,
                "Set-Cookie": "fixture_session=; Max-Age=0; Path=/; HttpOnly",
            }, body="")
        page.wait_for_url(lambda u: urlsplit(u).path == "/oauth/authorize",
                          timeout=5000)
        assert "authorize-again" in page.content()
        assert len(seen["authorize_get"]) == 1
        assert len(seen["switch_routes"]) == 1
        carried = parse_qs(urlsplit(seen["switch_routes"][0][0]).query)["next"][0]
        assert parse_qs(urlsplit(carried).query) == {
            key: [value] for key, value in PARAMS.items()
        }
        cookie_names = [cookie["name"] for cookie in context.cookies()]
        assert "fixture_session" not in cookie_names
        assert errors == []
    finally:
        context.close()


def test_approve_keeps_buttons_disabled_and_shows_completion(browser, server):
    seen = _fresh_seen()
    context, page, errors = _open_consent(browser, server, seen)
    try:
        page.locator("#mcpOauthApprove").click()
        status = page.locator("#mcpOauthStatus")
        status.wait_for(state="visible", timeout=5000)
        assert "연결했습니다. 이 탭은 닫아도 됩니다." in status.inner_text()
        assert page.locator("#mcpOauthApprove").is_disabled()
        assert page.locator("#mcpOauthDeny").is_disabled()
        page.evaluate("() => document.getElementById('mcpOauthApprove').click()")
        page.wait_for_timeout(300)
        assert len(seen["decide"]) == 1
        assert page.url.endswith("#connected"), "handoff navigation was issued"
        assert errors == []
    finally:
        context.close()

"""#261222: the shared login returns to the allowlisted screen it came from.

Only the existing exact-match allowlist from app/auth.py is accepted:
/apps/council/ and /admin. Anything else, including external or near-miss
addresses, stays ignored and lands on '/'. The PC OAuth return cookie set by
mcp_oauth is left untouched when the login starts without a return_to.
"""
from __future__ import annotations

import json
import time
from urllib.parse import parse_qs, quote, urlparse

import pytest
from starlette.requests import Request
from starlette.responses import RedirectResponse

from app import cpython_shared_login as host_login
from app.shared_login_flow import (
    LOGIN_RETURN_COOKIE,
    STATE_COOKIE,
    SharedLoginFlow,
    clear_login_return_cookie,
    login_return_target,
)

NOW = 1_794_000_000
COUNCIL = "/apps/council/"
ADMIN = "/admin"
PC_RETURN = "/oauth/authorize?client_id=abc&state=1"


class Crypto:
    async def sign(self, key, data):
        return b"x" * 64


def _request(query="", cookie="", path="/auth/shared/start"):
    headers = [(b"cookie", cookie.encode("ascii"))] if cookie else []
    return Request({
        "type": "http", "method": "GET", "path": path,
        "query_string": query.encode("ascii"), "headers": headers,
    })


def _flow():
    async def exchange(url, data):
        return {
            "access_token": "synthetic-access-token",
            "refresh_token": "synthetic-refresh-token",
        }

    async def resolve(request, access):
        return "user_synthetic"

    async def issue(request, user, access, refresh):
        response = RedirectResponse(login_return_target(request), status_code=302)
        return clear_login_return_cookie(response)

    return SharedLoginFlow(
        state_key=b"x" * 32, client_id="b62", kid="test",
        client_jwk={"kty": "EC", "crv": "P-256", "x": "x", "y": "y", "d": "d"},
        operator_guard=lambda request: True, legacy_user=lambda request: None,
        comparator=lambda *args: None, exchange=exchange, crypto=Crypto(),
        resolve_account=resolve, issue_session=issue, clock=lambda: NOW)


def _set_cookie(response, name):
    for item in response.headers.getlist("set-cookie"):
        if item.startswith(name + "="):
            return item
    return None


def _cookie_pair(response, name):
    item = _set_cookie(response, name)
    return item.split(";", 1)[0] if item else None


def _state(start):
    return parse_qs(urlparse(start.headers["location"]).query)["state"][0]


async def _finish(flow, start, extra_cookie=""):
    state_pair = _cookie_pair(start, STATE_COOKIE)
    cookie = "; ".join(part for part in (state_pair, extra_cookie) if part)
    return await flow.finish_login(_request(
        f"state={_state(start)}&code=synthetic-code", cookie,
        path="/auth/shared/callback"))


@pytest.mark.asyncio
@pytest.mark.parametrize("target", [COUNCIL, ADMIN, "/?pc_return=1"])
async def test_allowed_return_to_is_set_and_finish_returns_there_then_clears(target):
    flow = _flow()
    start = await flow.start_login(_request("return_to=" + quote(target, safe="")))
    assert start.status_code == 302
    return_cookie = _cookie_pair(start, LOGIN_RETURN_COOKIE)
    assert return_cookie, start.headers.getlist("set-cookie")
    result = await _finish(flow, start, return_cookie)
    assert result.status_code == 302
    assert result.headers["location"] == target
    cleared = _set_cookie(result, LOGIN_RETURN_COOKIE)
    assert cleared and "Max-Age=0" in cleared, result.headers.getlist("set-cookie")


@pytest.mark.asyncio
@pytest.mark.parametrize("target", [
    "https://evil.example/",
    "//evil.example/",
    "/apps/council",
    "/admin/",
    "/apps/council/../admin",
    "/api/chat",
    "/?pc_return=1&next=//evil.example/",
    "//evil.example/?pc_return=1",
])
async def test_unlisted_and_external_return_to_is_ignored_and_lands_on_root(target):
    flow = _flow()
    start = await flow.start_login(_request("return_to=" + quote(target, safe="")))
    assert _set_cookie(start, LOGIN_RETURN_COOKIE) is None
    result = await _finish(flow, start)
    assert result.status_code == 302
    assert result.headers["location"] == "/"


@pytest.mark.asyncio
async def test_no_return_to_keeps_the_old_root_landing():
    flow = _flow()
    start = await flow.start_login(_request())
    assert _set_cookie(start, LOGIN_RETURN_COOKIE) is None
    result = await _finish(flow, start)
    assert result.status_code == 302
    assert result.headers["location"] == "/"


@pytest.mark.asyncio
async def test_google_start_also_keeps_the_allowed_return_to():
    flow = _flow()
    start = await flow.start_login(_request(
        "provider=google&return_to=" + quote(COUNCIL, safe="")))
    return_cookie = _cookie_pair(start, LOGIN_RETURN_COOKIE)
    assert return_cookie
    result = await _finish(flow, start, return_cookie)
    assert result.headers["location"] == COUNCIL


@pytest.mark.asyncio
async def test_pc_oauth_return_cookie_is_not_cleared_or_overwritten():
    flow = _flow()
    existing = f"{LOGIN_RETURN_COOKIE}={PC_RETURN}"
    start = await flow.start_login(_request(cookie=existing))
    assert _set_cookie(start, LOGIN_RETURN_COOKIE) is None
    result = await _finish(flow, start, existing)
    assert result.status_code == 302
    assert result.headers["location"] == PC_RETURN
    cleared = _set_cookie(result, LOGIN_RETURN_COOKIE)
    assert cleared and "Max-Age=0" in cleared


@pytest.mark.asyncio
@pytest.mark.parametrize("old", [COUNCIL, ADMIN])
async def test_abandoned_old_return_cookie_does_not_hijack_a_new_chat_login(old):
    flow = _flow()
    start = await flow.start_login(_request(
        cookie=f"{LOGIN_RETURN_COOKIE}={old}"))
    cleared = _set_cookie(start, LOGIN_RETURN_COOKIE)
    assert cleared and "Max-Age=0" in cleared, start.headers.getlist("set-cookie")
    # The browser applied the deletion before the callback.
    result = await _finish(flow, start)
    assert result.headers["location"] == "/"


@pytest.mark.asyncio
async def test_failed_login_restart_link_keeps_the_allowed_return_to():
    flow = _flow()
    start = await flow.start_login(_request("return_to=" + quote(COUNCIL, safe="")))
    return_cookie = _cookie_pair(start, LOGIN_RETURN_COOKIE)
    state_pair = _cookie_pair(start, STATE_COOKIE)
    response = await flow.finish_login(_request(
        "state=wrong&code=synthetic-code",
        f"{state_pair}; {return_cookie}", path="/auth/shared/callback"))
    assert response.status_code == 400
    body = response.body.decode("utf-8")
    assert f'href="/auth/shared/start?return_to={quote(COUNCIL, safe="")}"' in body


@pytest.mark.asyncio
async def test_host_login_finish_clears_the_return_cookie(monkeypatch):
    now = int(time.time())
    env = {
        "PADIEM_CHAT_SHARED_LOGIN_ENABLED": "true",
        "PADIEM_CHAT_SHARED_AUTH_CLIENT_PRIVATE_JWK": json.dumps(
            {"kty": "EC", "crv": "P-256", "x": "x", "y": "y", "d": "d"}),
        "PADIEM_CHAT_SHARED_AUTH_COMPARE_STATE_KEY": "eA" * 32,
        "PADIEM_CHAT_SHARED_AUTH_CLIENT_KID": "synthetic",
    }

    class Signer:
        def prepare(self, jwk):
            return None

        async def sign(self, jwk, data):
            return b"x" * 64

    class Verifier:
        def verify(self, token):
            return {"accountId": "sub_261222", "expiresAt": now + 900}

    class Authority:
        async def resolve_product_user_for_subject(self, *, product_id, canonical_subject_id):
            return "usr_synthetic"

    async def exchange(url, data):
        return {
            "access_token": "synthetic-access-token",
            "refresh_token": "synthetic-refresh-token",
        }

    monkeypatch.setattr(host_login, "NativeES256Signer", Signer)
    monkeypatch.setattr(host_login, "NativeTokenVerifier", lambda audience: Verifier())
    monkeypatch.setattr(host_login, "prewarm_local_token_verifier", lambda verifier: None)
    flow = host_login.create_host_shared_login_flow(env, Authority(), "https://chat.example")
    assert flow is not None
    flow.provision_profile = None
    flow.exchange = exchange
    flow.clock = lambda: now
    flow.auth._clock = lambda: now
    start = await flow.start_login(_request("return_to=" + quote(COUNCIL, safe="")))
    return_cookie = _cookie_pair(start, LOGIN_RETURN_COOKIE)
    assert return_cookie
    result = await _finish(flow, start, return_cookie)
    assert result.status_code == 302
    assert result.headers["location"] == COUNCIL
    cleared = _set_cookie(result, LOGIN_RETURN_COOKIE)
    assert cleared and "Max-Age=0" in cleared

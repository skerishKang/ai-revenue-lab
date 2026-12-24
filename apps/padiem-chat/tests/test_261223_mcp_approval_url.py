"""#10306: approval entry URL carries only the approval id and opens the right screen."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from urllib.parse import parse_qs, quote, urlparse

import httpx
import pytest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import RedirectResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from app.auth import OAUTH_RETURN_TARGETS, SESSION_COOKIE, create_session_token, oauth_return_target
from app.config import Settings
from app.mcp_gateway_account_routes import MCP_APPROVAL_PATH
from app.shared_login_flow import LOGIN_RETURN_COOKIE, STATE_COOKIE, SharedLoginFlow, login_return_target
from _support.mcp_gateway_account import (
    BASE, DEVICE, NOW, account_app, client_for, issued, session, setup,
)
from _support.mcp_gateway_transport import gateway, post

APPROVAL_ID = "mcpa_" + "a" * 32


def test_approval_url_contains_only_the_approval_id(gateway):
    result = post(gateway, "tools/call", params={
        "name": "pc_write",
        "arguments": {"path": "C:/비밀/초안.txt", "content": "secret body"},
    }).json()["result"]
    pending = result["structuredContent"]
    url = pending["approval_url"]
    assert url == "https://chat.example.test/approval/" + pending["approval_id"]
    assert pending["approval_id"] in url
    for private in ("비밀", "초안", "secret", "body", "dev_"):
        assert private not in url


@pytest.mark.asyncio
async def test_approval_detail_get_is_owner_scoped_read_only_and_explains_states():
    db, owner, other, store = setup()
    app = account_app(db, owner, store)
    _, identity = await issued(store, owner)
    pending = await store.create_approval(
        identity=identity, tool_name="pc_write", arguments={"path": "C:/a.txt", "content": "x"})
    path = MCP_APPROVAL_PATH.format(approval_id=pending["id"])
    async with client_for(app) as client:
        client.cookies.update(session(app, owner))
        reply = await client.get(path)
        assert reply.status_code == 200
        body = reply.json()
        assert body["approval"]["id"] == pending["id"]
        assert body["approval"]["status"] == "pending"
        assert (await store.get_approval(user_id=owner, approval_id=pending["id"]))["status"] == "pending"
        client.cookies.update(session(app, other))
        foreign = await client.get(path)
        assert foreign.status_code == 404
        assert foreign.json()["error"]["code"] == "mcp_approval_not_found"
        assert "계정" in foreign.json()["error"]["message"]
        client.cookies.update(session(app, owner))
        denied = await store.decide_approval(
            user_id=owner, approval_id=pending["id"],
            request_digest=pending["request_digest"], decision="deny", now=datetime.now(timezone.utc))
        assert denied["status"] == "denied"
        finished = await client.get(path)
        assert finished.status_code == 409
        assert finished.json()["error"]["code"] == "mcp_approval_finished"
        assert "이미 끝난" in finished.json()["error"]["message"]


@pytest.mark.asyncio
async def test_approval_detail_get_reports_expired_and_approved_without_approving():
    db, owner, _other, store = setup()
    app = account_app(db, owner, store)
    _, identity = await issued(store, owner)
    old = datetime.now(timezone.utc) - timedelta(hours=25)
    expired = await store.create_approval(
        identity=identity, tool_name="pc_write",
        arguments={"path": "C:/old.txt", "content": "x"}, now=old)
    path = MCP_APPROVAL_PATH.format(approval_id=expired["id"])
    async with client_for(app) as client:
        client.cookies.update(session(app, owner))
        reply = await client.get(path)
        assert reply.status_code == 410
        assert reply.json()["error"]["code"] == "mcp_approval_expired"
        assert "시간이 지났" in reply.json()["error"]["message"]
        assert (await store.get_approval(user_id=owner, approval_id=expired["id"]))["status"] == "pending"

    live = await store.create_approval(
        identity=identity, tool_name="pc_write", arguments={"path": "C:/new.txt", "content": "x"})
    await store.decide_approval(
        user_id=owner, approval_id=live["id"],
        request_digest=live["request_digest"], decision="approve", now=datetime.now(timezone.utc))
    async with client_for(app) as client:
        client.cookies.update(session(app, owner))
        reply = await client.get(MCP_APPROVAL_PATH.format(approval_id=live["id"]))
        assert reply.status_code == 200
        assert reply.json()["approval"]["status"] == "approved"
        assert reply.json()["state"] == "approved"


def _settings() -> Settings:
    return Settings.from_values(
        runtime_mode="mock", auth_mode="google", public_base_url="https://chat.example.test",
        google_client_id="x.apps.googleusercontent.com",
        google_client_secret="y", session_secret="s" * 32,
    )


def _entry_app(shared_login=False):
    from app.mcp_approval_entry import MCP_APPROVAL_ENTRY_PATH, mcp_approval_entry

    app = Starlette(routes=[Route(MCP_APPROVAL_ENTRY_PATH, mcp_approval_entry, methods=["GET"])])
    app.state.settings = _settings()
    app.state.shared_login_flow = object() if shared_login else None
    return app


def test_entry_route_sends_guest_to_login_with_existing_login_return_cookie():
    client = TestClient(_entry_app(shared_login=True), follow_redirects=False)
    reply = client.get("/approval/" + APPROVAL_ID)
    assert reply.status_code == 302
    assert reply.headers["location"] == "/auth/shared/start"
    cookie = reply.headers["set-cookie"]
    assert cookie.startswith(LOGIN_RETURN_COOKIE + '="/approval/' + APPROVAL_ID + '";')
    assert "HttpOnly" in cookie and "Secure" in cookie


def test_entry_route_sends_signed_in_user_to_the_approval_screen():
    app = _entry_app(shared_login=True)
    client = TestClient(app, follow_redirects=False)
    token = create_session_token(app.state.settings, "usr_" + "b" * 32, canonical_session_id="session_a")
    client.cookies.set(SESSION_COOKIE, token)
    reply = client.get("/approval/" + APPROVAL_ID)
    assert reply.status_code == 302
    assert reply.headers["location"] == "/?approval_id=" + APPROVAL_ID + "&approval_entry=1"


def test_entry_route_ignores_invalid_approval_ids():
    client = TestClient(_entry_app(shared_login=True), follow_redirects=False)
    reply = client.get("/approval/not-an-approval")
    assert reply.status_code == 302 and reply.headers["location"] == "/"
    assert LOGIN_RETURN_COOKIE not in reply.headers.get("set-cookie", "")


class _Crypto:
    async def sign(self, key, data):
        return b"x" * 64


def _flow():
    async def exchange(url, data):
        return {"access_token": "a", "refresh_token": "r"}

    async def resolve(request, access):
        return "user_synthetic"

    async def issue(request, user, access, refresh):
        response = RedirectResponse(login_return_target(request), status_code=302)
        response.delete_cookie(LOGIN_RETURN_COOKIE, path="/", secure=True, httponly=True, samesite="lax")
        return response

    return SharedLoginFlow(
        state_key=b"x" * 32, client_id="b62", kid="test",
        client_jwk={"kty": "EC", "crv": "P-256", "x": "x", "y": "y", "d": "d"},
        operator_guard=lambda request: True, legacy_user=lambda request: None,
        comparator=lambda *args: None, exchange=exchange, crypto=_Crypto(),
        resolve_account=resolve, issue_session=issue, clock=lambda: 1_794_000_000)


def _request(query="", cookie="", path="/auth/shared/start"):
    headers = [(b"cookie", cookie.encode("ascii"))] if cookie else []
    return Request({
        "type": "http", "method": "GET", "path": path,
        "query_string": query.encode("ascii"), "headers": headers,
    })


def _set_cookie(response, name):
    for item in response.headers.getlist("set-cookie"):
        if item.startswith(name + "="):
            return item
    return None


def _cookie_pair(response, name):
    item = _set_cookie(response, name)
    return item.split(";", 1)[0] if item else None


@pytest.mark.asyncio
async def test_shared_login_returns_to_approval_entry_without_widening_the_allowlist():
    assert OAUTH_RETURN_TARGETS == frozenset({"/apps/council/", "/admin"})
    assert oauth_return_target("/approval/" + APPROVAL_ID) is None
    flow = _flow()
    existing = f"{LOGIN_RETURN_COOKIE}=/approval/{APPROVAL_ID}"
    start = await flow.start_login(_request(cookie=existing))
    assert start.status_code == 302
    assert _set_cookie(start, LOGIN_RETURN_COOKIE) is None
    state_pair = _cookie_pair(start, STATE_COOKIE)
    state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]
    result = await flow.finish_login(_request(
        f"state={state}&code=synthetic-code", f"{state_pair}; {existing}",
        path="/auth/shared/callback"))
    assert result.status_code == 302
    assert result.headers["location"] == "/approval/" + APPROVAL_ID
    cleared = _set_cookie(result, LOGIN_RETURN_COOKIE)
    assert cleared and "Max-Age=0" in cleared

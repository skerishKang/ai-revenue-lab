"""#헝거8: the consent screen's account switch POSTs JSON through the same guard.

The screen used to submit an HTML form, so the browser sent
``application/x-www-form-urlencoded`` and the central same-origin guard answered
415 ``unsupported_media_type``. The screen now sends the same POST as JSON and
then returns to the same OAuth request. These tests pin the script's shape, the
guard's unchanged decisions (form still refused, cross-origin still refused),
and the round trip back to the same client/redirect on both connector
addresses.
"""
from __future__ import annotations

from urllib.parse import parse_qs, urlencode, urlsplit

import pytest

from _support.account_selection import BASE, client_for, session
from _support.claw_static import sheet
from _support.mcp_gateway_account import account_app, setup
from _support.mcp_oauth_consent import CONSENT_SCRIPT_SHEET
from _support.mcp_oauth_flow import _params, _pkce, _register

from app.auth import SESSION_COOKIE
from app.mcp_connector_address import ConnectorAddress

CONNECTOR = "https://mcp.padiem.test"
CONNECTOR_RESOURCE = CONNECTOR + "/api/mcp"


@pytest.fixture
def ctx():
    db, owner, other, store = setup()
    return account_app(db, owner, store), owner, other


def _authorize_url(params) -> str:
    return "/oauth/authorize?" + urlencode(params)


def _sign_in(app, ui, uid) -> None:
    # A browser stores the session cookie under the response host; a domain-less
    # jar entry would survive the deletion cookie and hide the sign-out.
    token = session(app, uid)[SESSION_COOKIE]
    ui.cookies.set(SESSION_COOKIE, token, domain=urlsplit(BASE).hostname, path="/")


def _carried_next(switch_url: str) -> dict[str, list[str]]:
    query = parse_qs(urlsplit(switch_url).query)
    assert list(query) == ["next"]
    return parse_qs(urlsplit(query["next"][0]).query)


def test_consent_script_sends_the_switch_as_json_not_a_form():
    source = sheet(CONSENT_SCRIPT_SHEET)
    switch = source.split("function submitSwitchAccount", 1)[1].split(
        "function showLogin", 1)[0]
    assert 'createElement("form")' not in source
    assert "fetch(" in switch
    assert '"Content-Type": "application/json"' in switch
    assert 'body: "{}"' in switch
    assert "window.location.assign(next)" in switch


@pytest.mark.asyncio
async def test_a_form_post_is_still_refused_by_the_guard(ctx):
    app, owner, _other = ctx
    params = {"response_type": "code", "client_id": "mcpc_" + "a" * 32,
              "redirect_uri": "https://client.example/cb", "code_challenge": "c" * 43,
              "code_challenge_method": "S256", "state": "st_form"}
    async with client_for(app) as ui:
        ui.cookies.update(session(app, owner))
        form = await ui.post(
            "/oauth/switch-account", params={"next": _authorize_url(params)},
            headers={"Origin": BASE,
                     "Content-Type": "application/x-www-form-urlencoded"},
            content=b"")
        assert form.status_code == 415
        assert form.json()["error"]["code"] == "unsupported_media_type"
        # Refused before any revocation: no session-clearing cookie.
        assert "Max-Age=0" not in " ".join(form.headers.get_list("set-cookie"))


@pytest.mark.asyncio
async def test_json_switch_returns_to_the_same_request_and_signs_out(ctx):
    app, owner, _other = ctx
    params = {"response_type": "code", "client_id": "mcpc_" + "a" * 32,
              "redirect_uri": "https://client.example/cb", "code_challenge": "c" * 43,
              "code_challenge_method": "S256", "state": "st_switch"}
    authorize_url = _authorize_url(params)
    async with client_for(app) as ui:
        ui.cookies.update(session(app, owner))
        switched = await ui.post(
            "/oauth/switch-account", params={"next": authorize_url},
            json={}, headers={"Origin": BASE})
        assert switched.status_code == 302
        assert parse_qs(urlsplit(switched.headers["location"]).query) == \
            parse_qs(urlsplit(authorize_url).query)
        sets = " ".join(switched.headers.get_list("set-cookie"))
        assert SESSION_COOKIE + "=" in sets and "Max-Age=0" in sets
        # Another origin is still refused even with the JSON body.
        cross = await ui.post(
            "/oauth/switch-account", params={"next": authorize_url},
            json={}, headers={"Origin": "https://evil.example"})
        assert cross.status_code == 403
        assert cross.json()["error"]["code"] == "origin_rejected"


@pytest.mark.asyncio
async def test_switch_then_the_second_account_returns_to_the_same_request(ctx):
    app, owner, other = ctx
    async with client_for(app) as external:
        params = await _registered_params(external)
    authorize_url = _authorize_url(params)
    async with client_for(app) as ui:
        _sign_in(app, ui, owner)
        info = await ui.get("/oauth/authorize/info", params=params)
        assert info.status_code == 200, info.text
        switched = await ui.post(
            info.json()["switch_account_url"], json={}, headers={"Origin": BASE})
        assert switched.status_code == 302
        assert parse_qs(urlsplit(switched.headers["location"]).query) == \
            parse_qs(urlsplit(authorize_url).query)
        signed_out = await ui.get("/oauth/authorize/info", params=params)
        assert signed_out.status_code == 401
    async with client_for(app) as second:
        _sign_in(app, second, other)
        page = await second.get(authorize_url)
        assert page.status_code == 200
        assert "<html" in page.text.lower()
        info2 = await second.get("/oauth/authorize/info", params=params)
        assert info2.status_code == 200, info2.text
        body = info2.json()
        assert body["redirect_uri"] == params["redirect_uri"]
        assert _carried_next(body["switch_account_url"]) == \
            {key: [value] for key, value in params.items()}


async def _registered_params(external):
    registered = await _register(external)
    verifier, _ = _pkce()
    return _params(registered["client_id"], verifier)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "resource", [None, CONNECTOR_RESOURCE],
    ids=["chat_address", "connector_address"],
)
async def test_both_connector_addresses_keep_the_same_switch_round_trip(ctx, resource):
    app, owner, other = ctx
    app.state.mcp_connector_address = ConnectorAddress(CONNECTOR, True)
    async with client_for(app) as external:
        registered = await _register(external)
        verifier, _ = _pkce()
        params = _params(registered["client_id"], verifier,
                         resource=resource or BASE + "/api/mcp")
    authorize_url = _authorize_url(params)
    async with client_for(app) as ui:
        _sign_in(app, ui, owner)
        info = await ui.get("/oauth/authorize/info", params=params)
        assert info.status_code == 200, info.text
        assert info.json()["issuer"] == (CONNECTOR if resource else BASE)
        switch_url = info.json()["switch_account_url"]
        # The switch comes from the browser origin (chat), never the connector
        # host, even when the grant is for the connector's resource.
        refused = await ui.post(switch_url, json={}, headers={"Origin": CONNECTOR})
        assert refused.status_code == 403
        assert refused.json()["error"]["code"] == "origin_rejected"
        switched = await ui.post(switch_url, json={}, headers={"Origin": BASE})
        assert switched.status_code == 302
        assert parse_qs(urlsplit(switched.headers["location"]).query) == \
            parse_qs(urlsplit(authorize_url).query)
    async with client_for(app) as second:
        _sign_in(app, second, other)
        page = await second.get(authorize_url)
        assert page.status_code == 200
        assert "<html" in page.text.lower()
        info2 = await second.get("/oauth/authorize/info", params=params)
        assert info2.status_code == 200, info2.text
        carried = _carried_next(info2.json()["switch_account_url"])
        assert carried["client_id"] == [params["client_id"]]
        assert carried["redirect_uri"] == [params["redirect_uri"]]
        assert carried["resource"] == [params["resource"]]
        assert carried["state"] == [params["state"]]
"""MCP connector alias addresses: /api/mcp/<alias> is the same MCP, one address each.

An AI connector cannot be added twice under one address, so one lowercase word after
the MCP path names another address of the same server. What must hold:

* the protected-resource document and the 401 challenge name the alias address the
  request arrived on, and nothing else;
* a token is good for the address it was issued for: an alias token answers there
  and is refused on the plain address and on every other alias;
* anything that is not one lowercase word after /api/mcp is 404;
* a token still sees only its own account's PCs, at any address;
* the plain /api/mcp address keeps answering the way it always did.
"""
from __future__ import annotations

import re
from types import SimpleNamespace

import pytest

from _support.account_selection import BASE, client_for, session
from _support.mcp_gateway_account import DEVICE, Pairing, account_app, setup
from _support.mcp_oauth_flow import (
    RESOURCE, _approve, _code_from, _exchange, _params, _pkce, _register,
)

from app.direct_door import DirectDoorMiddleware
from app.mcp_connector_address import ConnectorAddress
from app.mcp_oauth_metadata import (
    alias_of, canonical_resource, normalize_resource, protected_resource_metadata,
    request_resource, served_alias, served_path,
)

CONNECTOR = "https://mcp.padiem.test"
CONNECTOR_HOST = "mcp.padiem.test"
CONNECTOR_RESOURCE = CONNECTOR + "/api/mcp"
DOOR_PORT = 8805
MCP_HEADERS = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-11-25"}
PRM = "/.well-known/oauth-protected-resource"
ASM = "/.well-known/oauth-authorization-server"
ALPHA = "alpha-1"
BETA = "beta-2"
BASE_ALPHA = BASE + "/api/mcp/" + ALPHA
CONNECTOR_ALPHA = CONNECTOR_RESOURCE + "/" + ALPHA
BAD_ALIASES = ("Upper", "has_underscore", "alpha-1/extra", "a" * 33, "alpha.1", "alpha%20one")
#: Percent-encoded control characters after an otherwise valid alias word.
CONTROL_SUFFIXES = tuple("%%%02X" % code for code in (*range(0x00, 0x20), 0x7F)) + ("%0D%0A",)


class _TwoAccountPairing:
    """One active PC per account; no account sees another's PC."""

    def __init__(self, links):
        self.links = links

    async def link_for(self, *, user_id, mesh_node_id):
        return self.links.get(user_id, {}).get(mesh_node_id)

    async def links_for_owner(self, *, user_id):
        return list(self.links.get(user_id, {}).values())


def _link(mesh_node_id, label):
    return {"mesh_node_id": mesh_node_id, "label": label, "roots": [{"path": "C:/Documents"}]}


def _system(*, connector=True, issuer_on_connector=True, door=True, pairing=None):
    db, owner, other, store = setup()
    app = account_app(db, owner, store)
    app.state.pc_device_pairing_store = pairing if pairing is not None else Pairing(owner)
    doors = {}
    if connector:
        address = ConnectorAddress(CONNECTOR, issuer_on_connector)
        app.state.mcp_connector_address = address
        doors[address.host] = address.paths()
    if door:
        app.add_middleware(DirectDoorMiddleware, port=DOOR_PORT, doors=doors)
    return app, owner, other, store


def door_client(app, host=CONNECTOR_HOST):
    import httpx

    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                             base_url="http://127.0.0.1:%d" % DOOR_PORT, headers={"Host": host})


async def _tools_list(client, token=None, *, path="/api/mcp"):
    headers = dict(MCP_HEADERS)
    if token is not None:
        headers["Authorization"] = "Bearer " + token
    return await client.post(path, headers=headers,
                             json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})


async def _tools_call(client, token, name, arguments, *, path="/api/mcp"):
    headers = {**MCP_HEADERS, "Authorization": "Bearer " + token}
    return await client.post(path, headers=headers, json={
        "jsonrpc": "2.0", "id": 2, "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    })


def _challenge(response):
    return dict(re.findall(r'([A-Za-z_]+)="([^"]*)"', response.headers["www-authenticate"]))


async def _grant(app, owner, *, register_on, token_on, resource, device_id=DEVICE):
    """Register, consent on the browser origin, and exchange the code for one resource."""
    registered = await _register(register_on)
    verifier, _ = _pkce()
    params = _params(registered["client_id"], verifier, resource=resource)
    async with client_for(app) as owner_ui:
        owner_ui.cookies.update(session(app, owner))
        approved = await _approve(owner_ui, params, device_id=device_id)
    assert approved.status_code == 200, approved.text
    code, query = _code_from(approved.json()["redirect_url"])
    exchanged = await _exchange(token_on, registered["client_id"], code, verifier, resource=resource)
    assert exchanged.status_code == 200, exchanged.text
    return {**exchanged.json(), "client_id": registered["client_id"]}, query["iss"][0]


# -- the address grammar ----------------------------------------------------


def test_only_one_lowercase_word_after_the_mcp_path_is_an_alias_address():
    settings = SimpleNamespace(public_base_url=BASE)
    assert canonical_resource(settings, alias=ALPHA) == BASE_ALPHA
    assert canonical_resource(settings, alias="Upper") is None
    assert canonical_resource(settings, alias="") is None
    assert canonical_resource(settings, alias="a" * 33) is None
    assert normalize_resource(BASE_ALPHA, settings) == BASE_ALPHA
    assert normalize_resource("https://chat.padiem.test" + "/api/mcp/" + ALPHA, settings) == BASE_ALPHA
    for bad in ("Upper", "has_underscore", "alpha.1", ALPHA + "/extra", "a" * 33):
        assert normalize_resource(BASE + "/api/mcp/" + bad, settings) is None, bad
    assert normalize_resource(BASE + "/api/mcp/", settings) is None
    assert request_resource(settings, "/api/mcp") == RESOURCE
    assert request_resource(settings, "/api/mcp/" + ALPHA) == BASE_ALPHA
    assert request_resource(settings, "/api/mcp/Upper") is None
    assert request_resource(settings, "/elsewhere") is None
    # The alias address is its own resource; it is never collapsed onto the plain one.
    assert protected_resource_metadata(settings, alias=ALPHA)["resource"] == BASE_ALPHA


# -- discovery and the 401 challenge on the browser origin -------------------


@pytest.mark.asyncio
async def test_an_alias_address_describes_itself_and_keeps_the_plain_address_as_it_was():
    app, _owner, _other, _store = _system(connector=False, door=False)
    async with client_for(app) as usual:
        plain = (await usual.get(PRM)).json()
        assert (plain["resource"], plain["authorization_servers"]) == (RESOURCE, [BASE])
        assert (await usual.get(PRM + "/api/mcp")).json() == plain
        alias = (await usual.get(PRM + "/api/mcp/" + ALPHA)).json()
        assert (alias["resource"], alias["authorization_servers"]) == (BASE_ALPHA, [BASE])
        assert alias["scopes_supported"] == plain["scopes_supported"]
        assert alias["resource_name"] == plain["resource_name"]
        assert alias["resource"] != plain["resource"]

        denied = await _tools_list(usual, path="/api/mcp/" + ALPHA)
        assert denied.status_code == 401
        assert _challenge(denied)["resource_metadata"] == BASE + PRM + "/api/mcp/" + ALPHA
        assert "resource_metadata" in _challenge(denied)
        # The plain address still points at its own document.
        plain_denied = await _tools_list(usual)
        assert _challenge(plain_denied)["resource_metadata"] == BASE + PRM
        # Another alias answers for itself.
        assert _challenge(await _tools_list(usual, path="/api/mcp/" + BETA))[
            "resource_metadata"] == BASE + PRM + "/api/mcp/" + BETA


@pytest.mark.asyncio
async def test_anything_else_after_the_mcp_path_is_not_found():
    app, _owner, _other, _store = _system(connector=False, door=False)
    async with client_for(app) as usual:
        for bad in BAD_ALIASES:
            mcp = await _tools_list(usual, path="/api/mcp/" + bad)
            assert mcp.status_code == 404, bad
            document = await usual.get(PRM + "/api/mcp/" + bad)
            assert document.status_code == 404, bad
        assert (await usual.get(PRM + "/api/mcp/")).status_code == 404
        assert (await usual.post("/api/mcp/" + ALPHA + "/more", headers=MCP_HEADERS, json={})).status_code == 404
        # The two addresses that were served before still are.
        assert (await usual.get(PRM)).status_code == 200
        assert (await usual.get(PRM + "/api/mcp")).status_code == 200


# -- tokens are bound to the address they were issued for -------------------


@pytest.mark.asyncio
async def test_a_token_for_one_alias_address_answers_there_and_nowhere_else():
    app, owner, _other, store = _system(connector=False, door=False)
    async with client_for(app) as usual:
        tokens, iss = await _grant(app, owner, register_on=usual, token_on=usual, resource=BASE_ALPHA)
        assert iss == BASE
        assert (await _tools_list(usual, tokens["access_token"], path="/api/mcp/" + ALPHA)).status_code == 200

        # The plain address is another resource and refuses the alias token.
        plain = await _tools_list(usual, tokens["access_token"])
        assert plain.status_code == 401 and _challenge(plain)["error"] == "invalid_token"
        assert _challenge(plain)["resource_metadata"] == BASE + PRM
        # So does every other alias.
        other = await _tools_list(usual, tokens["access_token"], path="/api/mcp/" + BETA)
        assert other.status_code == 401 and _challenge(other)["error"] == "invalid_token"
        assert _challenge(other)["resource_metadata"] == BASE + PRM + "/api/mcp/" + BETA

        # A token for the plain address is refused on the alias address, both ways round.
        plain_tokens, _ = await _grant(app, owner, register_on=usual, token_on=usual, resource=RESOURCE)
        refused = await _tools_list(usual, plain_tokens["access_token"], path="/api/mcp/" + ALPHA)
        assert refused.status_code == 401 and _challenge(refused)["error"] == "invalid_token"
        beta_tokens, _ = await _grant(app, owner, register_on=usual, token_on=usual,
                                      resource=BASE + "/api/mcp/" + BETA)
        assert (await _tools_list(usual, beta_tokens["access_token"], path="/api/mcp/" + BETA)).status_code == 200
        assert (await _tools_list(usual, beta_tokens["access_token"], path="/api/mcp/" + ALPHA)).status_code == 401

        # A personal token is not an address grant and keeps working on every address.
        personal = await store.issue_token(user_id=owner, device_id=DEVICE, name="personal")
        for path in ("/api/mcp", "/api/mcp/" + ALPHA, "/api/mcp/" + BETA):
            assert (await _tools_list(usual, personal["token"], path=path)).status_code == 200, path


@pytest.mark.asyncio
async def test_a_grant_is_made_and_redeemed_for_the_alias_address_it_names():
    app, owner, _other, _store = _system(connector=False, door=False)
    async with client_for(app) as usual:
        registered = await _register(usual)
        verifier, _ = _pkce()
        async with client_for(app) as owner_ui:
            owner_ui.cookies.update(session(app, owner))
            params = _params(registered["client_id"], verifier, resource=BASE_ALPHA)
            info = await owner_ui.get("/oauth/authorize/info", params=params)
            assert info.status_code == 200, info.text
            assert info.json()["resource"] == BASE_ALPHA
            assert info.json()["issuer"] == BASE
            # A resource outside the served addresses is refused at authorization.
            for bad in (BASE + "/api/mcp/Upper", "https://elsewhere.test/api/mcp",
                        BASE + "/api/mcp/" + "a" * 33):
                denied = await owner_ui.get("/oauth/authorize/info", params={
                    **params, "resource": bad})
                assert denied.status_code == 400, bad
                assert denied.json()["error"] == "invalid_target", bad
            approved = await _approve(owner_ui, params)
        assert approved.status_code == 200, approved.text
        code, query = _code_from(approved.json()["redirect_url"])
        assert query["iss"] == [BASE]
        # The code was approved for the alias address; the plain address cannot redeem it.
        crossed = await _exchange(usual, registered["client_id"], code, verifier, resource=RESOURCE)
        assert (crossed.status_code, crossed.json()["error"]) == (400, "invalid_target")
        # Nor can a second exchange mint anything: the code is already spent.
        again = await _exchange(usual, registered["client_id"], code, verifier, resource=BASE_ALPHA)
        assert again.status_code == 400


# -- the connector origin's alias addresses ---------------------------------


@pytest.mark.asyncio
async def test_the_connector_origin_answers_its_alias_addresses_with_its_own_resource_and_issuer():
    app, owner, _other, _store = _system()
    async with door_client(app) as door, client_for(app) as usual:
        document = (await door.get(PRM + "/api/mcp/" + ALPHA)).json()
        assert document["resource"] == CONNECTOR_ALPHA
        assert document["authorization_servers"] == [CONNECTOR]
        denied = await _tools_list(door, path="/api/mcp/" + ALPHA)
        assert denied.status_code == 401
        assert _challenge(denied)["resource_metadata"] == CONNECTOR + PRM + "/api/mcp/" + ALPHA
        # The plain connector address keeps its own document and challenge.
        assert (await door.get(PRM + "/api/mcp")).json()["resource"] == CONNECTOR_RESOURCE
        assert _challenge(await _tools_list(door))["resource_metadata"] == CONNECTOR + PRM

        tokens, iss = await _grant(app, owner, register_on=door, token_on=door,
                                   resource=CONNECTOR_ALPHA)
        assert iss == CONNECTOR
        assert (await _tools_list(door, tokens["access_token"], path="/api/mcp/" + ALPHA)).status_code == 200
        for client, path in ((door, "/api/mcp"), (door, "/api/mcp/" + BETA), (usual, "/api/mcp/" + ALPHA)):
            refused = await _tools_list(client, tokens["access_token"], path=path)
            assert refused.status_code == 401, path
            assert _challenge(refused)["error"] == "invalid_token", path
        # The browser origin's alias address is a different resource again.
        usual_denied = await _tools_list(usual, tokens["access_token"], path="/api/mcp/" + ALPHA)
        assert _challenge(usual_denied)["resource_metadata"] == BASE + PRM + "/api/mcp/" + ALPHA


@pytest.mark.asyncio
async def test_one_setting_leaves_the_authorization_server_on_the_browser_origin_for_aliases():
    app, owner, _other, _store = _system(issuer_on_connector=False)
    async with door_client(app) as door, client_for(app) as usual:
        document = (await door.get(PRM + "/api/mcp/" + ALPHA)).json()
        assert (document["resource"], document["authorization_servers"]) == (CONNECTOR_ALPHA, [BASE])
        tokens, iss = await _grant(app, owner, register_on=usual, token_on=usual,
                                   resource=CONNECTOR_ALPHA)
        assert iss == BASE
        assert (await _tools_list(door, tokens["access_token"], path="/api/mcp/" + ALPHA)).status_code == 200
        assert (await _tools_list(usual, tokens["access_token"], path="/api/mcp/" + ALPHA)).status_code == 401


# -- the token's PC scope does not depend on the address --------------------


@pytest.mark.asyncio
async def test_an_alias_token_sees_only_its_own_accounts_pcs():
    db, owner, other, store = setup()
    link_owner, link_other = "node//test-owner-pc", "node//test-other-pc"
    pairing = _TwoAccountPairing({
        owner: {link_owner: _link(link_owner, "Owner PC")},
        other: {link_other: _link(link_other, "Other PC")},
    })
    app = account_app(db, owner, store)
    app.state.pc_device_pairing_store = pairing
    async with client_for(app) as usual:
        mine, _ = await _grant(app, owner, register_on=usual, token_on=usual, resource=BASE_ALPHA,
                               device_id=link_owner)
        theirs, _ = await _grant(app, other, register_on=usual, token_on=usual, resource=BASE_ALPHA,
                                 device_id=link_other)
        # Each account's token works at the alias address and lists only its own PC.
        own_call = await _tools_call(usual, mine["access_token"], "pc_devices", {}, path="/api/mcp/" + ALPHA)
        assert own_call.status_code == 200, own_call.text
        own_devices = own_call.json()["result"]["structuredContent"]["devices"]
        assert [item["name"] for item in own_devices] == ["Owner PC"]
        other_call = await _tools_call(usual, theirs["access_token"], "pc_devices", {}, path="/api/mcp/" + ALPHA)
        other_devices = other_call.json()["result"]["structuredContent"]["devices"]
        assert [item["name"] for item in other_devices] == ["Other PC"]
        # Whole device identities never leave the server, and the other PC is nowhere.
        blob = own_call.text + other_call.text
        assert link_owner not in blob and link_other not in blob
        assert "Other PC" not in own_call.text and "Owner PC" not in other_call.text
        # Naming the other account's PC by its id6 is refused, not resolved.
        other_id6 = other_devices[0]["id6"]
        target = await _tools_call(usual, mine["access_token"], "pc_list",
                                   {"device": other_id6, "path": "."}, path="/api/mcp/" + ALPHA)
        outcome = target.json()["result"]["structuredContent"]
        assert outcome["status"] == "denied" and outcome["code"] == "device_not_linked", outcome


# -- the door and the app judge an alias with one function -------------------
# Both read the path routing matched (the ASGI scope's own path), so anything
# after the alias word - a line break, a tab or any other control character,
# raw or percent-encoded - is not an alias address at the door or in the app.


def test_one_function_reads_the_served_path_for_the_door_and_the_app():
    assert served_path({"path": "/api/mcp/" + ALPHA}) == "/api/mcp/" + ALPHA
    assert served_path({}) is None
    assert served_path({"path": b"/api/mcp"}) is None
    assert served_alias({"path": "/api/mcp/" + ALPHA}) == ("/api/mcp", ALPHA)
    for code in (*range(0x00, 0x20), 0x7F):
        path = "/api/mcp/" + ALPHA + chr(code)
        assert served_alias({"path": path}) is None, code
        assert alias_of(path) is None, code
        assert alias_of(PRM + path) is None, code
        assert request_resource(None, path) is None, code


@pytest.mark.asyncio
async def test_a_control_character_after_an_alias_is_not_found_in_the_app():
    app, owner, _other, _store = _system(connector=False, door=False)
    async with client_for(app) as usual:
        tokens, _ = await _grant(app, owner, register_on=usual, token_on=usual, resource=BASE_ALPHA)
        assert (await _tools_list(usual, tokens["access_token"], path="/api/mcp/" + ALPHA)).status_code == 200
        for suffix in CONTROL_SUFFIXES:
            path = "/api/mcp/" + ALPHA + suffix
            assert (await _tools_list(usual, tokens["access_token"], path=path)).status_code == 404, suffix
            assert (await _tools_list(usual, path=path)).status_code == 404, suffix
            assert (await usual.get(PRM + path)).status_code == 404, suffix
        # The plain address and the real alias still answer as before.
        assert (await _tools_list(usual)).status_code == 401
        assert (await _tools_list(usual, path="/api/mcp/" + ALPHA)).status_code == 401
        assert (await usual.get(PRM + "/api/mcp/" + ALPHA)).json()["resource"] == BASE_ALPHA
        assert (await usual.get(PRM)).status_code == 200


@pytest.mark.asyncio
async def test_a_control_character_after_an_alias_is_not_found_at_the_door():
    app, owner, _other, _store = _system()
    async with door_client(app) as door:
        tokens, _ = await _grant(app, owner, register_on=door, token_on=door, resource=CONNECTOR_ALPHA)
        assert (await _tools_list(door, tokens["access_token"], path="/api/mcp/" + ALPHA)).status_code == 200
        for suffix in CONTROL_SUFFIXES:
            path = "/api/mcp/" + ALPHA + suffix
            assert (await _tools_list(door, tokens["access_token"], path=path)).status_code == 404, suffix
            assert (await door.get(PRM + path)).status_code == 404, suffix
        assert (await _tools_list(door)).status_code == 401
        assert (await door.get(PRM + "/api/mcp/" + ALPHA)).json()["resource"] == CONNECTOR_ALPHA

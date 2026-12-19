"""#9124 - the AI connector on an address of its own, reached through the direct door.

What must hold:
* nothing changes until a deployment names the door and the connector origin;
* the door answers only the paths named for its host, and the front's signature
  check still guards every other way in;
* a grant made through the new address works there and only there, while grants
  for the old address keep working where they were made;
* one setting moves the authorization server back to the browser origin.

Every request goes through an in-process client. The one test that starts a real
server stops it and joins its thread against a deadline.
"""
from __future__ import annotations

import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from _support.account_selection import BASE, client_for, session
from _support.mcp_gateway_account import DEVICE, Pairing, account_app, setup
from _support.mcp_oauth_flow import (
    RESOURCE, _approve, _code_from, _exchange, _params, _pkce, _register,
)

from padiem_ai_core import pc_gateway

from app import local_server, mcp_gateway_transport
from app.com2_edge_middleware import EdgeProofMiddleware
from app.direct_door import (
    DOOR_LISTENING_ENV, DOOR_PORT_ENV, DOOR_SCOPE_KEY, DirectDoorMiddleware, door_port,
    listening_door_port,
)
from app.mcp_connector_address import (
    CONNECTOR_BASE_ENV, CONNECTOR_ISSUER_ENV, CONNECTOR_RESPONSE_SECONDS, ConnectorAddress,
    connector_address, response_deadline,
)
from app.mcp_oauth_metadata import (
    authorization_server_metadata, canonical_resource, normalize_resource,
    protected_resource_metadata,
)

CONNECTOR = "https://mcp.padiem.test"
CONNECTOR_HOST = "mcp.padiem.test"
CONNECTOR_RESOURCE = CONNECTOR + "/api/mcp"
DOOR_PORT = 8805
MCP_HEADERS = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-11-25"}
PRM = "/.well-known/oauth-protected-resource"
ASM = "/.well-known/oauth-authorization-server"


def _system(*, connector=True, issuer_on_connector=True, door=True):
    db, owner, _other, store = setup()
    app = account_app(db, owner, store)
    app.state.pc_device_pairing_store = Pairing(owner)
    doors = {}
    if connector:
        address = ConnectorAddress(CONNECTOR, issuer_on_connector)
        app.state.mcp_connector_address = address
        doors[address.host] = address.paths()
    if door:
        app.add_middleware(DirectDoorMiddleware, port=DOOR_PORT, doors=doors)
    return app, owner, store


def door_client(app, host=CONNECTOR_HOST):
    """What the tunnel does: the second loopback port, with the public host named."""
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                             base_url="http://127.0.0.1:%d" % DOOR_PORT, headers={"Host": host})


async def _tools_list(client, token=None, *, path="/api/mcp"):
    headers = dict(MCP_HEADERS)
    if token is not None:
        headers["Authorization"] = "Bearer " + token
    return await client.post(path, headers=headers,
                             json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})


def _challenge(response):
    return dict(re.findall(r'([A-Za-z_]+)="([^"]*)"', response.headers["www-authenticate"]))


async def _grant(app, owner, *, register_on, token_on, resource):
    """Register, consent on the browser origin, and exchange the code; returns (tokens, iss)."""
    registered = await _register(register_on)
    verifier, _ = _pkce()
    params = _params(registered["client_id"], verifier, resource=resource)
    async with client_for(app) as owner_ui:
        owner_ui.cookies.update(session(app, owner))
        approved = await _approve(owner_ui, params)
    assert approved.status_code == 200, approved.text
    code, query = _code_from(approved.json()["redirect_url"])
    exchanged = await _exchange(token_on, registered["client_id"], code, verifier, resource=resource)
    assert exchanged.status_code == 200, exchanged.text
    return {**exchanged.json(), "client_id": registered["client_id"]}, query["iss"][0]


@pytest.mark.asyncio
async def test_without_a_door_or_a_connector_origin_every_answer_is_what_it_was():
    app, owner, _store = _system(connector=False, door=False)
    settings = app.state.settings
    expected_resource = {
        "resource": BASE + "/api/mcp", "authorization_servers": [BASE],
        "scopes_supported": ["mcp:pc"], "bearer_methods_supported": ["header"],
        "resource_name": "PADIEM MCP", "resource_documentation": BASE + "/help.html#mcp",
    }
    async with client_for(app) as client:
        assert (await client.get(PRM)).json() == expected_resource
        server = (await client.get(ASM)).json()
        assert {key: server[key] for key in (
            "issuer", "authorization_endpoint", "token_endpoint", "registration_endpoint",
            "revocation_endpoint")} == {
            "issuer": BASE, "authorization_endpoint": BASE + "/oauth/authorize",
            "token_endpoint": BASE + "/oauth/token", "registration_endpoint": BASE + "/oauth/register",
            "revocation_endpoint": BASE + "/oauth/revoke"}
        denied = await _tools_list(client)
        assert denied.status_code == 401
        assert _challenge(denied)["resource_metadata"] == BASE + PRM
        tokens, iss = await _grant(app, owner, register_on=client, token_on=client, resource=RESOURCE)
        assert iss == BASE
        assert (await _tools_list(client, tokens["access_token"])).status_code == 200
        # The new address is nobody's resource here, exactly as before.
        assert (await client.get("/oauth/authorize", params=_params(
            tokens["client_id"], None, resource=CONNECTOR_RESOURCE))).status_code == 400
    assert canonical_resource(settings) == RESOURCE
    assert normalize_resource(CONNECTOR_RESOURCE, settings) is None
    assert protected_resource_metadata(settings) == expected_resource
    assert authorization_server_metadata(settings)["token_endpoint"] == BASE + "/oauth/token"
    assert not hasattr(app.state, "mcp_connector_address")


@pytest.mark.asyncio
async def test_a_door_with_no_host_named_answers_nothing_and_changes_nothing():
    app, _owner, _store = _system(connector=False)
    async with client_for(app) as usual, door_client(app) as door:
        assert (await usual.get(PRM)).json()["resource"] == RESOURCE
        assert (await _tools_list(usual)).status_code == 401
        for path in ("/api/mcp", PRM, ASM, "/oauth/token", "/", "/health"):
            refused = await door.get(path)
            assert (refused.status_code, refused.text) == (404, "Not Found"), path


@pytest.mark.asyncio
async def test_the_door_answers_only_the_paths_named_for_its_host():
    app, _owner, _store = _system()
    async with door_client(app) as door, door_client(app, host="chat.padiem.test") as other_host:
        assert (await door.get(PRM)).status_code == 200
        assert (await door.get(PRM + "/api/mcp")).status_code == 200
        assert (await door.get(ASM)).status_code == 200
        assert (await _tools_list(door)).status_code == 401
        # One alias word after the MCP path is the same endpoint and its document.
        assert (await _tools_list(door, None, path="/api/mcp/alpha-1")).status_code == 401
        assert (await door.get(PRM + "/api/mcp/alpha-1")).status_code == 200
        for path in ("/", "/health", "/api/chat", "/api/mcp/", "/api/mcp/extra/word",
                     "/api/mcp/Upper", "/api/mcp/has_underscore", "/api/mcp/" + "a" * 33,
                     "/oauth/authorize", "/oauth/authorize/info", "/api/account/mcp/tokens",
                     "/api/conversations", "/api/pc/pairings"):
            refused = await door.get(path)
            assert (refused.status_code, refused.text) == (404, "Not Found"), path
        assert (await door.post("/oauth/authorize", json={})).status_code == 404
        # The same port under any other name is closed, the right path included.
        for path in ("/api/mcp", PRM, "/oauth/token", "/api/mcp/alpha-1"):
            assert (await other_host.get(path)).status_code == 404, path


@pytest.mark.asyncio
async def test_documents_on_the_door_name_the_new_address_and_keep_consent_on_the_browser_origin():
    app, _owner, _store = _system()
    async with door_client(app) as door, client_for(app) as usual:
        resource = (await door.get(PRM)).json()
        assert (resource["resource"], resource["authorization_servers"]) == (CONNECTOR_RESOURCE, [CONNECTOR])
        assert (await door.get(PRM + "/api/mcp")).json() == resource
        server = (await door.get(ASM)).json()
        assert {key: server[key] for key in (
            "issuer", "authorization_endpoint", "token_endpoint", "registration_endpoint",
            "revocation_endpoint")} == {
            "issuer": CONNECTOR, "authorization_endpoint": BASE + "/oauth/authorize",
            "token_endpoint": CONNECTOR + "/oauth/token",
            "registration_endpoint": CONNECTOR + "/oauth/register",
            "revocation_endpoint": CONNECTOR + "/oauth/revoke"}
        assert _challenge(await _tools_list(door))["resource_metadata"] == CONNECTOR + PRM
        # The old address keeps describing itself the way it always did.
        assert (await usual.get(PRM)).json()["resource"] == RESOURCE
        assert (await usual.get(PRM)).json()["authorization_servers"] == [BASE]
        assert (await usual.get(ASM)).json()["token_endpoint"] == BASE + "/oauth/token"
        assert _challenge(await _tools_list(usual))["resource_metadata"] == BASE + PRM


@pytest.mark.asyncio
async def test_a_grant_made_through_the_new_address_works_there_and_only_there():
    app, owner, _store = _system()
    async with door_client(app) as door, client_for(app) as usual:
        tokens, iss = await _grant(app, owner, register_on=door, token_on=door,
                                   resource=CONNECTOR_RESOURCE)
        assert iss == CONNECTOR
        assert (await _tools_list(door, tokens["access_token"])).status_code == 200
        refused = await _tools_list(usual, tokens["access_token"])
        assert refused.status_code == 401 and _challenge(refused)["error"] == "invalid_token"

        refreshed = await door.post("/oauth/token", data={
            "grant_type": "refresh_token", "refresh_token": tokens["refresh_token"],
            "client_id": tokens["client_id"]})
        assert refreshed.status_code == 200, refreshed.text
        renewed = refreshed.json()["access_token"]
        assert (await _tools_list(door, tokens["access_token"])).status_code == 401
        assert (await _tools_list(door, renewed)).status_code == 200
        assert (await _tools_list(usual, renewed)).status_code == 401

        revoked = await door.post("/oauth/revoke", data={
            "token": refreshed.json()["refresh_token"], "client_id": tokens["client_id"]})
        assert revoked.status_code == 200
        assert (await _tools_list(door, renewed)).status_code == 401


@pytest.mark.asyncio
async def test_a_grant_for_the_old_address_keeps_working_there_and_a_personal_token_on_both():
    app, owner, store = _system()
    async with door_client(app) as door, client_for(app) as usual:
        tokens, iss = await _grant(app, owner, register_on=usual, token_on=usual, resource=RESOURCE)
        assert iss == BASE
        assert (await _tools_list(usual, tokens["access_token"])).status_code == 200
        refused = await _tools_list(door, tokens["access_token"])
        assert refused.status_code == 401
        assert _challenge(refused)["resource_metadata"] == CONNECTOR + PRM
        # A code is redeemed for the resource it was approved for, whichever door asks.
        registered = await _register(usual)
        verifier, _ = _pkce()
        async with client_for(app) as owner_ui:
            owner_ui.cookies.update(session(app, owner))
            approved = await _approve(owner_ui, _params(
                registered["client_id"], verifier, resource=RESOURCE))
        code, _ = _code_from(approved.json()["redirect_url"])
        crossed = await _exchange(door, registered["client_id"], code, verifier,
                                  resource=CONNECTOR_RESOURCE)
        assert (crossed.status_code, crossed.json()["error"]) == (400, "invalid_target")

        personal = await store.issue_token(user_id=owner, device_id=DEVICE, name="personal")
        for client in (usual, door):
            assert (await _tools_list(client, personal["token"])).status_code == 200


@pytest.mark.asyncio
async def test_one_setting_leaves_the_authorization_server_on_the_browser_origin():
    app, owner, _store = _system(issuer_on_connector=False)
    async with door_client(app) as door, client_for(app) as usual:
        resource = (await door.get(PRM)).json()
        assert (resource["resource"], resource["authorization_servers"]) == (CONNECTOR_RESOURCE, [BASE])
        for path in (ASM, "/oauth/token", "/oauth/register", "/oauth/revoke"):
            assert (await door.get(path)).status_code == 404, path
        assert (await usual.get(ASM)).json()["issuer"] == BASE
        tokens, iss = await _grant(app, owner, register_on=usual, token_on=usual,
                                   resource=CONNECTOR_RESOURCE)
        assert iss == BASE
        assert (await _tools_list(door, tokens["access_token"])).status_code == 200
        assert (await _tools_list(usual, tokens["access_token"])).status_code == 401


class _RejectsEverySignature:
    def verify(self, *, method, path, headers):
        return False


def _signed_app():
    async def reached(request):
        return JSONResponse({"door": request.scope.get(DOOR_SCOPE_KEY)})

    inner = Starlette(routes=[Route("/api/mcp", reached), Route("/other", reached)])
    guarded = EdgeProofMiddleware(inner, verifier=_RejectsEverySignature())
    return DirectDoorMiddleware(guarded, port=DOOR_PORT, doors={CONNECTOR_HOST: {"/api/mcp"}})


@pytest.mark.asyncio
async def test_the_fronts_signature_still_guards_every_way_in_but_the_door():
    app = _signed_app()
    async with client_for(app) as usual, door_client(app) as door, \
            door_client(app, host="other.padiem.test") as wrong_host:
        for path in ("/api/mcp", "/other"):
            assert (await usual.get(path)).status_code == 403
        # Nothing a caller sends can stand in for the port it arrived on.
        forged = await usual.get("/api/mcp", headers={
            DOOR_SCOPE_KEY: CONNECTOR_HOST, "Host": CONNECTOR_HOST})
        assert forged.status_code == 403
        admitted = await door.get("/api/mcp")
        assert (admitted.status_code, admitted.json()) == (200, {"door": CONNECTOR_HOST})
        assert (await door.get("/other")).status_code == 404
        assert (await wrong_host.get("/api/mcp")).status_code == 404


def _request(address, *, on_door):
    state = SimpleNamespace(mcp_connector_address=address)
    return SimpleNamespace(app=SimpleNamespace(state=state),
                           scope={DOOR_SCOPE_KEY: CONNECTOR_HOST} if on_door else {})


def test_a_wait_through_the_connector_origin_ends_before_the_proxy_gives_up():
    address = ConnectorAddress(CONNECTOR, True)
    capped = 1000.0 + CONNECTOR_RESPONSE_SECONDS
    assert CONNECTOR_RESPONSE_SECONDS < 125
    usual, door = _request(address, on_door=False), _request(address, on_door=True)
    # Off the connector origin a tool keeps exactly the deadline it had, or none.
    assert [response_deadline(usual, 1000.0, current) for current in (None, 1025.0, 1150.0)] == [
        None, 1025.0, 1150.0]
    assert [response_deadline(door, 1000.0, current) for current in (None, 1025.0, 1150.0)] == [
        capped, 1025.0, capped]
    assert response_deadline(_request(None, on_door=True), 1000.0, None) is None


@pytest.mark.asyncio
async def test_a_tool_call_carries_that_deadline_only_on_the_connector_origin(monkeypatch):
    app, owner, store = _system()
    seen = []

    async def recorded(request, principal, name, arguments, *, approval_id=None):
        seen.append(getattr(request.state, "mcp_response_deadline", None))
        return {"status": "completed", "output": "ok"}

    monkeypatch.setattr(mcp_gateway_transport, "dispatch_mcp_tool", recorded)
    # Whatever deadline the tool sets for itself, make it a late one.
    monkeypatch.setattr(pc_gateway, "MCP_RESPONSE_WAIT_SECONDS", 500)
    personal = await store.issue_token(user_id=owner, device_id=DEVICE, name="personal")
    call = {"jsonrpc": "2.0", "id": 7, "method": "tools/call",
            "params": {"name": "pc_devices", "arguments": {}}}
    headers = {**MCP_HEADERS, "Authorization": "Bearer " + personal["token"]}
    async with client_for(app) as usual, door_client(app) as door:
        before = time.monotonic()
        assert (await usual.post("/api/mcp", headers=headers, json=call)).status_code == 200
        assert (await door.post("/api/mcp", headers=headers, json=call)).status_code == 200
        after = time.monotonic()
    # The old address keeps the tool's own deadline, or none; the new one is capped.
    assert seen[0] is None or before + 500 <= seen[0] <= after + 500
    assert before + CONNECTOR_RESPONSE_SECONDS <= seen[1] <= after + CONNECTOR_RESPONSE_SECONDS


def test_the_connector_origin_is_read_strictly_and_is_off_when_it_names_nothing_new():
    settings = SimpleNamespace(public_base_url=BASE)
    assert connector_address({}, settings) is None
    assert connector_address({CONNECTOR_BASE_ENV: "  "}, settings) is None
    assert connector_address({CONNECTOR_BASE_ENV: BASE}, settings) is None
    assert connector_address({CONNECTOR_BASE_ENV: CONNECTOR + "/"}, settings) == ConnectorAddress(CONNECTOR, True)
    assert connector_address({CONNECTOR_BASE_ENV: "https://MCP.padiem.test",
                              CONNECTOR_ISSUER_ENV: "Chat"}, settings) == ConnectorAddress(CONNECTOR, False)
    for bad in ("http://mcp.padiem.test", CONNECTOR + "/api/mcp", CONNECTOR + ":8443",
                "https://user@mcp.padiem.test", CONNECTOR + "?x=1", "mcp.padiem.test"):
        with pytest.raises(ValueError):
            connector_address({CONNECTOR_BASE_ENV: bad}, settings)
    with pytest.raises(ValueError):
        connector_address({CONNECTOR_BASE_ENV: CONNECTOR, CONNECTOR_ISSUER_ENV: "elsewhere"}, settings)


def test_the_launcher_opens_the_door_only_when_named_and_says_so_to_its_workers(monkeypatch, capsys):
    main_port, door = _free_port(), _free_port()
    # No door named: nothing is opened, and a mark left by anything else is removed.
    env = {DOOR_LISTENING_ENV: "1234"}
    assert local_server.door_listeners("127.0.0.1", main_port, env) is None
    assert env == {} and capsys.readouterr().err == ""

    env = {DOOR_PORT_ENV: str(door)}
    listeners = local_server.door_listeners("127.0.0.1", main_port, env)
    try:
        assert [listener.getsockname()[1] for listener in listeners] == [main_port, door]
        assert env[DOOR_LISTENING_ENV] == str(door) and listening_door_port(env) == door
    finally:
        for listener in listeners:
            listener.close()
    assert door_port({DOOR_PORT_ENV: str(door)}) == door
    assert listening_door_port({}) is None and listening_door_port({DOOR_LISTENING_ENV: "x"}) is None


def test_a_door_that_cannot_be_opened_is_said_in_one_line_and_leaves_no_mark(monkeypatch, capsys):
    main_port, door = _free_port(), _free_port()
    for value, code in (("door", "invalid_port"), ("0", "invalid_port"), ("65536", "invalid_port"),
                        ("-1", "invalid_port"), (str(main_port), "same_port")):
        env = {DOOR_PORT_ENV: value, DOOR_LISTENING_ENV: "stale"}
        assert local_server.door_listeners("127.0.0.1", main_port, env) is None
        assert DOOR_LISTENING_ENV not in env
        assert capsys.readouterr().err.strip() == "CHAT_DIRECT_DOOR=UNAVAILABLE code=" + code

    opened = []
    real_listener = local_server._listener

    def door_will_not_bind(host, port):
        if port == door:
            raise OSError("address in use")
        opened.append(real_listener(host, port))
        return opened[-1]

    monkeypatch.setattr(local_server, "_listener", door_will_not_bind)
    env = {DOOR_PORT_ENV: str(door)}
    assert local_server.door_listeners("127.0.0.1", main_port, env) is None
    assert DOOR_LISTENING_ENV not in env
    assert capsys.readouterr().err.strip() == "CHAT_DIRECT_DOOR=UNAVAILABLE code=listen_failed"
    # The usual port was given back, so the ordinary start can take it.
    assert len(opened) == 1 and opened[0].fileno() == -1


def _launcher(monkeypatch, workers):
    """main() with its storage check answered and both ways of serving recorded."""
    import uvicorn

    usual, with_door = [], []

    def serve(listeners, host, port, count):
        with_door.append(([listener.getsockname()[1] for listener in listeners], host, port,
                          count, os.environ.get(DOOR_LISTENING_ENV)))
        for listener in listeners:
            listener.close()
        return 0

    monkeypatch.delenv(DOOR_LISTENING_ENV, raising=False)
    monkeypatch.setattr(local_server, "validate_worker_configuration", lambda *a, **k: workers)
    monkeypatch.setattr(local_server, "serve_listeners", serve)
    monkeypatch.setattr(uvicorn, "run", lambda *args, **kwargs: usual.append((args, kwargs)))
    return usual, with_door


def _as_it_always_started(usual, port, workers):
    ((args, kwargs),) = usual
    assert args == ("app.local_cpython:build_app",)
    # #9705 added the graceful-stop limit; every other argument is exactly what it was.
    assert set(kwargs) == {"factory", "host", "port", "workers", "server_header", "log_config",
                           "timeout_graceful_shutdown"}
    assert kwargs["timeout_graceful_shutdown"] == local_server.GRACEFUL_SHUTDOWN_SECONDS
    assert {key: kwargs[key] for key in ("factory", "host", "port", "workers", "server_header")} == {
        "factory": True, "host": "127.0.0.1", "port": port, "workers": workers,
        "server_header": False}


@pytest.mark.parametrize("workers", [1, 2])
def test_without_a_door_the_launcher_starts_as_it_always_has_whatever_the_worker_count(
        monkeypatch, capsys, workers):
    usual, with_door = _launcher(monkeypatch, workers)
    monkeypatch.delenv(DOOR_PORT_ENV, raising=False)
    assert local_server.main(["--host", "127.0.0.1", "--port", "8798", "--no-server-header"]) == 0
    _as_it_always_started(usual, 8798, workers)
    assert with_door == [] and DOOR_LISTENING_ENV not in os.environ
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("workers", [1, 2])
def test_with_a_door_named_the_launcher_hands_both_listeners_to_every_worker_count(
        monkeypatch, workers):
    main_port, door = _free_port(), _free_port()
    usual, with_door = _launcher(monkeypatch, workers)
    monkeypatch.setenv(DOOR_PORT_ENV, str(door))
    try:
        assert local_server.main(["--port", str(main_port)]) == 0
        assert usual == []
        assert with_door == [([main_port, door], "127.0.0.1", main_port, workers, str(door))]
    finally:
        os.environ.pop(DOOR_LISTENING_ENV, None)


@pytest.mark.parametrize("workers", [1, 2])
@pytest.mark.parametrize("trouble", ["not-a-port", "same-port", "will-not-bind"])
def test_a_door_that_cannot_open_never_costs_the_start(monkeypatch, capsys, workers, trouble):
    main_port, door = _free_port(), _free_port()
    usual, with_door = _launcher(monkeypatch, workers)
    monkeypatch.setenv(DOOR_PORT_ENV, {"not-a-port": "eighty", "same-port": str(main_port)}.get(
        trouble, str(door)))
    if trouble == "will-not-bind":
        real_listener = local_server._listener

        def door_will_not_bind(host, port):
            if port == door:
                raise OSError("address in use")
            return real_listener(host, port)

        monkeypatch.setattr(local_server, "_listener", door_will_not_bind)
    assert local_server.main(["--port", str(main_port)]) == 0
    _as_it_always_started(usual, main_port, workers)
    assert with_door == [] and DOOR_LISTENING_ENV not in os.environ
    assert capsys.readouterr().err.strip().startswith("CHAT_DIRECT_DOOR=UNAVAILABLE code=")


def test_the_app_installs_the_door_only_when_the_launcher_opened_it_and_never_stops(
        monkeypatch, capsys):
    from app.local_cpython import _install_direct_door

    settings = SimpleNamespace(public_base_url=BASE)

    def installed(app):
        return [item for item in app.user_middleware if item.cls is DirectDoorMiddleware]

    for name in (DOOR_PORT_ENV, DOOR_LISTENING_ENV, CONNECTOR_BASE_ENV, CONNECTOR_ISSUER_ENV):
        monkeypatch.delenv(name, raising=False)
    app = Starlette()
    _install_direct_door(app, settings)
    assert installed(app) == [] and not hasattr(app.state, "mcp_connector_address")

    # The operator's setting alone installs nothing: only an opened door does.
    monkeypatch.setenv(DOOR_PORT_ENV, "8805")
    monkeypatch.setenv(CONNECTOR_BASE_ENV, CONNECTOR)
    _install_direct_door(app, settings)
    assert installed(app) == [] and not hasattr(app.state, "mcp_connector_address")
    assert "direct_door=off ignored=" + CONNECTOR_BASE_ENV in capsys.readouterr().out

    monkeypatch.setenv(DOOR_LISTENING_ENV, "8805")
    _install_direct_door(app, settings)
    (door,) = installed(app)
    assert door.kwargs["port"] == 8805
    assert door.kwargs["doors"] == {CONNECTOR_HOST: ConnectorAddress(CONNECTOR, True).paths()}
    assert app.state.mcp_connector_address == ConnectorAddress(CONNECTOR, True)

    # An open door always has its rules, even when no host can be named on it.
    for unusable in (None, "http://mcp.padiem.test", BASE):
        bare = Starlette()
        if unusable is None:
            monkeypatch.delenv(CONNECTOR_BASE_ENV)
        else:
            monkeypatch.setenv(CONNECTOR_BASE_ENV, unusable)
        _install_direct_door(bare, settings)
        assert installed(bare)[0].kwargs == {"port": 8805, "doors": {}}
        assert not hasattr(bare.state, "mcp_connector_address")
    assert "direct_door=open hosts=0 refused=" + CONNECTOR_BASE_ENV in capsys.readouterr().out
    monkeypatch.setenv(CONNECTOR_BASE_ENV, CONNECTOR)
    monkeypatch.setenv(CONNECTOR_ISSUER_ENV, "elsewhere")
    refused = Starlette()
    _install_direct_door(refused, settings)
    assert installed(refused)[0].kwargs == {"port": 8805, "doors": {}}


def _free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def test_one_worker_serves_both_listeners_and_the_app_tells_them_apart():
    main_port, door = _free_port(), _free_port()

    async def where(request):
        return JSONResponse({"port": request.scope["server"][1],
                             "door": request.scope.get(DOOR_SCOPE_KEY)})

    inner = Starlette(routes=[Route("/api/mcp", where), Route("/other", where)])
    app = DirectDoorMiddleware(inner, port=door, doors={CONNECTOR_HOST: {"/api/mcp"}})
    listeners = local_server.door_listeners("127.0.0.1", main_port, {DOOR_PORT_ENV: str(door)})
    held = {}

    def serve():
        held["code"] = local_server.serve_listeners(
            listeners, "127.0.0.1", main_port, 1, app=app, factory=False,
            on_server=lambda server: held.setdefault("server", server))

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 30
        while not getattr(held.get("server"), "started", False):
            assert thread.is_alive() and time.monotonic() < deadline, "the server did not start"
            time.sleep(0.05)
        usual, through_door = "http://127.0.0.1:%d" % main_port, "http://127.0.0.1:%d" % door
        named = {"Host": CONNECTOR_HOST}
        with httpx.Client(timeout=10, trust_env=False) as client:
            for path in ("/other", "/api/mcp"):
                answer = client.get(usual + path, headers=named)
                assert (answer.status_code, answer.json()) == (200, {"port": main_port, "door": None})
            admitted = client.get(through_door + "/api/mcp", headers=named)
            assert (admitted.status_code, admitted.json()) == (
                200, {"port": door, "door": CONNECTOR_HOST})
            assert client.get(through_door + "/other", headers=named).status_code == 404
            assert client.get(through_door + "/api/mcp").status_code == 404
    finally:
        if "server" in held:
            held["server"].should_exit = True
        thread.join(30)
    assert not thread.is_alive()
    assert held.get("code") == 0


WORKER_APP = '''
import os

from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from app.com2_edge_middleware import EdgeProofMiddleware
from app.direct_door import DOOR_SCOPE_KEY, DirectDoorMiddleware, listening_door_port


class RejectsEverySignature:
    def verify(self, *, method, path, headers):
        return False


async def where(request):
    return JSONResponse({"pid": os.getpid(), "port": request.scope["server"][1],
                         "door": request.scope.get(DOOR_SCOPE_KEY)})


def create_app():
    inner = Starlette(routes=[Route(path, where) for path in ("/api/mcp", "/other", "/health")])
    guarded = EdgeProofMiddleware(inner, verifier=RejectsEverySignature())
    port = listening_door_port(os.environ)
    if port is None:
        return guarded
    return DirectDoorMiddleware(guarded, port=port, doors={"mcp.padiem.test": {"/api/mcp"}})
'''

# The real launcher, start to finish. Only its storage check is answered here: that
# check reads the machine's own mount table, which says nothing about the door.
WORKER_LAUNCH = '''
import sys

from app import local_server

local_server.APP = "door_workers_app_9124:create_app"
local_server.validate_worker_configuration = lambda *a, **k: local_server.worker_count()
raise SystemExit(local_server.main(["--host", "127.0.0.1", "--port", sys.argv[1], "--no-server-header"]))
'''


def _fresh_get(url, **headers):
    """One request on a connection of its own, so any worker may be the one to accept it."""
    try:
        return httpx.get(url, headers={"Connection": "close", **headers}, timeout=5, trust_env=False)
    except httpx.HTTPError:
        return None


@pytest.mark.skipif(not sys.platform.startswith("linux"),
                    reason="multi-worker is a Linux-only launcher contract (app/local_server.py:60 refuses it elsewhere)")
@pytest.mark.parametrize("door_named", [True, False])
def test_two_real_workers_share_both_listeners_and_each_keeps_the_doors_rules(tmp_path, door_named):
    main_port, door = _free_port(), _free_port()
    (tmp_path / "door_workers_app_9124.py").write_text(WORKER_APP, encoding="utf-8")
    environment = {key: value for key, value in os.environ.items()
                   if key.lower() not in ("all_proxy", "http_proxy", "https_proxy")}
    environment.pop(DOOR_LISTENING_ENV, None)
    environment.pop(DOOR_PORT_ENV, None)
    environment["PADIEM_CHAT_WORKERS"] = "2"
    if door_named:
        environment[DOOR_PORT_ENV] = str(door)
    chat_dir = str(Path(__file__).resolve().parents[1])
    environment["PYTHONPATH"] = os.pathsep.join(
        [str(tmp_path), chat_dir, environment.get("PYTHONPATH", "")])
    process = subprocess.Popen(
        [sys.executable, "-c", WORKER_LAUNCH, str(main_port)], env=environment, cwd=chat_dir,
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, encoding="utf-8")
    usual, through_door = "http://127.0.0.1:%d" % main_port, "http://127.0.0.1:%d" % door
    on_usual, on_door = set(), set()
    try:
        deadline = time.monotonic() + 90
        while len(on_usual) < 2 or (door_named and len(on_door) < 2):
            assert process.poll() is None, "the launcher exited: " + (process.stderr.read() or "")[-800:]
            assert time.monotonic() < deadline, (
                "two workers did not both answer in time: usual=%s door=%s" % (on_usual, on_door))
            # The health path needs no signature, so it shows which worker answered.
            health = _fresh_get(usual + "/health")
            if health is not None and health.status_code == 200:
                assert (health.json()["port"], health.json()["door"]) == (main_port, None)
                on_usual.add(health.json()["pid"])
            if door_named:
                admitted = _fresh_get(through_door + "/api/mcp", Host=CONNECTOR_HOST)
                if admitted is not None and admitted.status_code == 200:
                    assert (admitted.json()["port"], admitted.json()["door"]) == (door, CONNECTOR_HOST)
                    on_door.add(admitted.json()["pid"])
            time.sleep(0.02)
        if door_named:
            # The same two processes serve both listeners.
            assert on_door == on_usual
        # Asked often enough that both workers answer each of these.
        for _ in range(12):
            # The usual port still wants the front's signature, door host named or not.
            for path in ("/api/mcp", "/other"):
                unsigned = _fresh_get(usual + path, Host=CONNECTOR_HOST)
                assert unsigned is not None and unsigned.status_code == 403
            if door_named:
                for path, host in (("/other", CONNECTOR_HOST), ("/health", CONNECTOR_HOST),
                                   ("/api/mcp", "other.padiem.test")):
                    refused = _fresh_get(through_door + path, Host=host)
                    assert refused is not None and refused.status_code == 404, (path, host)
            else:
                # No door named: nothing listens there, with two workers as with one.
                assert _fresh_get(through_door + "/api/mcp", Host=CONNECTOR_HOST) is None
    finally:
        process.terminate()
        try:
            process.wait(timeout=20)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=20)
        for pid in on_usual | on_door:
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass

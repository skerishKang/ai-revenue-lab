"""#9677 reproduction with the official MCP Python SDK client.

An external AI client connected to the gateway: initialize answered 200, the
two requests after it answered 400, and the client listed no tools. These
cases drive the real gateway endpoint through the SDK's own streamable HTTP
transport, in the handshake order initialize -> notifications/initialized ->
tools/list. The app is the shared fixture (recording fakes for the store and
the executor, a fixture-only credential); nothing leaves the process.

- latest: the SDK as shipped (handshake 2025-11-25, and the modern probe);
- previous: a client that speaks 2025-06-18 and accepts only versions it
  speaks, like the SDK releases of that revision, and a client that keeps
  sending its own version in MCP-Protocol-Version (the reported pattern);
- no header: a 2025-03-26 client, which predates MCP-Protocol-Version.
"""
from __future__ import annotations

import json
import logging

import httpx2
import mcp_types as types
import pytest
from mcp import ClientSession
from mcp.client.client import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import MCPError
from mcp_types.version import HANDSHAKE_PROTOCOL_VERSIONS as SDK_HANDSHAKE

from app.mcp_gateway_transport import (
    LEGACY_PROTOCOL_VERSION as LEGACY,
    MCP_GATEWAY_PATH,
    MODERN_PROTOCOL_VERSION as MODERN,
)
from _support.mcp_gateway_transport import TOKEN, gateway, post

URL = "http://gateway.test" + MCP_GATEWAY_PATH
CLIENT_NAME = "sdk-repro-9677"
#: Header policy: send what the SDK stamps from the agreed version.
SDK_STAMP = "sdk-stamp"
#: What a client accepts from initialize, per the revision it speaks.
SPEAKS_2025_06_18 = ("2024-11-05", "2025-03-26", "2025-06-18")
SPEAKS_2025_03_26 = ("2024-11-05", "2025-03-26")

CASES = {
    "latest": {"offer": LEGACY, "accepts": SDK_HANDSHAKE, "header": SDK_STAMP},
    "previous": {"offer": "2025-06-18", "accepts": SPEAKS_2025_06_18, "header": SDK_STAMP},
    "previous-own-header": {"offer": "2025-06-18", "accepts": SDK_HANDSHAKE, "header": "2025-06-18"},
    "no-header": {"offer": "2025-03-26", "accepts": SPEAKS_2025_03_26, "header": None},
}


class _Wire:
    """Server-side view of each exchange: method, version header, status, error code."""

    def __init__(self, app):
        self.app = app
        self.log = []

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        messages, body = [], b""
        while True:
            message = await receive()
            messages.append(message)
            body += message.get("body", b"")
            if not message.get("more_body"):
                break
        headers = dict((key.decode().lower(), value.decode()) for key, value in scope["headers"])
        entry = [json.loads(body).get("method") if body else None, headers.get("mcp-protocol-version"), None, None]
        self.log.append(entry)
        replay = iter(messages)

        async def replayed():
            return next(replay, {"type": "http.disconnect"})

        async def recorded(message):
            if message["type"] == "http.response.start":
                entry[2] = message["status"]
            elif message["type"] == "http.response.body" and entry[2] >= 400 and message.get("body"):
                entry[3] = json.loads(message["body"])["error"]["code"]
            await send(message)

        await self.app(scope, replayed, recorded)


def _http(wire, header=SDK_STAMP, *, on_initialize=True):
    async def stamp(request):
        if not on_initialize and json.loads(request.content).get("method") == "initialize":
            return
        if header is None:
            request.headers.pop("mcp-protocol-version", None)
        elif header != SDK_STAMP:
            request.headers["mcp-protocol-version"] = header

    return httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=wire),
        headers={"Authorization": "Bearer " + TOKEN},
        event_hooks={"request": [stamp]},
    )


async def _handshake(app, *, offer, accepts, header, on_initialize=True):
    """ClientSession.initialize() at ``offer``, then tools/list.

    The SDK's own steps with the offered version made explicit: a client
    disconnects when the answer is not a version it speaks, so it lists no
    tools then. Returns what the client saw and the wire log.
    """
    wire = _Wire(app)
    seen = {"agreed": None, "tools": None, "error": None}
    http = _http(wire, header, on_initialize=on_initialize)
    async with http, streamable_http_client(URL, http_client=http) as (read, write):
        async with ClientSession(read, write) as session:
            result = await session.send_request(types.InitializeRequest(params=types.InitializeRequestParams(
                protocol_version=offer, capabilities=types.ClientCapabilities(),
                client_info=types.Implementation(name=CLIENT_NAME, version="1"),
            )), types.InitializeResult)
            seen["agreed"] = result.protocol_version
            if result.protocol_version in accepts:
                session.adopt(result)
                await session.send_notification(types.InitializedNotification())
                try:
                    seen["tools"] = len((await session.list_tools()).tools)
                except MCPError as exc:
                    seen["error"] = exc.code
    return seen, wire.log


def _tool_count(gateway):
    return len(post(gateway, "tools/list", version=LEGACY).json()["result"]["tools"])


@pytest.mark.parametrize("case", list(CASES))
async def test_sdk_handshake_lists_tools_at_each_served_version(gateway, case):
    spec = CASES[case]
    seen, wire = await _handshake(gateway.app, **spec)
    header = None if spec["header"] is None else spec["offer"]
    first = spec["header"] if spec["header"] not in (None, SDK_STAMP) else None
    # The agreed version is the offered one (served here), every later request
    # names it (or none), and the client lists the gateway's tools.
    assert (seen, wire) == (
        {"agreed": spec["offer"], "tools": _tool_count(gateway), "error": None},
        [["initialize", first, 200, None],
         ["notifications/initialized", header, 202, None],
         ["tools/list", header, 200, None]],
    )


@pytest.mark.parametrize("mode,expected", [
    ("legacy", [["initialize", None, 200, None],
                ["notifications/initialized", LEGACY, 202, None],
                ["tools/list", LEGACY, 200, None]]),
    ("auto", [["server/discover", MODERN, 200, None], ["tools/list", MODERN, 200, None]]),
])
async def test_stock_sdk_client_lists_tools(gateway, mode, expected):
    wire = _Wire(gateway.app)
    async with _http(wire) as http:
        async with Client(streamable_http_client(URL, http_client=http), mode=mode) as client:
            tools = await client.list_tools()
            assert client.session.protocol_version == (LEGACY if mode == "legacy" else MODERN)
    assert len(tools.tools) == _tool_count(gateway)
    assert wire.log == expected


def test_notification_under_the_agreed_modern_version_is_accepted(gateway):
    # initialize answers a per-request _meta client with the modern version, so
    # its notifications/initialized names that version. Accepted, runs nothing.
    response = post(gateway, "notifications/initialized", version=MODERN, notification=True)
    assert response.status_code == 202 and response.content == b""
    assert gateway.calls == []


async def test_unserved_versions_are_still_refused_and_logged_without_secrets(gateway, caplog):
    # A released revision this gateway does not serve gets the newest served
    # one back; a client that only speaks it disconnects. An unknown header
    # after a good handshake is refused with -32022, never let through.
    with caplog.at_level(logging.INFO, logger="app.mcp_gateway_transport"):
        old, old_wire = await _handshake(gateway.app, offer="2024-11-05", accepts=("2024-11-05",), header=SDK_STAMP)
        unknown, unknown_wire = await _handshake(
            gateway.app, offer=LEGACY, accepts=SDK_HANDSHAKE, header="2099-01-01", on_initialize=False)
        bad_json = gateway.client.post(MCP_GATEWAY_PATH, content=b"{", headers={
            "Authorization": "Bearer " + TOKEN, "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream"})
    assert old == {"agreed": LEGACY, "tools": None, "error": None}
    assert old_wire == [["initialize", None, 200, None]]
    assert unknown == {"agreed": LEGACY, "tools": None, "error": -32022}
    assert unknown_wire == [
        ["initialize", None, 200, None],
        ["notifications/initialized", "2099-01-01", 400, -32022],
        ["tools/list", "2099-01-01", 400, -32022],
    ]
    assert bad_json.status_code == 400
    # One line per 400: the reason code and the requested version only.
    refusals = [r.getMessage() for r in caplog.records if r.getMessage().startswith("mcp_gateway_400 ")]
    assert refusals == [
        "mcp_gateway_400 reason=unsupported_protocol_version version=2099-01-01",
        "mcp_gateway_400 reason=unsupported_protocol_version version=2099-01-01",
        "mcp_gateway_400 reason=parse_error version=none",
    ]
    assert TOKEN not in caplog.text
    assert CLIENT_NAME not in caplog.text

"""A second listener for callers that never pass the front (#9124).

The front proxy counts every request it forwards. Machine callers that need only a
few paths reach this host on a dedicated hostname instead, whose tunnel rule ends on
a second loopback port. This module is the app's half of that door:

* a request that arrived on the door's port is answered only when its Host is one
  this deployment named AND its path is one that host may use. Everything else is a
  plain 404, so the door never becomes a second way into the whole app;
* such a request carries scope["padiem.direct_door"] (the host it matched). The
  front's signature check stands aside for it: nothing signed it, and the port it
  arrived on is what says it came through the dedicated tunnel rule;
* a request on any other port is untouched and can never carry the mark. The port
  is read from the listening socket, not from anything the caller sends.

Who decides that there is a door: the launcher, and only the launcher. It reads
PADIEM_CHAT_DIRECT_DOOR_PORT, opens the second listener, and only then tells the
worker processes it starts which port that is (PADIEM_CHAT_DIRECT_DOOR_LISTENING).
The app installs the rules from that second name alone, so "the port is open" and
"the rules are installed" can never disagree, with one worker or several. Whenever
the door cannot be opened the launcher says so in one line and the host starts
exactly as it does without a door.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .mcp_oauth_metadata import served_alias, served_path

DOOR_SCOPE_KEY = "padiem.direct_door"
#: What the operator sets: the port the launcher should open.
DOOR_PORT_ENV = "PADIEM_CHAT_DIRECT_DOOR_PORT"
#: What the launcher sets for its workers once that port is open. Never an operator
#: setting: the launcher clears it before it decides.
DOOR_LISTENING_ENV = "PADIEM_CHAT_DIRECT_DOOR_LISTENING"

__all__ = [
    "DOOR_LISTENING_ENV", "DOOR_PORT_ENV", "DOOR_SCOPE_KEY", "DirectDoorMiddleware",
    "door_host", "door_port", "listening_door_port",
]


def _port(raw: str) -> int | None:
    if raw.isascii() and raw.isdecimal() and 1 <= int(raw) <= 65535:
        return int(raw)
    return None


def door_port(env: Mapping[str, Any]) -> int | None:
    """The port the door listens on, or None when this deployment has no door."""
    raw = str(env.get(DOOR_PORT_ENV, "") or "").strip()
    if not raw:
        return None
    port = _port(raw)
    if port is None:
        raise ValueError(DOOR_PORT_ENV + " must be a port number")
    return port


def listening_door_port(env: Mapping[str, Any]) -> int | None:
    """The door port the launcher actually opened for this process, else None."""
    return _port(str(env.get(DOOR_LISTENING_ENV, "") or "").strip())


def door_host(scope: Mapping[str, Any]) -> str | None:
    """The door host one request was admitted under, or None for every other request."""
    value = scope.get(DOOR_SCOPE_KEY)
    return value if isinstance(value, str) and value else None


def _listening_port(scope: Mapping[str, Any]) -> Any:
    server = scope.get("server")
    if isinstance(server, (tuple, list)) and len(server) == 2:
        return server[1]
    return None


def _requested_host(scope: Mapping[str, Any]) -> str:
    for name, value in scope.get("headers", ()):
        if name.lower() == b"host":
            return value.decode("latin-1").strip().lower().split(":", 1)[0]
    return ""


class DirectDoorMiddleware:
    """Admit, on one port, only the paths each named host may use."""

    def __init__(self, app, *, port: int, doors: Mapping[str, Any]):
        self.app = app
        self.port = port
        self.doors = {str(host).lower(): frozenset(paths) for host, paths in doors.items()}

    async def __call__(self, scope, receive, send):
        kind = scope.get("type")
        if kind not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        if _listening_port(scope) != self.port:
            # Not the door: the mark is this module's alone to set.
            scope.pop(DOOR_SCOPE_KEY, None)
            return await self.app(scope, receive, send)
        host = _requested_host(scope)
        path = served_path(scope)
        allowed = self.doors.get(host, ())
        # One alias word after a path this host already serves is that same path:
        # /api/mcp/<alias> is the MCP endpoint and its document, nothing more.
        alias = served_alias(scope)
        if path in allowed or (alias is not None and alias[0] in allowed):
            scope[DOOR_SCOPE_KEY] = host
            return await self.app(scope, receive, send)
        scope.pop(DOOR_SCOPE_KEY, None)
        if kind == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        await send({"type": "http.response.start", "status": 404, "headers": [
            (b"content-type", b"text/plain; charset=utf-8"), (b"cache-control", b"no-store")]})
        await send({"type": "http.response.body", "body": b"Not Found"})

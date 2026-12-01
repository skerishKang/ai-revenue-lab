"""Where MCP clients reach the connector, when that is not the browser origin (#9124).

Until now one setting named everything: the pages a person opens and the address an
AI service calls were both the public base URL. A deployment may now name a second
origin for the machine half, served on the direct door so those calls do not pass
the front. Nothing here changes while that origin is not named: every caller keeps
the address, the documents and the tokens it has today.

With a connector origin named:

* the connector, its protected-resource document and (see below) the token,
  registration and revocation endpoints answer on that origin;
* the consent page stays on the browser origin, because that is where the person's
  login lives;
* a token is good for the address it was issued for and no other: one issued for
  the old address keeps working there, and is refused on the new one.

PADIEM_MCP_CONNECTOR_ISSUER picks who the authorization server is for grants made
through the new address. "connector" (the default) names the new origin, so an AI
service never calls the browser origin. "chat" leaves the authorization server
where it is - the ordinary "resource here, authorization server there" arrangement -
for a client that will not accept the first. One value, no code change, and tokens
already issued stay valid either way.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from .direct_door import door_host
from .mcp_oauth_metadata import (
    AUTHORIZATION_SERVER_METADATA_PATH, MCP_RESOURCE_PATH, PROTECTED_RESOURCE_METADATA_PATH,
    REGISTER_PATH, REVOKE_PATH, TOKEN_PATH,
)
from .same_origin_guard import expected_browser_origin

CONNECTOR_BASE_ENV = "PADIEM_MCP_CONNECTOR_BASE_URL"
CONNECTOR_ISSUER_ENV = "PADIEM_MCP_CONNECTOR_ISSUER"
ISSUER_ON_CONNECTOR = "connector"
ISSUER_ON_CHAT = "chat"
CONNECTOR_RESPONSE_SECONDS = 110  # tier-limit-keep: 3 the proxy before this door gives up at 125 s; a longer wait is answered "still running"

__all__ = [
    "CONNECTOR_BASE_ENV", "CONNECTOR_ISSUER_ENV", "CONNECTOR_RESPONSE_SECONDS",
    "ConnectorAddress", "ISSUER_ON_CHAT", "ISSUER_ON_CONNECTOR", "configured_connector",
    "connector_address", "request_connector", "response_deadline",
]


@dataclass(frozen=True, slots=True)
class ConnectorAddress:
    origin: str
    issuer_on_connector: bool

    @property
    def host(self) -> str:
        return urlsplit(self.origin).hostname or ""

    @property
    def resource(self) -> str:
        return self.origin + MCP_RESOURCE_PATH

    def paths(self) -> frozenset[str]:
        """What this origin answers on the direct door; everything else there is 404."""
        paths = {MCP_RESOURCE_PATH, PROTECTED_RESOURCE_METADATA_PATH,
                 PROTECTED_RESOURCE_METADATA_PATH + MCP_RESOURCE_PATH}
        if self.issuer_on_connector:
            paths |= {AUTHORIZATION_SERVER_METADATA_PATH, TOKEN_PATH, REGISTER_PATH, REVOKE_PATH}
        return frozenset(paths)


def _bare_https_origin(value: str) -> str | None:
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        return None
    if (parsed.scheme != "https" or not parsed.hostname or port is not None
            or parsed.username is not None or parsed.password is not None
            or parsed.path not in ("", "/") or parsed.query or parsed.fragment):
        return None
    return "https://" + parsed.hostname.lower()


def connector_address(env: Mapping[str, Any], settings: Any) -> ConnectorAddress | None:
    """The second origin this deployment names, or None for "the one it always had"."""
    raw = str(env.get(CONNECTOR_BASE_ENV, "") or "").strip()
    if not raw:
        return None
    origin = _bare_https_origin(raw)
    if origin is None:
        raise ValueError(CONNECTOR_BASE_ENV + " must be a bare https origin")
    if origin == expected_browser_origin(settings):
        return None
    issuer = str(env.get(CONNECTOR_ISSUER_ENV, "") or ISSUER_ON_CONNECTOR).strip().lower()
    if issuer not in (ISSUER_ON_CONNECTOR, ISSUER_ON_CHAT):
        raise ValueError(CONNECTOR_ISSUER_ENV + " must be connector or chat")
    return ConnectorAddress(origin, issuer == ISSUER_ON_CONNECTOR)


def configured_connector(request) -> ConnectorAddress | None:
    """The connector origin this deployment answers for, whichever door asks."""
    address = getattr(request.app.state, "mcp_connector_address", None)
    return address if isinstance(address, ConnectorAddress) else None


def request_connector(request) -> ConnectorAddress | None:
    """The connector origin, only for a request that arrived under its own host."""
    address = configured_connector(request)
    if address is not None and door_host(request.scope) == address.host:
        return address
    return None


def response_deadline(request, started: float, current: float | None) -> float | None:
    """When one MCP call must have answered: the tool's own deadline, as it was.

    Only a call that came through the connector origin gains one it did not have,
    or has a later one brought forward; an earlier deadline always stands.
    """
    if request_connector(request) is None:
        return current
    capped = started + CONNECTOR_RESPONSE_SECONDS
    return capped if current is None or capped < current else current

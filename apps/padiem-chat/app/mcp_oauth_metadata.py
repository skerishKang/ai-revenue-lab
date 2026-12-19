"""Canonical MCP OAuth resource/issuer metadata; no request or DB dependency."""
from __future__ import annotations

import re
from urllib.parse import urlsplit

from .same_origin_guard import expected_browser_origin


MCP_RESOURCE_PATH = "/api/mcp"
PROTECTED_RESOURCE_METADATA_PATH = "/.well-known/oauth-protected-resource"
#: The path-shaped protected-resource document, as RFC 9728 inserts the path.
PROTECTED_RESOURCE_METADATA_RESOURCE_PATH = PROTECTED_RESOURCE_METADATA_PATH + MCP_RESOURCE_PATH
AUTHORIZATION_SERVER_METADATA_PATH = "/.well-known/oauth-authorization-server"
AUTHORIZE_PATH = "/oauth/authorize"
AUTHORIZE_INFO_PATH = "/oauth/authorize/info"
TOKEN_PATH = "/oauth/token"
REGISTER_PATH = "/oauth/register"
REVOKE_PATH = "/oauth/revoke"
MCP_OAUTH_SCOPE = "mcp:pc"
TOKEN_ENDPOINT_AUTH_METHODS = ("none", "client_secret_post", "client_secret_basic")

#: One connector address alias: a single lowercase word, 1-32 characters.
#: The whole grammar is this expression; nothing else is an alias address.
_MCP_ALIAS = re.compile(r"[a-z0-9-]{1,32}\Z")

#: The two served paths an alias may be attached to.
_ALIAS_BASES = (MCP_RESOURCE_PATH, PROTECTED_RESOURCE_METADATA_RESOURCE_PATH)


def _alias_under(path, base) -> str | None:
    """The alias one ``<base>/<alias>`` path names, or None for anything else."""
    if not isinstance(path, str) or not path.startswith(base + "/"):
        return None
    alias = path[len(base) + 1:]
    return alias if _MCP_ALIAS.fullmatch(alias) else None


def alias_of(path) -> tuple[str, str] | None:
    """(base path, alias) when the path is one served alias address, else None."""
    for base in _ALIAS_BASES:
        alias = _alias_under(path, base)
        if alias is not None:
            return base, alias
    return None


def served_path(scope) -> str | None:
    """The path routing matched, read from the ASGI scope (or a Request over it).

    Every alias decision reads this one value - the direct door and the app alike.
    A URL rebuilt from the scope is never used for it: rebuilding drops some
    control characters, so a path the door refuses could look like an alias there.
    """
    getter = getattr(scope, "get", None)
    path = getter("path") if callable(getter) else None
    return path if isinstance(path, str) else None


def served_alias(scope) -> tuple[str, str] | None:
    """(base path, alias) when the served path is one alias address, else None."""
    return alias_of(served_path(scope))


def resource_alias(path) -> str | None:
    """The alias one MCP address path names; None for the plain address or anything else."""
    return _alias_under(path, MCP_RESOURCE_PATH)


def _origin(settings) -> str | None:
    return expected_browser_origin(settings)


def issuer(settings) -> str | None:
    return _origin(settings)


def canonical_resource(settings, connector=None, alias=None) -> str | None:
    """The MCP server URI: the browser origin's, or a named connector origin's (#9124).

    An alias address adds one word after /api/mcp, and the resource is that
    address verbatim: a token made for one address never names another.
    """
    if connector is not None:
        base = connector.resource
    else:
        origin = _origin(settings)
        if origin is None:
            return None
        base = origin + MCP_RESOURCE_PATH
    if alias is None:
        return base
    if not isinstance(alias, str) or not _MCP_ALIAS.fullmatch(alias):
        return None
    return base + "/" + alias


def protected_resource_metadata_url(settings, connector=None, alias=None) -> str | None:
    origin = connector.origin if connector is not None else _origin(settings)
    if origin is None:
        return None
    if alias is None:
        return origin + PROTECTED_RESOURCE_METADATA_PATH
    if not isinstance(alias, str) or not _MCP_ALIAS.fullmatch(alias):
        return None
    return origin + PROTECTED_RESOURCE_METADATA_RESOURCE_PATH + "/" + alias


def _on_connector_origin(resource, connector) -> bool:
    """True when the resource is the connector origin's plain or alias address."""
    if not isinstance(resource, str):
        return False
    base = connector.resource
    return resource == base or _alias_under(resource, base) is not None


def issuer_for(resource, settings, connector=None) -> str | None:
    """Who issues a grant for one resource (#9124).

    The browser origin, as always - except for the connector origin's own resource
    (its plain address and every alias under it) when this deployment names the
    authorization server there too.
    """
    if (connector is not None and connector.issuer_on_connector
            and _on_connector_origin(resource, connector)):
        return connector.origin
    return issuer(settings)


def _named_path(path) -> bool:
    """True for the address forms one resource may be written in."""
    return (path in ("", "/", MCP_RESOURCE_PATH)
            or _alias_under(path, MCP_RESOURCE_PATH) is not None)


def _names(value, canonical) -> bool:
    try:
        parsed, target = urlsplit(value), urlsplit(canonical)
        return not (
            parsed.scheme.lower() != target.scheme
            or parsed.hostname is None
            or (parsed.hostname or "").lower() != (target.hostname or "").lower()
            or parsed.port != target.port
            or parsed.username is not None or parsed.password is not None
            or parsed.query or parsed.fragment
            or not _named_path(parsed.path)
        )
    except ValueError:
        return False


def _canonical_named(value, base: str) -> str | None:
    """The canonical resource one client-supplied value names under ``base``."""
    if not _names(value, base):
        return None
    alias = _alias_under(urlsplit(value).path, MCP_RESOURCE_PATH)
    return base + "/" + alias if alias is not None else base


def normalize_resource(value, settings, connector=None) -> str | None:
    """The canonical MCP server URI, accepting origin, /api/mcp or /api/mcp/<alias>.

    #9124: a deployment that names a connector origin answers for that resource as
    well. An absent value still means the browser origin's, as it always has. An
    alias address stays itself: it is a different resource from the plain address
    and from every other alias.
    """
    canonical = canonical_resource(settings)
    if canonical is None:
        return None
    if value is None or (isinstance(value, str) and not value.strip()):
        return canonical
    if not isinstance(value, str) or len(value) > 2048:
        return None
    named = _canonical_named(value, canonical)
    if named is not None:
        return named
    if connector is not None:
        return _canonical_named(value, connector.resource)
    return None


def request_resource(settings, path, connector=None) -> str | None:
    """The resource one request's own address names, or None for any other path."""
    if path == MCP_RESOURCE_PATH:
        return canonical_resource(settings, connector)
    alias = resource_alias(path)
    if alias is None:
        return None
    return canonical_resource(settings, connector, alias)


def _help_url(settings) -> str | None:
    origin = _origin(settings)
    return origin + "/help.html#mcp" if origin else None


def protected_resource_metadata(settings, connector=None, alias=None) -> dict:
    resource = canonical_resource(settings, connector, alias)
    return {
        "resource": resource,
        "authorization_servers": [issuer_for(resource, settings, connector)],
        "scopes_supported": [MCP_OAUTH_SCOPE],
        "bearer_methods_supported": ["header"],
        "resource_name": "PADIEM MCP",
        "resource_documentation": _help_url(settings),
    }


def authorization_server_metadata(settings, connector=None) -> dict:
    origin = _origin(settings)
    if connector is None:
        server = origin
    else:
        # #9124: named on a connector origin, the server-to-server endpoints live
        # there and only the consent page stays where the person is signed in.
        server = issuer_for(connector.resource, settings, connector)
        if origin is None or server is None:
            return {"issuer": None}
    return {
        "issuer": server,
        "authorization_endpoint": origin + AUTHORIZE_PATH,
        "token_endpoint": server + TOKEN_PATH,
        "registration_endpoint": server + REGISTER_PATH,
        "revocation_endpoint": server + REVOKE_PATH,
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": list(TOKEN_ENDPOINT_AUTH_METHODS),
        "revocation_endpoint_auth_methods_supported": list(TOKEN_ENDPOINT_AUTH_METHODS),
        "scopes_supported": [MCP_OAUTH_SCOPE],
        "authorization_response_iss_parameter_supported": True,
        "client_id_metadata_document_supported": False,
        "service_documentation": _help_url(settings),
    }


def authorization_challenge(settings, *, invalid_token: bool = False, connector=None,
                            alias: str | None = None) -> str | None:
    metadata = protected_resource_metadata_url(settings, connector, alias)
    if metadata is None:
        return None
    challenge = (
        'Bearer realm="padiem-mcp", resource_metadata="' + metadata + '", '
        'scope="' + MCP_OAUTH_SCOPE + '"'
    )
    if invalid_token:
        challenge += ', error="invalid_token"'
    return challenge

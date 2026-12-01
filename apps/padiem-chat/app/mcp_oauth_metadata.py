"""Canonical MCP OAuth resource/issuer metadata; no request or DB dependency."""
from __future__ import annotations

from urllib.parse import urlsplit

from .same_origin_guard import expected_browser_origin


MCP_RESOURCE_PATH = "/api/mcp"
PROTECTED_RESOURCE_METADATA_PATH = "/.well-known/oauth-protected-resource"
AUTHORIZATION_SERVER_METADATA_PATH = "/.well-known/oauth-authorization-server"
AUTHORIZE_PATH = "/oauth/authorize"
AUTHORIZE_INFO_PATH = "/oauth/authorize/info"
TOKEN_PATH = "/oauth/token"
REGISTER_PATH = "/oauth/register"
REVOKE_PATH = "/oauth/revoke"
MCP_OAUTH_SCOPE = "mcp:pc"
TOKEN_ENDPOINT_AUTH_METHODS = ("none", "client_secret_post", "client_secret_basic")


def _origin(settings) -> str | None:
    return expected_browser_origin(settings)


def issuer(settings) -> str | None:
    return _origin(settings)


def canonical_resource(settings, connector=None) -> str | None:
    """The MCP server URI: the browser origin's, or a named connector origin's (#9124)."""
    if connector is not None:
        return connector.resource
    origin = _origin(settings)
    return origin + MCP_RESOURCE_PATH if origin else None


def protected_resource_metadata_url(settings, connector=None) -> str | None:
    origin = connector.origin if connector is not None else _origin(settings)
    return origin + PROTECTED_RESOURCE_METADATA_PATH if origin else None


def issuer_for(resource, settings, connector=None) -> str | None:
    """Who issues a grant for one resource (#9124).

    The browser origin, as always - except for the connector origin's own resource
    when this deployment names the authorization server there too.
    """
    if (connector is not None and connector.issuer_on_connector
            and resource == connector.resource):
        return connector.origin
    return issuer(settings)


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
            or parsed.path not in ("", "/", MCP_RESOURCE_PATH)
        )
    except ValueError:
        return False


def normalize_resource(value, settings, connector=None) -> str | None:
    """The canonical MCP server URI, accepting origin or /api/mcp forms.

    #9124: a deployment that names a connector origin answers for that resource as
    well. An absent value still means the browser origin's, as it always has.
    """
    canonical = canonical_resource(settings)
    if canonical is None:
        return None
    if value is None or (isinstance(value, str) and not value.strip()):
        return canonical
    if not isinstance(value, str) or len(value) > 2048:
        return None
    if _names(value, canonical):
        return canonical
    if connector is not None and _names(value, connector.resource):
        return connector.resource
    return None


def _help_url(settings) -> str | None:
    origin = _origin(settings)
    return origin + "/help.html#mcp" if origin else None


def protected_resource_metadata(settings, connector=None) -> dict:
    resource = canonical_resource(settings, connector)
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


def authorization_challenge(settings, *, invalid_token: bool = False, connector=None) -> str | None:
    metadata = protected_resource_metadata_url(settings, connector)
    if metadata is None:
        return None
    challenge = (
        'Bearer realm="padiem-mcp", resource_metadata="' + metadata + '", '
        'scope="' + MCP_OAUTH_SCOPE + '"'
    )
    if invalid_token:
        challenge += ', error="invalid_token"'
    return challenge

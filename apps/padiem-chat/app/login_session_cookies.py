"""A Chat session cookie that authenticates nothing is removed, in every scope it can live in.

The Chat session cookie is host-only. A browser can also hold a same-named cookie that was set
with a Domain attribute (this host, or a parent of it). Both are sent together, the request-time
guard refuses the pair, and a login that only rewrites the host-only copy leaves the member
refused. So a removal here always names every one of those scopes, the answer that refuses a
dead cookie removes it, and a login removes the old copies before it sets the new one.

The scopes come from this deployment's own configured addresses, never from the Host header of
the request: what a caller sends does not decide what is written back, and a proxy that rewrites
Host cannot hide the address the browser really used.

Nothing here accepts a cookie: it only removes what the guard already refused.
"""
from __future__ import annotations

from typing import Any, Awaitable, Callable, MutableMapping

from starlette.responses import RedirectResponse, Response

from .auth import SESSION_COOKIE

_ATTRS = {"path": "/", "secure": True, "httponly": True, "samesite": "lax"}
_CHAT, _SHARED = "chat", "shared"
_SHARED_PREFIXES = (b"__Host-padiem-shared-", b"padiem_shared_refresh=")


def cookie_domains(*hosts: object) -> tuple[str, ...]:
    """The Domain values a same-named cookie can carry on these hosts: each host and its parents."""
    found: list[str] = []
    for raw in hosts:
        host = str(raw or "").strip().lower()
        host = host.split("//", 1)[-1].split("/", 1)[0].rsplit("@", 1)[-1]
        if host.startswith("["):
            continue
        host = host.split(":", 1)[0].strip(".")
        if "." not in host or host.replace(".", "").isdigit():
            continue  # a single label or an IPv4 address: a cookie cannot name it as a Domain
        labels = host.split(".")
        for start in range(len(labels) - 1):
            domain = ".".join(labels[start:])
            if domain not in found:
                found.append(domain)
    return tuple(found)


def _app_state(source: Any) -> Any:
    """The application state behind a request or an ASGI scope, or None."""
    scope = source if isinstance(source, MutableMapping) else getattr(source, "scope", None)
    # A request built without an application has no "app" key; asking the scope never raises.
    app = scope.get("app") if isinstance(scope, MutableMapping) else getattr(source, "app", None)
    return getattr(app, "state", None)


def _own_addresses(source: Any) -> tuple[Any, ...]:
    """The addresses this deployment is configured to answer on (the public one, then the parallel ones)."""
    settings = getattr(_app_state(source), "settings", None)
    return (getattr(settings, "public_base_url", None), *(getattr(settings, "public_base_urls", None) or ()))


def clear_scoped_chat_session_cookies(response: Response, source: Any) -> Response:
    """Remove the Domain-scoped copies; the host-only cookie is left to the caller."""
    for domain in cookie_domains(*_own_addresses(source)):
        response.delete_cookie(SESSION_COOKIE, domain=domain, **_ATTRS)
    return response


def clear_chat_session_cookie(response: Response, source: Any) -> Response:
    response.delete_cookie(SESSION_COOKIE, **_ATTRS)
    return clear_scoped_chat_session_cookies(response, source)


def _sets(headers: Any, prefixes: tuple[bytes, ...]) -> bool:
    return any(key.lower() == b"set-cookie" and value.startswith(prefixes) for key, value in headers)


def _kept_by_shared_caches(headers: Any) -> bool:
    """Whether a cache between this server and the browsers may keep this answer.

    A removal that such a cache replayed would sign out whoever received the copy, so it only
    rides on answers that are private to this browser or carry nothing a cache goes by.
    """
    named = {key.lower(): value.lower() for key, value in headers}
    cache_control = named.get(b"cache-control")
    if cache_control is None:
        return any(name in named for name in (b"expires", b"last-modified", b"etag"))
    return b"private" not in cache_control and b"no-store" not in cache_control


def clear_refused_cookies(response: Response, source: Any, families: tuple[str, ...]) -> Response:
    """Remove what the guard refused from the answer that refuses it."""
    if _CHAT in families:
        clear_chat_session_cookie(response, source)
    if _SHARED in families:
        from .shared_login_flow import clear_shared_cookies

        clear_shared_cookies(response)
    return response


def clearing_send(send: Callable[[MutableMapping[str, Any]], Awaitable[None]],
                  scope: MutableMapping[str, Any], families: tuple[str, ...]):
    """Add the removals to whatever answers this request.

    An answer that sets the same cookie itself (a new login) keeps its own word: a removal
    written after it would take the new cookie away. An answer a shared cache may keep is left
    as it is; the next private answer carries the removals.
    """
    removals = clear_refused_cookies(Response(), scope, families).raw_headers
    chat = [item for item in removals if item[0] == b"set-cookie"
            and item[1].startswith(SESSION_COOKIE.encode() + b"=")]
    shared = [item for item in removals if item[0] == b"set-cookie" and item not in chat]

    async def send_with_removals(message: MutableMapping[str, Any]) -> None:
        if message.get("type") == "http.response.start":
            headers = list(message.get("headers") or ())
            if not _kept_by_shared_caches(headers):
                extra = [] if _sets(headers, (SESSION_COOKIE.encode() + b"=",)) else list(chat)
                if not _sets(headers, _SHARED_PREFIXES):
                    extra += shared
                message = {**message, "headers": headers + extra}
        await send(message)

    return send_with_removals


def canonical_session_required(request: Any) -> bool:
    """Whether a Chat session of this deployment is bound to a canonical session."""
    state = _app_state(request)
    settings = getattr(state, "settings", None)
    return (getattr(state, "control_plane_identity_authority", None) is not None
            and getattr(state, "identity_shadow_store", None) is not None
            and bool(getattr(settings, "session_secret", None)))


async def issue_login_session(request: Any, user: str, access: str, refresh: str, *, verifier: Any):
    """The common login's last step: the old Chat cookies go first, then the new session.

    A deployment that binds canonical sessions ends a login with one. When it cannot be
    established the login is not finished on half a session that the PC and connector screens
    would refuse: this raises, the callback answers its retry page, and that answer removes the
    old Chat cookie, so the next attempt starts clean.
    """
    from .shared_login_flow import (
        attach_chat_default_session, clear_login_return_cookie, issue_shared_cookies,
        login_return_target,
    )

    response = RedirectResponse(login_return_target(request), status_code=302)
    clear_scoped_chat_session_cookies(response, request)
    before = len(response.raw_headers)
    canonical = await attach_chat_default_session(
        response, request, user_id=user, access=access, verifier=verifier)
    if canonical is None and canonical_session_required(request):
        raise ValueError("chat_session_not_established")
    if not _sets(response.raw_headers[before:], (SESSION_COOKIE.encode() + b"=",)):
        # No new Chat cookie on this composition: the old one must not outlive the login.
        response.delete_cookie(SESSION_COOKIE, **_ATTRS)
    issue_shared_cookies(response, access, refresh)
    return clear_login_return_cookie(response)

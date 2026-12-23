"""Read the common-login access token once per request (#261223).

One callback request verified the same freshly exchanged access token four
times: when the account mapping was resolved, when the profile was
provisioned, when the Chat default session was attached and when the allowed
session was recorded. Those are four readings of one token inside one request.

This module keeps the answer on the request's own ASGI scope, for the token
and the verifier that produced it, so the rest of that request reads it from
here instead of verifying again. Nothing leaves the request: the holder lives
on that one request's scope dict and dies with the request, a verification
failure is never kept, and the first caller still performs the real
verification where it did before. ``request.state`` is deliberately left
alone: touching it early would pin Starlette's per-request state object to a
scope dictionary that a later holder of the same scope may replace.
"""
from __future__ import annotations

import hashlib
import inspect

#: Per-request scope key holding this request's verified access claims.
_CLAIMS_SCOPE_KEY = 'padiem.shared_login_access_claims'


def _token_digest(token) -> str | None:
    if not isinstance(token, str) or not token:
        return None
    return hashlib.sha256(token.encode('utf-8')).hexdigest()


def _request_holder(request):
    scope = getattr(request, 'scope', None)
    if not isinstance(scope, dict):
        return None
    holder = scope.get(_CLAIMS_SCOPE_KEY)
    if not isinstance(holder, dict):
        holder = {}
        scope[_CLAIMS_SCOPE_KEY] = holder
    return holder


async def verified_access_claims(request, verifier, token):
    """Verify the access token once for this request and return its claims.

    The verification runs exactly where a caller asked for it the first time;
    a later caller in the same request with the same token and verifier gets
    that same answer. Different tokens or verifiers are verified on their own,
    and a failed verification raises to the caller as before without being
    kept.
    """
    digest = _token_digest(token)
    holder = _request_holder(request) if digest is not None else None
    key = (id(verifier), digest)
    if holder is not None and key in holder:
        return holder[key]
    claims = verifier.verify(token)
    if inspect.isawaitable(claims):
        claims = await claims
    if holder is not None:
        holder[key] = claims
    return claims

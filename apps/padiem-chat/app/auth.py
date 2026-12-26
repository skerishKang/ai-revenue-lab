from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlencode

from . import httpx_compat as httpx

from .config import Settings

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://www.googleapis.com/oauth2/v2/userinfo"
SESSION_COOKIE = "padiem_session"
OAUTH_STATE_COOKIE = "padiem_oauth_state"
OAUTH_STATE_MAX_AGE_SECONDS = 600
#: The only same-origin surfaces a completed Google login may continue to. An app
#: that logs in inside its own page needs the provider round trip to land back
#: there, so the continuation is one of these exact values and never a
#: caller-supplied URL: an origin, a scheme, a host, a prefix or a path under another
#: product is refused. Anything else (including absent) keeps the Chat root.
# #8312: "/admin" — the admin hub gate asks for its own screen as the
# continuation, through the same signed-state channel as the council entry.
# 2026-12-25: "/?pc_return=1" — the PC connection screen asks to come back to
# itself after a sign-in that ended. The page drops the mark as soon as it reads it.
OAUTH_RETURN_TARGETS = frozenset({"/apps/council/", "/admin", "/?pc_return=1"})
MAX_AUTH_RESPONSE_BYTES = 1024 * 1024
# Android handoff states are signed with a distinct purpose so a normal
# cookie-bound OAuth state can never be replayed as a handoff state or back.
ANDROID_HANDOFF_STATE_PURPOSE = "padiem-chat/android-handoff-state/v1"
_ANDROID_HANDOFF_ID_RE = re.compile(r"^aho_[A-Za-z0-9_-]{20,48}$")
LOVETREE_HANDOFF_STATE_PURPOSE = "padiem-chat/lovetree-handoff-state/v1"
_LOVETREE_TICKET_RE = re.compile(r"^lovt_[A-Za-z0-9_-]{16,48}$")
_LOVETREE_LOGIN_REQUEST_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
# #5225: the canonical session id minted by the Control Plane identity
# authority. The shape is the canonical contract's own bounded safe-identifier
# grammar, so a malformed claim invalidates the cookie instead of degrading
# into an unbound session.
_CANONICAL_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_PERSONA_KEY_ID_RE = re.compile(r"^pkey_[0-9a-f]{32}$")


@dataclass(frozen=True, slots=True)
class AuthError(Exception):
    status_code: int
    code: str
    user_message: str

    def __str__(self) -> str:
        return self.user_message


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64url_decode(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + padding)


def _signed_token(secret: str, purpose: str, payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    body = _b64url_encode(raw)
    key = hmac.new(secret.encode("utf-8"), purpose.encode("utf-8"), hashlib.sha256).digest()
    sig = hmac.new(key, body.encode("ascii"), hashlib.sha256).digest()
    return f"{body}.{_b64url_encode(sig)}"


def _verify_token(secret: str, purpose: str, token: str, now: int | None = None) -> dict[str, Any] | None:
    try:
        body, sig_text = token.split(".", 1)
        key = hmac.new(secret.encode("utf-8"), purpose.encode("utf-8"), hashlib.sha256).digest()
        expected = hmac.new(key, body.encode("ascii"), hashlib.sha256).digest()
        supplied = _b64url_decode(sig_text)
        if not hmac.compare_digest(expected, supplied):
            return None
        payload = json.loads(_b64url_decode(body).decode("utf-8"))
        if not isinstance(payload, dict):
            return None
        exp = payload.get("exp")
        if not isinstance(exp, int) or exp < (int(time.time()) if now is None else now):
            return None
        return payload
    except (ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError, base64.binascii.Error):
        return None


@dataclass(frozen=True, slots=True)
class SessionClaims:
    """The server-verified claims of one signed Padiem session cookie.

    ``user_id`` is the product user the cookie authenticates.  ``canonical_session_id``
    is the id of the canonical Control Plane session that was established for
    exactly that login.  It is the handle a logout revokes, so it is present on
    every session minted while the canonical identity authority is bound.
    """

    user_id: str
    canonical_session_id: str | None
    # When this session was minted. ``None`` for a cookie minted before the
    # claim existed; a surface that needs a *recent* login treats that as stale
    # rather than guessing, so an old cookie can never satisfy it.
    issued_at: int | None = None
    # #9377: the persona key this session was opened with; None for an ordinary login.
    persona_key_id: str | None = None


def create_session_token(
    settings: Settings,
    user_id: str,
    now: int | None = None,
    *,
    canonical_session_id: str | None = None,
    persona_key_id: str | None = None,
) -> str:
    if not settings.session_secret:
        raise AuthError(503, "auth_unavailable", "로그인을 현재 사용할 수 없습니다.")
    issued = int(time.time()) if now is None else now
    payload: dict[str, Any] = {
        "v": 1, "uid": user_id, "iat": issued,
        "exp": issued + settings.session_max_age_seconds,
    }
    if canonical_session_id is not None:
        payload["sid"] = canonical_session_id
    if persona_key_id is not None:
        payload["pk"] = persona_key_id
    return _signed_token(
        settings.session_secret,
        "padiem-chat/session/v1",
        payload,
    )


def decode_session_claims(
    settings: Settings,
    token: str | None,
    now: int | None = None,
) -> SessionClaims | None:
    """Decode the signed session cookie into its verified claims.

    The signature and the expiry are the only offline authority, exactly as
    before.  The optional ``sid`` claim is the canonical Control Plane session
    this login established; it is verified for shape here and its liveness is
    resolved from the canonical authority by the request-time session guard.
    A malformed ``sid`` invalidates the whole token instead of degrading it
    into an unbound session.
    """

    if not token or not settings.session_secret:
        return None
    payload = _verify_token(settings.session_secret, "padiem-chat/session/v1", token, now=now)
    if not payload or payload.get("v") != 1:
        return None
    uid = payload.get("uid")
    if not isinstance(uid, str) or not uid.startswith("usr_") or len(uid) > 80:
        return None
    iat = payload.get("iat")
    if iat is not None and (type(iat) is not int or iat < 0):
        return None
    pk = payload.get("pk")
    if pk is not None and (not isinstance(pk, str) or not _PERSONA_KEY_ID_RE.fullmatch(pk)):
        return None
    sid = payload.get("sid")
    if sid is None:
        return SessionClaims(user_id=uid, canonical_session_id=None, issued_at=iat, persona_key_id=pk)
    if not isinstance(sid, str) or not _CANONICAL_SESSION_ID_RE.fullmatch(sid):
        return None
    return SessionClaims(user_id=uid, canonical_session_id=sid, issued_at=iat, persona_key_id=pk)


def decode_session_token(settings: Settings, token: str | None, now: int | None = None) -> str | None:
    claims = decode_session_claims(settings, token, now=now)
    return claims.user_id if claims is not None else None


# Internal audit H2 (2026-11-10): on an authority-backed deployment every login
# mints its session cookie with a canonical session id. A cookie without one is
# a compatibility session minted before that rule, and it keeps authenticating
# only through a 7-day transition window that ends at this fixed date; the
# request-time session guard refuses such cookies afterwards. A deployment
# without the canonical authority never applies the cutoff.
SIDELESS_SESSION_ACCEPTED_UNTIL = datetime(2026, 11, 18, 23, 59, 59, tzinfo=timezone.utc)


def sidless_session_cutoff_passed(now: int | None = None) -> bool:
    """Whether the transition window for cookies without a canonical session id has ended."""

    moment = int(time.time()) if now is None else int(now)
    return moment >= int(SIDELESS_SESSION_ACCEPTED_UNTIL.timestamp())


def oauth_return_target(value: object) -> str | None:
    """The exact allowlisted continuation, or None. Never derived from a host."""
    return value if isinstance(value, str) and value in OAUTH_RETURN_TARGETS else None


def create_oauth_state(
    settings: Settings, now: int | None = None, return_to: str | None = None
) -> tuple[str, str]:
    if not settings.session_secret:
        raise AuthError(503, "auth_unavailable", "로그인을 현재 사용할 수 없습니다.")
    issued = int(time.time()) if now is None else now
    state = secrets.token_urlsafe(24)
    payload: dict[str, Any] = {"v": 1, "state": state, "exp": issued + OAUTH_STATE_MAX_AGE_SECONDS}
    target = oauth_return_target(return_to)
    if target is not None:
        payload["rt"] = target
    signed = _signed_token(
        settings.session_secret,
        "padiem-chat/oauth-state/v1",
        payload,
    )
    return state, signed


def verified_oauth_return_target(
    settings: Settings, cookie_token: str | None, now: int | None = None
) -> str:
    """Where the verified login continues. The value only ever comes from this
    Worker's own signed state cookie, so a request cannot aim the redirect."""
    if not cookie_token or not settings.session_secret:
        return "/"
    payload = _verify_token(
        settings.session_secret, "padiem-chat/oauth-state/v1", cookie_token, now=now
    )
    if not payload or payload.get("v") != 1:
        return "/"
    return oauth_return_target(payload.get("rt")) or "/"


def verify_oauth_state(settings: Settings, query_state: str | None, cookie_token: str | None, now: int | None = None) -> bool:
    if not query_state or not cookie_token or not settings.session_secret:
        return False
    payload = _verify_token(settings.session_secret, "padiem-chat/oauth-state/v1", cookie_token, now=now)
    if not payload or payload.get("v") != 1:
        return False
    expected = payload.get("state")
    return isinstance(expected, str) and secrets.compare_digest(expected, query_state)


def is_android_handoff_id(value: object) -> bool:
    return isinstance(value, str) and _ANDROID_HANDOFF_ID_RE.fullmatch(value) is not None


def create_android_handoff_state(settings: Settings, handoff_id: str, now: int | None = None) -> str:
    """Sign the OAuth state for a handoff completed in the external browser.

    The external browser never holds the initiating WebView's state cookie, so
    this state carries its verifiable authority in the signed value itself. The
    state only binds the OAuth callback to a handoff row; it never authenticates
    a user or grants a session.
    """
    if not settings.session_secret:
        raise AuthError(503, "auth_unavailable", "로그인을 현재 사용할 수 없습니다.")
    if not is_android_handoff_id(handoff_id):
        raise AuthError(400, "invalid_android_handoff", "로그인 요청을 확인할 수 없습니다.")
    issued = int(time.time()) if now is None else now
    return _signed_token(
        settings.session_secret,
        ANDROID_HANDOFF_STATE_PURPOSE,
        {"v": 1, "hid": handoff_id, "exp": issued + OAUTH_STATE_MAX_AGE_SECONDS},
    )


def verify_android_handoff_state(settings: Settings, state: str | None, now: int | None = None) -> str | None:
    if not state or not settings.session_secret:
        return None
    payload = _verify_token(settings.session_secret, ANDROID_HANDOFF_STATE_PURPOSE, state, now=now)
    if not payload or payload.get("v") != 1:
        return None
    handoff_id = payload.get("hid")
    return handoff_id if is_android_handoff_id(handoff_id) else None


def is_lovetree_ticket(value: object) -> bool:
    return isinstance(value, str) and _LOVETREE_TICKET_RE.fullmatch(value) is not None


def is_lovetree_login_request(value: object) -> bool:
    """LoveTree's own OAuth state value: opaque, bounded, and never an identity."""
    return isinstance(value, str) and _LOVETREE_LOGIN_REQUEST_RE.fullmatch(value) is not None


def create_lovetree_handoff_state(
    settings: Settings, ticket_id: str, login_request: str, now: int | None = None
) -> str:
    """Sign the OAuth state for a LoveTree login handed to the existing Google flow.

    Like the Android handoff state, this binds one OAuth callback to one pending row and
    authenticates nobody. It carries the LoveTree login request so the return leg can
    hand back exactly what that request started with; the row itself keeps only its
    digest.
    """
    if not settings.session_secret:
        raise AuthError(503, "auth_unavailable", "로그인을 현재 사용할 수 없습니다.")
    if not is_lovetree_ticket(ticket_id):
        raise AuthError(400, "invalid_lovetree_handoff", "로그인 요청을 확인할 수 없습니다.")
    if not is_lovetree_login_request(login_request):
        raise AuthError(400, "invalid_lovetree_login_request", "로그인 요청을 확인할 수 없습니다.")
    issued = int(time.time()) if now is None else now
    return _signed_token(
        settings.session_secret,
        LOVETREE_HANDOFF_STATE_PURPOSE,
        {"v": 1, "tid": ticket_id, "lr": login_request, "exp": issued + OAUTH_STATE_MAX_AGE_SECONDS},
    )


def verify_lovetree_handoff_state(
    settings: Settings, state: str | None, now: int | None = None
) -> tuple[str, str] | None:
    if not state or not settings.session_secret:
        return None
    payload = _verify_token(settings.session_secret, LOVETREE_HANDOFF_STATE_PURPOSE, state, now=now)
    if not payload or payload.get("v") != 1:
        return None
    ticket_id = payload.get("tid")
    login_request = payload.get("lr")
    if not is_lovetree_ticket(ticket_id) or not is_lovetree_login_request(login_request):
        return None
    return ticket_id, login_request


def session_cookie_kwargs(settings: Settings) -> dict[str, Any]:
    # #5115: the Secure flag is deployment-owned (settings.cookie_secure).
    # The Cloudflare deployment keeps True behind its TLS edge; the COM2
    # loopback HTTP runtime sets False so a session survives on the native
    # CPython server.
    return {
        "httponly": True,
        "secure": settings.cookie_secure,
        "samesite": "lax",
        "path": "/",
        "max_age": settings.session_max_age_seconds,
    }


def oauth_state_cookie_kwargs() -> dict[str, Any]:
    return {
        "httponly": True,
        "secure": True,
        "samesite": "lax",
        "path": "/",
        "max_age": OAUTH_STATE_MAX_AGE_SECONDS,
    }


class GoogleOAuthClient:
    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None):
        self.settings = settings
        self.transport = transport

    @property
    def redirect_uri(self) -> str:
        if not self.settings.public_base_url:
            raise AuthError(503, "auth_unavailable", "로그인을 현재 사용할 수 없습니다.")
        return self.settings.public_base_url.rstrip("/") + "/auth/google/callback"

    def redirect_uri_for_bridge(self, bridge_origin: str | None) -> str:
        """Resolve the redirect URI for a request that arrived through the B66 bridge.

        The B66 Pages worker stamps its own origin in X-B66-Origin. That value is
        honored only when it exactly equals the configured B66 base URL; anything
        else keeps the canonical redirect URI.
        """
        candidate = (bridge_origin or "").strip().rstrip("/")
        b66_base = (self.settings.b66_quote_base_url or "").strip().rstrip("/")
        if candidate and b66_base and candidate == b66_base:
            return b66_base + "/api/padiem/auth/google/callback"
        return self.redirect_uri

    def authorization_url(self, state: str, bridge_origin: str | None = None) -> str:
        if not self.settings.google_client_id:
            raise AuthError(503, "auth_unavailable", "로그인을 현재 사용할 수 없습니다.")
        params = {
            "client_id": self.settings.google_client_id,
            "redirect_uri": self.redirect_uri_for_bridge(bridge_origin),
            "response_type": "code",
            "scope": "openid email profile",
            "state": state,
            "include_granted_scopes": "true",
        }
        return GOOGLE_AUTH_URL + "?" + urlencode(params)

    async def _bounded_json(self, response: httpx.Response) -> dict[str, Any]:
        raw = bytearray()
        async for chunk in response.aiter_bytes():
            if len(raw) + len(chunk) > MAX_AUTH_RESPONSE_BYTES:
                raise AuthError(502, "auth_provider_error", "Google 로그인 응답을 확인하지 못했습니다.")
            raw.extend(chunk)
        if response.status_code < 200 or response.status_code >= 300:
            raise AuthError(502, "auth_provider_error", "Google 로그인에 연결하지 못했습니다.")
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise AuthError(502, "auth_provider_error", "Google 로그인 응답을 확인하지 못했습니다.") from exc
        if not isinstance(data, dict):
            raise AuthError(502, "auth_provider_error", "Google 로그인 응답을 확인하지 못했습니다.")
        return data

    async def exchange_code(self, code: str, bridge_origin: str | None = None) -> str:
        if not self.settings.google_client_id or not self.settings.google_client_secret:
            raise AuthError(503, "auth_unavailable", "로그인을 현재 사용할 수 없습니다.")
        redirect_uri = self.redirect_uri_for_bridge(bridge_origin)
        timeout = httpx.Timeout(15.0, connect=8.0)
        try:
            async with httpx.AsyncClient(transport=self.transport, timeout=timeout, follow_redirects=False) as client:
                async with client.stream(
                    "POST",
                    GOOGLE_TOKEN_URL,
                    data={
                        "client_id": self.settings.google_client_id,
                        "client_secret": self.settings.google_client_secret,
                        "code": code,
                        "grant_type": "authorization_code",
                        "redirect_uri": redirect_uri,
                    },
                ) as response:
                    data = await self._bounded_json(response)
        except AuthError:
            raise
        except httpx.HTTPError as exc:
            raise AuthError(502, "auth_provider_error", "Google 로그인에 연결하지 못했습니다.") from exc
        token = data.get("access_token")
        if not isinstance(token, str) or not token:
            raise AuthError(502, "auth_provider_error", "Google 로그인 응답을 확인하지 못했습니다.")
        return token

    async def fetch_userinfo(self, access_token: str) -> dict[str, str]:
        timeout = httpx.Timeout(15.0, connect=8.0)
        try:
            async with httpx.AsyncClient(transport=self.transport, timeout=timeout, follow_redirects=False) as client:
                async with client.stream(
                    "GET",
                    GOOGLE_USERINFO_URL,
                    headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
                ) as response:
                    data = await self._bounded_json(response)
        except AuthError:
            raise
        except httpx.HTTPError as exc:
            raise AuthError(502, "auth_provider_error", "Google 사용자 정보를 확인하지 못했습니다.") from exc
        subject = data.get("id")
        email = data.get("email")
        verified = data.get("verified_email")
        name = data.get("name")
        picture = data.get("picture")
        if not isinstance(subject, str) or not subject or not isinstance(email, str) or not email or verified is not True:
            raise AuthError(403, "auth_identity_unverified", "확인된 Google 계정으로 로그인해 주세요.")
        return {
            "subject": subject[:255],
            "email": email[:320],
            "name": name[:160] if isinstance(name, str) else "",
            "picture": picture[:1000] if isinstance(picture, str) else "",
        }

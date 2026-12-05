"""Signed mail port for the shared login's optional email confirmation (#7679).

After an email signup padiem-auth may ask Chat to mail one "is this address
yours" link. Chat owns the mail channel and nothing else here: it mints the
link, hands it to the existing transactional delivery and answers with a
digest of the token. No row is written and the token is never logged or
returned; padiem-auth keeps the digest and decides what a confirmed address
means. The route does not exist unless its own switch is on.
"""
from __future__ import annotations

import hashlib
import json
import logging
import secrets
import time
import uuid

from starlette.responses import JSONResponse

from . import httpx_compat as httpx

from .bounded_request_body import RequestBodyTooLarge, read_bounded_request_body
from .password_auth import PasswordAuthError, normalize_email
from .password_reset import PASSWORD_RESET_TOKEN_BYTES
from .password_rpc import _consume_service_id, _verify_service_proof
from .persona_key_store import ACCOUNT_RE

EMAIL_CONFIRMATION_PATH = "/internal/email-confirmation/send"
PERSONA_KEY_STATUS_PATH = "/internal/email-confirmation/persona-key-status"
PERSONA_KEY_CONFIRM_PATH = "/internal/email-confirmation/persona-key"
PERSONA_KEY_CONFIRM_URL = "https://auth.padiem.net" + PERSONA_KEY_CONFIRM_PATH
_PERSONA_STATUS_BODY_BYTES = 512  # tier-limit-keep: 1 #9378 signed account-id request bound
_PERSONA_CONFIRM_TIMEOUT_SECONDS = 5.0  # tier-limit-keep: 3 #9378 adoption response bound
CONFIRMATION_LINK = "https://auth.padiem.net/email/confirm#token="
_DIGEST_DOMAIN = "padiem-email-confirmation:v1\0"
_LOG = logging.getLogger(__name__)

_MAIL = {
    "ko": (
        "[PADIEM] 이메일 확인",
        "안녕하세요.\n\n"
        "이 이메일로 PADIEM 계정에 가입하셨습니다.\n"
        "본인이 맞으면 아래 링크를 열고 버튼을 눌러 주세요.\n\n"
        "{link}\n\n"
        "- 누르지 않아도 계정은 그대로 쓸 수 있습니다.\n"
        "- 이 링크는 7일 동안 한 번만 쓸 수 있습니다.\n"
        "- 가입한 적이 없으면 이 메일을 무시해 주세요.\n",
    ),
    "en": (
        "[PADIEM] Confirm your email",
        "Hello.\n\n"
        "A PADIEM account was created with this email address.\n"
        "If that was you, open the link below and press the button.\n\n"
        "{link}\n\n"
        "- Your account keeps working even if you do not.\n"
        "- The link works once, for 7 days.\n"
        "- If you did not sign up, please ignore this message.\n",
    ),
}


def confirmation_token_digest(token: str) -> str:
    """The digest padiem-auth stores and recomputes when the link is used."""
    return hashlib.sha256((_DIGEST_DOMAIN + token).encode("utf-8")).hexdigest()


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status,
                        headers={"cache-control": "no-store"})


def _answer(value: dict) -> JSONResponse:
    return JSONResponse(value, headers={"cache-control": "no-store"})


async def email_confirmation_rpc(request) -> JSONResponse:
    settings = getattr(request.app.state, "settings", None)
    secret = getattr(settings, "password_rpc_secret", None)
    store = getattr(request.app.state, "history_store", None)
    if (getattr(settings, "email_confirmation_enabled", False) is not True
            or request.url.path != EMAIL_CONFIRMATION_PATH
            or not isinstance(secret, str) or len(secret) < 32 or store is None):
        return _error(404, "not_found", "not found")
    if request.method != "POST":
        return _error(405, "method_not_allowed", "method not allowed")
    try:
        body = await read_bounded_request_body(request, max_bytes=512)
    except RequestBodyTooLarge:
        return _error(401, "unauthorized", "unauthorized")
    verified = _verify_service_proof(headers=request.headers, path=request.url.path, body=body,
                                     secret=secret, now_epoch=int(time.time()))
    if verified is None:
        return _error(401, "unauthorized", "unauthorized")
    try:
        if not await _consume_service_id(store, verified["service_id"], verified["at"]):
            return _error(409, "rpc_replay_detected", "replayed service id")
    except Exception:
        _LOG.warning("email_confirmation reason=storage_failed")
        return _error(503, "email_confirmation_unavailable", "confirmation mail unavailable")
    payload = verified["payload"]
    if (not isinstance(payload, dict) or set(payload) != {"email", "lang", "product_user_id"}
            or not isinstance(payload["email"], str)
            or not isinstance(payload["lang"], str) or payload["lang"] not in _MAIL
            or not isinstance(payload["product_user_id"], str)
            or ACCOUNT_RE.fullmatch(payload["product_user_id"]) is None):
        return _error(400, "invalid_request", "invalid request body")
    try:
        email = normalize_email(payload["email"])
    except PasswordAuthError:
        return _error(400, "invalid_request", "invalid request body")
    persona_keys = getattr(request.app.state, "persona_key_store", None)
    if persona_keys is None:
        _LOG.warning("email_confirmation reason=persona_key_store_unavailable")
        return _answer({"ok": False})
    try:
        has_persona_key = await persona_keys.has_key_for_ai_customer(payload["product_user_id"])
    except Exception:
        _LOG.warning("email_confirmation reason=persona_key_check_failed")
        return _answer({"ok": False})
    if has_persona_key is True:
        return _answer({"ok": False})
    delivery = getattr(request.app.state, "password_reset_delivery", None)
    if delivery is None:
        _LOG.warning("email_confirmation reason=delivery_unconfigured")
        return _answer({"ok": False})
    token = secrets.token_urlsafe(PASSWORD_RESET_TOKEN_BYTES)
    subject, text = _MAIL[payload["lang"]]
    try:
        sent = await delivery.send(to=email, subject=subject, text=text.format(link=CONFIRMATION_LINK + token))
    except Exception:
        sent = False
    if not sent:
        _LOG.warning("email_confirmation reason=delivery_failed")
        return _answer({"ok": False})
    # Only the digest leaves this function; the link exists in the mail alone.
    return _answer({"ok": True, "token_digest": confirmation_token_digest(token)})


async def persona_key_status_rpc(request) -> JSONResponse:
    """Signed server answer used by padiem-auth before it adopts this identity.

    This internal check is independent of the public mail switch. The signed
    path and body decide which account is inspected, so a forwarded Host/URL
    cannot attach a confirmation to another account. A missing/revoked key or
    an administrator never proves the address.
    """
    settings = getattr(request.app.state, "settings", None)
    secret = getattr(settings, "password_rpc_secret", None)
    store = getattr(request.app.state, "history_store", None)
    keys = getattr(request.app.state, "persona_key_store", None)
    if (request.url.path != PERSONA_KEY_STATUS_PATH or not isinstance(secret, str)
            or len(secret) < 32 or store is None or keys is None):
        return _error(404, "not_found", "not found")
    if request.method != "POST":
        return _error(405, "method_not_allowed", "method not allowed")
    try:
        body = await read_bounded_request_body(request, max_bytes=_PERSONA_STATUS_BODY_BYTES)
    except RequestBodyTooLarge:
        return _error(401, "unauthorized", "unauthorized")
    verified = _verify_service_proof(headers=request.headers, path=request.url.path, body=body,
                                     secret=secret, now_epoch=int(time.time()))
    if verified is None:
        return _error(401, "unauthorized", "unauthorized")
    try:
        if not await _consume_service_id(store, verified["service_id"], verified["at"]):
            return _error(409, "rpc_replay_detected", "replayed service id")
        payload = verified["payload"]
        if (not isinstance(payload, dict) or set(payload) != {"product_user_id"}
                or not isinstance(payload["product_user_id"], str)
                or ACCOUNT_RE.fullmatch(payload["product_user_id"]) is None):
            return _error(400, "invalid_request", "invalid request body")
        row = await keys.live_persona_key_identity(payload["product_user_id"])
    except Exception:
        _LOG.warning("persona_key_status reason=store_failed")
        return _error(503, "persona_key_status_unavailable", "persona key status unavailable")
    if (row is None or not isinstance(row.get("credential_epoch"), str) or not row["credential_epoch"]
            or not isinstance(row.get("email"), str) or not row["email"]):
        return _error(403, "persona_key_account_not_ai_customer", "persona key account refused")
    try:
        email = normalize_email(row["email"])
    except PasswordAuthError:
        return _error(403, "persona_key_account_not_ai_customer", "persona key account refused")
    return _answer({"ok": True, "email": email, "credential_epoch": row["credential_epoch"]})


class PersonaEmailConfirmationError(RuntimeError):
    """Closed failure: no URL, account, response body, proof or secret is retained."""


async def confirm_persona_key_email(state, product_user_id: str) -> dict:
    """Ask padiem-auth to verify this freshly issued key and adopt the address.

    The caller revokes the just-issued key on every exception. This prevents a
    successful key file/HTTP response from leaving an unconfirmed live key when
    the independent authority could not complete its side of the contract.
    """
    settings = getattr(state, "settings", None)
    rpc_secret = getattr(settings, "password_rpc_secret", None)
    admin_secret = getattr(settings, "auth_admin_secret", None)
    if (not isinstance(rpc_secret, str) or len(rpc_secret) < 32
            or not isinstance(admin_secret, str) or len(admin_secret) < 32):
        raise PersonaEmailConfirmationError("persona_email_confirmation_unavailable")
    body = json.dumps({"product_user_id": product_user_id}, separators=(",", ":")).encode("utf-8")
    at = int(time.time())
    service_id = str(uuid.uuid4())
    signed = b"\n".join((b"v2", b"POST", PERSONA_KEY_CONFIRM_PATH.encode("utf-8"),
                         str(at).encode("ascii"), service_id.encode("utf-8"), body))
    import hmac
    headers = {
        "content-type": "application/json",
        "accept": "application/json",
        "authorization": "Bearer " + admin_secret,
        "x-padiem-service-at": str(at),
        "x-padiem-service-id": service_id,
        "x-padiem-service-proof": "v2=" + hmac.new(
            rpc_secret.encode("utf-8"), signed, hashlib.sha256).hexdigest(),
    }
    try:
        transport = getattr(state, "persona_email_confirmation_transport", None)
        if callable(transport):
            response = await transport(url=PERSONA_KEY_CONFIRM_URL, method="POST",
                                       path=PERSONA_KEY_CONFIRM_PATH, body=body, headers=headers)
        else:
            async with httpx.AsyncClient(
                    timeout=_PERSONA_CONFIRM_TIMEOUT_SECONDS, follow_redirects=False) as client:
                response = await client.post(PERSONA_KEY_CONFIRM_URL, content=body, headers=headers)
        data = response.json() if response.status_code == 200 else None
    except Exception as exc:
        raise PersonaEmailConfirmationError("persona_email_confirmation_failed") from exc
    if (response.status_code != 200 or not isinstance(data, dict) or data.get("ok") is not True
            or data.get("updated") not in (0, 1)):
        raise PersonaEmailConfirmationError("persona_email_confirmation_failed")
    return data

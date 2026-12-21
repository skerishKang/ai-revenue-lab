"""Authenticated host→Chat-Worker RPC for the private STT lane (#7228 recovery).

The COM2 Chat host has no Service Binding to ``padiem-voice-stt`` — only the
Cloudflare Chat Worker does (``VOICE_STT_SERVICE`` in wrangler.toml). The host
therefore fills ``app.state.voice_stt_transport`` with a transport that calls
THIS receiver over the same v2 service-proof RPC surface the other host
lanes already use (``app/local_service_bridge.py``), and this receiver answers
from the Worker's own service-binding transport. The STT Worker keeps zero new
HTTPS ingress: it is still reached only through the existing binding.

Contract (the password_rpc receiver shape, one dedicated secret):

    PADIEM_CHAT_VOICE_RPC_SECRET   — Worker secret; the host holds the same
                                     value as PADIEM_CHAT_VOICE_RPC_SECRET
                                     next to PADIEM_CHAT_VOICE_RPC_ORIGIN.
    x-padiem-service-at:     <unix seconds>
    x-padiem-service-id:     <fresh random id, one per attempt>
    x-padiem-service-proof:  v2=<hex(hmac_sha256(secret,
        "v2\\nPOST\\n" + path + "\\n" + at + "\\n" + service_id + "\\n" + body))>

Only ``live_token`` uses a small signed JSON v2 RPC envelope. Transcription
uses ``application/octet-stream`` (at most 25 MB) with four authenticated
metadata headers (product, session, MIME, language). Its v2 HMAC binds those
headers and the raw audio incrementally; no JSON/base64 audio is transported.
The replay-protected service id is still consumed. Both operations return
``{"status": <upstream status>, "body": "<upstream utf-8 json>"}`` so the
caller can propagate the STT Worker's bounded codes without disclosing secrets.

An unconfigured secret keeps this route answering 404 like every other
internal RPC receiver — never a silent downgrade.
"""
from __future__ import annotations

import json
import logging
import time

from starlette.requests import Request
from starlette.responses import JSONResponse

from .bounded_request_body import RequestBodyTooLarge, read_bounded_request_body
from .password_rpc import _consume_service_id, _error, _verify_service_proof
from .service_binding_response import (
    ServiceBindingResponseError,
    ServiceBindingResponseTooLarge,
)
from .voice_stt_routes import _MAX_RESPONSE_BYTES
from .voice_stt_binary_proof import read_bounded_binary_upload
from .swallowed_failure_log import log_swallowed_failure

VOICE_RPC_PATH = "/internal/rpc/voice_stt"

# JSON RPC is now only the tiny live-token envelope, never audio.
#: tier-limit-keep: 4 bounded non-audio control-plane JSON input
VOICE_RPC_BODY_LIMIT = 4096  # tier-limit-keep: 4 bounded non-audio live-token JSON memory

_IDENTITY_FIELD_LIMIT = 256
_LIVE_TOKEN_OPS = ("live_token", "transcribe")

_STT_RPC_LOG = logging.getLogger(__name__)


def _identity_field(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    value = value.strip()
    if len(value) > _IDENTITY_FIELD_LIMIT:
        return None
    return value


async def voice_stt_rpc(request: Request) -> JSONResponse:
    """POST /internal/rpc/voice_stt — authenticated live-token/transcribe RPC."""
    settings = getattr(request.app.state, "settings", None)
    secret = getattr(settings, "voice_rpc_secret", None)
    store = getattr(request.app.state, "history_store", None)
    transport = getattr(request.app.state, "voice_stt_transport", None)
    if not isinstance(secret, str) or len(secret) < 32 or transport is None or \
            store is None or not callable(getattr(store, "consume_service_id", None)):
        return _error(404, "not_found", "not found")
    if request.url.path != VOICE_RPC_PATH:
        return _error(404, "not_found", "not found")
    media_type = (request.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
    is_binary = media_type == "application/octet-stream"
    if is_binary:
        # A signed raw recording: verify all metadata and the exact binary body.
        from .voice_stt_binary_proof import verify_binary_voice_rpc
        from .voice_stt_routes import GROQ_DIRECT_ATTACHMENT_BYTES
        try:
            audio = await read_bounded_binary_upload(request, max_bytes=GROQ_DIRECT_ATTACHMENT_BYTES)
        except RequestBodyTooLarge:
            return _error(413, "request_too_large", "request_too_large")
        verified = verify_binary_voice_rpc(
            request.headers, audio, secret, int(time.time())
        )
    elif media_type == "application/json":
        # Only Live token requests remain JSON. A legacy transcribe JSON request
        # is rejected after proof verification rather than silently decoded.
        try:
            body = await read_bounded_request_body(request, max_bytes=VOICE_RPC_BODY_LIMIT)
        except RequestBodyTooLarge:
            return _error(401, "unauthorized", "unauthorized")
        verified = _verify_service_proof(
            headers=request.headers, path=VOICE_RPC_PATH, body=body, secret=secret,
            now_epoch=int(time.time()), max_body_bytes=VOICE_RPC_BODY_LIMIT,
        )
    else:
        return _error(415, "unsupported_media_type", "unsupported media type")
    if verified is None:
        return _error(401, "unauthorized", "unauthorized")
    try:
        if not await _consume_service_id(store, verified["service_id"], verified["at"]):
            return _error(409, "rpc_replay_detected", "replayed service id")
    except Exception as exc:
        _STT_RPC_LOG.warning("voice_stt_rpc_store_error exception_type=%s", type(exc).__name__)
        return _error(503, "voice_storage_error", "verification store unavailable")

    payload = verified["payload"]
    if not isinstance(payload, dict):
        return _error(400, "invalid_request", "invalid request body")
    op = payload.get("op")
    product_id = _identity_field(payload.get("productId"))
    session_id = _identity_field(payload.get("sessionId"))
    if op not in _LIVE_TOKEN_OPS or product_id is None or session_id is None:
        return _error(400, "invalid_request", "invalid request body")

    try:
        if op == "live_token" and not is_binary:
            status, raw = await transport.live_token(
                body={"sessionId": session_id},
                product_id=product_id,
                session_id=session_id,
            )
        elif op == "transcribe" and is_binary:
            status, raw = await transport.transcribe(
                body={"language": payload["language"], "mime_type": payload["mime_type"],
                      "audio": payload["audio"]},
                product_id=product_id,
                session_id=session_id,
            )
        else:
            return _error(415, "unsupported_media_type", "legacy audio JSON is unsupported")
    except (ServiceBindingResponseError, ServiceBindingResponseTooLarge):
        return _error(503, "voice_stt_unavailable", "voice stt unavailable")
    except Exception as exc:
        log_swallowed_failure(
            _STT_RPC_LOG, event="voice_stt_rpc", stage="voice_stt_transport", exc=exc)
        return _error(502, "voice_stt_failed", "voice stt failed")

    if not isinstance(status, int) or isinstance(status, bool) or \
            not isinstance(raw, (bytes, bytearray)) or len(raw) > _MAX_RESPONSE_BYTES:
        return _error(502, "voice_stt_failed", "voice stt failed")
    return JSONResponse(
        {"status": int(status), "body": bytes(raw).decode("utf-8", "replace")},
        status_code=200,
    )

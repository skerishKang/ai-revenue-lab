"""HMAC v2 service proof for raw-binary voice RPC, including every metadata field.

The existing JSON password/service RPC is unchanged. Raw audio carries no JSON
envelope; a signed, newline-free header tuple binds product, session, language,
MIME type and the exact body bytes to one replay-protected service id.
"""
from __future__ import annotations

import hashlib
import hmac
import re
from collections.abc import Mapping

VOICE_RPC_PATH = "/internal/rpc/voice_stt"
VOICE_METADATA_NAMES = (
    "x-padiem-product-id",
    "x-padiem-auth-session-id",
    "x-padiem-audio-type",
    "x-padiem-voice-language",
)
VOICE_METADATA_VALUE_RE = re.compile(r"[A-Za-z0-9._:@/+-]{1,256}\Z")
VOICE_ID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\Z")
VOICE_AT_RE = re.compile(r"(?:0|[1-9][0-9]{0,10})\Z")
VOICE_PROOF_RE = re.compile(r"v2=[a-f0-9]{64}\Z")


def signed_voice_metadata(headers: Mapping[str, str]) -> bytes | None:
    values = []
    for name in VOICE_METADATA_NAMES:
        value = headers.get(name)
        if not isinstance(value, str) or not VOICE_METADATA_VALUE_RE.fullmatch(value):
            return None
        values.append(name + ":" + value)
    if headers["x-padiem-voice-language"] not in ("auto", "ko", "en"):
        return None
    if not headers["x-padiem-audio-type"].startswith("audio/"):
        return None
    return "\n".join(values).encode("ascii")


def voice_binary_hmac(
    secret: str, at_text: str, service_id: str, headers: Mapping[str, str],
    audio: bytes | bytearray,
) -> str | None:
    metadata = signed_voice_metadata(headers)
    if metadata is None:
        return None
    mac = hmac.new(secret.encode("utf-8"), digestmod=hashlib.sha256)
    mac.update(b"v2\nPOST\n" + VOICE_RPC_PATH.encode("ascii") + b"\n")
    mac.update(at_text.encode("ascii") + b"\n" + service_id.encode("ascii") + b"\n")
    mac.update(b"binary-audio\n" + metadata + b"\n")
    mac.update(audio)
    return "v2=" + mac.hexdigest()


def verify_binary_voice_rpc(
    headers: Mapping[str, str], audio: bytes, secret: str, now_epoch: int,
) -> dict[str, object] | None:
    at_text = headers.get("x-padiem-service-at", "")
    service_id = headers.get("x-padiem-service-id", "")
    presented = headers.get("x-padiem-service-proof", "")
    if not isinstance(at_text, str) or not VOICE_AT_RE.fullmatch(at_text):
        return None
    if not isinstance(service_id, str) or not VOICE_ID_RE.fullmatch(service_id):
        return None
    if not isinstance(presented, str) or not VOICE_PROOF_RE.fullmatch(presented):
        return None
    at = int(at_text)
    if abs(now_epoch - at) > 300 or not audio:  # tier-limit-keep: 1 signed RPC replay timestamp security
        return None
    expected = voice_binary_hmac(secret, at_text, service_id, headers, audio)
    if expected is None or not hmac.compare_digest(expected, presented):
        return None
    return {
        "service_id": service_id, "at": at,
        "payload": {
            "op": "transcribe",
            "productId": headers["x-padiem-product-id"],
            "sessionId": headers["x-padiem-auth-session-id"],
            "language": headers["x-padiem-voice-language"],
            "mime_type": headers["x-padiem-audio-type"],
            "audio": audio,
        },
    }



async def read_bounded_binary_upload(request, *, max_bytes: int) -> bytes:
    """One raw body, no repeated bytearray->bytes copy or base64 JSON.

    An incoming bytes chunk is reused. Multiple chunks are joined exactly once
    after incremental bounds checks; no raw body is ever created before the
    declared-size test. Called only by the private binary voice routes.
    """
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes < 1:
        raise ValueError("max_bytes must be a positive integer")
    from .bounded_request_body import RequestBodyTooLarge
    headers = getattr(request, "headers", None)
    declared = headers.get("content-length") if headers is not None else None
    if declared is not None:
        try:
            declared_bytes = int(declared)
        except (TypeError, ValueError):
            declared_bytes = None
        if declared_bytes is not None and declared_bytes > max_bytes:
            raise RequestBodyTooLarge("request body exceeded the byte limit")
    parts = []
    total = 0
    async for part in request.stream():
        if not isinstance(part, (bytes, bytearray, memoryview)):
            raise TypeError("voice stream yielded non-bytes")
        if total + len(part) > max_bytes:
            raise RequestBodyTooLarge("request body exceeded the byte limit")
        if part:
            total += len(part)
            parts.append(part if isinstance(part, bytes) else bytes(part))
    return b"".join(parts)

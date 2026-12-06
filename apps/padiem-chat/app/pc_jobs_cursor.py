"""Opaque recent-job positions bound to the authorized caller and device.

#9124 16a: the cursor keeps the same 54-character opaque shape the first
implementation (#9151) used. Inside it now carries the durable admission
position, the scope fingerprint, the number of this token's jobs already
reported, and a keyed signature. A changed byte is refused instead of silently
moving the position; the accumulated number is the list total on the last page.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
from collections.abc import Mapping

CURSOR_CHARS = 54  # 8 position + 16 scope + 4 count + 12 signature bytes.
_CURSOR = re.compile(r"[A-Za-z0-9_-]{54}")
_MAX_ADMISSION_ID = (1 << 63) - 1
_MAX_COUNT = (1 << 32) - 1  # tier-limit-keep: 4 32-bit cursor counter field
_POSITION_BYTES = 8  # tier-limit-keep: 4 cursor protocol field width
_SCOPE_BYTES = 16  # tier-limit-keep: 4 cursor protocol field width
_COUNT_BYTES = 4  # tier-limit-keep: 4 cursor protocol field width
_SIGNATURE_BYTES = 12  # tier-limit-keep: 4 cursor protocol field width
_RAW_BYTES = _POSITION_BYTES + _SCOPE_BYTES + _COUNT_BYTES + _SIGNATURE_BYTES


def recent_jobs_cursor_key(secret: str) -> bytes:
    """The keyed signature material for one deployment's recent-job cursors."""
    if not isinstance(secret, str) or not secret:
        raise ValueError("recent job cursor key unavailable")
    return hmac.new(
        secret.encode("utf-8"), b"padiem/recent-jobs-cursor/v1", hashlib.sha256,
    ).digest()


def _scope(identity: Mapping | None) -> bytes:
    if not isinstance(identity, Mapping):
        raise ValueError("recent job cursor scope unavailable")
    values = [identity.get(name) for name in ("user_id", "device_id", "token_id")]
    if not all(isinstance(value, str) and value for value in values):
        raise ValueError("recent job cursor scope unavailable")
    return hashlib.sha256(
        json.dumps(values, separators=(",", ":")).encode("utf-8")
    ).digest()[:_SCOPE_BYTES]


def valid_admission_id(value) -> bool:
    return type(value) is int and 1 <= value <= _MAX_ADMISSION_ID


def valid_total(value) -> bool:
    return type(value) is int and 0 <= value <= _MAX_COUNT


def _encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _signature(key: bytes, body: bytes) -> bytes:
    if not isinstance(key, bytes) or not key:
        raise ValueError("recent job cursor key unavailable")
    return hmac.new(key, body, hashlib.sha256).digest()[:_SIGNATURE_BYTES]


def _raw(cursor) -> bytes:
    if not isinstance(cursor, str) or _CURSOR.fullmatch(cursor) is None:
        raise ValueError("invalid recent job cursor")
    raw = base64.urlsafe_b64decode(cursor + "==")
    if len(raw) != _RAW_BYTES or _encode(raw) != cursor:
        raise ValueError("invalid recent job cursor")
    return raw


def valid_recent_jobs_cursor_shape(cursor) -> bool:
    """Shape and position only; the signature is checked where the key lives."""
    try:
        raw = _raw(cursor)
        before = int.from_bytes(raw[:_POSITION_BYTES], "big")
        total = int.from_bytes(
            raw[_POSITION_BYTES + _SCOPE_BYTES:_POSITION_BYTES + _SCOPE_BYTES + _COUNT_BYTES],
            "big",
        )
        return valid_admission_id(before) and valid_total(total)
    except ValueError:
        return False


def encode_recent_jobs_cursor(before: int, total: int, identity: Mapping, key: bytes) -> str:
    if not valid_admission_id(before):
        raise ValueError("invalid recent job cursor position")
    if not valid_total(total):
        raise ValueError("invalid recent job cursor total")
    body = (
        before.to_bytes(_POSITION_BYTES, "big")
        + _scope(identity)
        + total.to_bytes(_COUNT_BYTES, "big")
    )
    return _encode(body + _signature(key, body))


def decode_recent_jobs_cursor(cursor, identity: Mapping, key: bytes) -> tuple[int, int]:
    raw = _raw(cursor)
    body, signature = raw[:-_SIGNATURE_BYTES], raw[-_SIGNATURE_BYTES:]
    if not hmac.compare_digest(_signature(key, body), signature):
        raise ValueError("invalid recent job cursor signature")
    before = int.from_bytes(body[:_POSITION_BYTES], "big")
    scope = body[_POSITION_BYTES:_POSITION_BYTES + _SCOPE_BYTES]
    total = int.from_bytes(
        body[_POSITION_BYTES + _SCOPE_BYTES:], "big",
    )
    if not valid_admission_id(before) or not valid_total(total):
        raise ValueError("invalid recent job cursor")
    if not hmac.compare_digest(scope, _scope(identity)):
        raise ValueError("recent job cursor belongs to another scope")
    return before, total

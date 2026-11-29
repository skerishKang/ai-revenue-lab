"""Opaque recent-job positions bound to the authorized caller and device."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
from collections.abc import Mapping

CURSOR_CHARS = 54  # Eight position bytes and a SHA-256 scope fingerprint.
_CURSOR = re.compile(r"[A-Za-z0-9_-]{54}")
_MAX_ADMISSION_ID = (1 << 63) - 1


def _scope(identity: Mapping) -> bytes:
    values = [identity.get(name) for name in ("user_id", "device_id", "token_id")]
    if not all(isinstance(value, str) and value for value in values):
        raise ValueError("recent job cursor scope unavailable")
    return hashlib.sha256(json.dumps(values, separators=(",", ":")).encode("utf-8")).digest()


def valid_admission_id(value) -> bool:
    return type(value) is int and 1 <= value <= _MAX_ADMISSION_ID


def _encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def encode_recent_jobs_cursor(before: int, identity: Mapping) -> str:
    if not valid_admission_id(before):
        raise ValueError("invalid recent job cursor position")
    return _encode(before.to_bytes(8, "big") + _scope(identity))


def decode_recent_jobs_cursor(cursor, identity: Mapping | None = None) -> int:
    if not isinstance(cursor, str) or _CURSOR.fullmatch(cursor) is None:
        raise ValueError("invalid recent job cursor")
    raw = base64.urlsafe_b64decode(cursor + "==")
    before = int.from_bytes(raw[:8], "big")
    if not valid_admission_id(before) or _encode(raw) != cursor:
        raise ValueError("invalid recent job cursor")
    if identity is not None and not hmac.compare_digest(raw[8:], _scope(identity)):
        raise ValueError("recent job cursor belongs to another scope")
    return before

"""#9124 - helper 0.4 receives its own per-PC key (owner decisions: the helper registers, the
issuance answer names the PC, the helper build carries ``cryptography``).

#9480 seals one Ed25519 seed to whoever redeems a fresh pairing (the one-time code and install
token) with a wrap key of its own, and the answer names the PC the key belongs to, exactly as the
link stores it. Helper 0.4 is that registrant: it makes the X25519 wrap key inside its own
process, posts the claim to the pinned HTTPS Chat origin, opens the envelope (X25519,
HKDF-SHA256 and AES-256-GCM under #9480's context and associated data) and keeps the seed and
the node in its own key file (``helper_device_key``). Where the code and token come from on a PC
(the installer's one-time ticket, step eight) is wired separately; this module is the claim.

* Nothing new is invented: the request, the context string and the envelope are #9480's; the
  names are copies held equal to the server's by a parity test.
* One claim is one fresh wrap key. A pending answer (the Mesh has not seen the pairing yet) is
  asked again with a new wrap key; nothing from a previous attempt is reused.
* The code, the token, the wrap key and the seed are never logged, returned or put in an error.
"""
from __future__ import annotations

import json
import re
from typing import Any, Callable

from .device_key_storage import store_device_key
from .helper_device_key import DeviceKeyRefused, valid_node
from .helper_door_client import DoorAnswer, Post

CLAIM_PATH = "/api/pc/pairings/claim"
WRAP_PUBLIC_FIELD = "device_key_wrap_public"
KEY_WRAP_CONTEXT = b"padiem-pc-device-key-wrap:v1"
ISSUED, PENDING, REFUSED, THROTTLED, UNREACHABLE = "issued", "pending", "refused", "throttled", "unreachable"
_ENVELOPE_KEYS = frozenset({"version", "ephemeral_public", "nonce", "ciphertext"})
_HEX = {"ephemeral_public": re.compile(r"[0-9a-f]{64}"), "nonce": re.compile(r"[0-9a-f]{24}"),
        "ciphertext": re.compile(r"[0-9a-f]{96}")}


def open_envelope(envelope: Any, wrap_private: Any) -> bytes | None:
    """The 32-byte seed inside a #9480 envelope, or None when it is not one this key opens."""
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PublicKey
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    if (type(envelope) is not dict or set(envelope) != _ENVELOPE_KEYS or envelope["version"] != "1"
            or not all(isinstance(envelope[name], str) and pattern.fullmatch(envelope[name])
                       for name, pattern in _HEX.items())):
        return None
    sender = bytes.fromhex(envelope["ephemeral_public"])
    recipient = wrap_private.public_key().public_bytes_raw()
    try:
        shared = wrap_private.exchange(X25519PublicKey.from_public_bytes(sender))
        key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=KEY_WRAP_CONTEXT).derive(shared)
        seed = AESGCM(key).decrypt(bytes.fromhex(envelope["nonce"]), bytes.fromhex(envelope["ciphertext"]),
                                   KEY_WRAP_CONTEXT + sender + recipient)
    except (InvalidTag, ValueError):
        return None
    # An Ed25519 seed is exactly 32 bytes; nothing else is a key.
    return seed if len(seed) == 32 else None


def claim_device_key(*, code: str, install_token: str, post: Post, key_file: Any = None,
                     store: Callable[..., None] = store_device_key,
                     device_kind: str | None = None,
                     shares: list[str] | None = None) -> tuple[str, int | None]:
    """Redeem one fresh pairing for this PC's key and keep it: (outcome, retry_after).

    ``device_kind`` is the caller's word for what it is (#9758: the phone
    lane sends ``"phone"``); the server stores it on the link and treats
    every other value as a PC, so older callers simply omit it.
    ``shares`` are the phone's reported candidate folders, sent only with
    the phone kind.
    """
    try:
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
    except ImportError:
        return REFUSED, None
    if not isinstance(code, str) or not code or not isinstance(install_token, str) or not install_token:
        return REFUSED, None
    wrap = X25519PrivateKey.generate()
    claim_body: dict[str, Any] = {"code": code, "install_token": install_token,
                                  WRAP_PUBLIC_FIELD: wrap.public_key().public_bytes_raw().hex()}
    if device_kind is not None:
        claim_body["device_kind"] = device_kind
    if shares is not None:
        claim_body["shares"] = shares
    return _send_claim(claim_body, wrap, post=post, key_file=key_file, store=store)


def claim_migrated_device_key(*, handle: str, install_tag: str, post: Post, key_file: Any = None,
                              store: Callable[..., None] = store_device_key) -> tuple[str, int | None]:
    """#9124: open this linked PC's one-use direct ticket and keep the link's key.

    The request names the ticket and this helper's own device id, exactly what the server bound
    the ticket to. Its answer is the same key envelope a fresh registration returns.
    """
    try:
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
    except ImportError:
        return REFUSED, None
    if not isinstance(handle, str) or not handle or not isinstance(install_tag, str) or not install_tag:
        return REFUSED, None
    wrap = X25519PrivateKey.generate()
    claim_body: dict[str, Any] = {"direct_handle": handle, "install_tag": install_tag,
                                  WRAP_PUBLIC_FIELD: wrap.public_key().public_bytes_raw().hex()}
    return _send_claim(claim_body, wrap, post=post, key_file=key_file, store=store)


def _send_claim(claim_body: dict[str, Any], wrap: Any, *, post: Post, key_file: Any,
                store: Callable[..., None]) -> tuple[str, int | None]:
    body = json.dumps(claim_body, separators=(",", ":")).encode("utf-8")
    try:
        answer = post(CLAIM_PATH, {"Content-Type": "application/json"}, body)
    except Exception:
        return UNREACHABLE, None
    if not isinstance(answer, DoorAnswer):
        return UNREACHABLE, None
    if answer.status == 409:
        return PENDING, None
    if answer.status == 429:
        retry = answer.headers.get("retry-after", "")
        return THROTTLED, int(retry) if retry.isdecimal() and int(retry) > 0 else None
    if answer.status >= 500:
        return UNREACHABLE, None
    try:
        payload = json.loads(answer.body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return REFUSED, None
    if (answer.status != 201 or type(payload) is not dict
            or set(payload) != {"ok", "device_key", "node"} or payload["ok"] is not True
            or not valid_node(payload["node"])):
        return REFUSED, None
    seed = open_envelope(payload["device_key"], wrap)
    if seed is None:
        return REFUSED, None
    try:
        store(key_file, node=payload["node"], seed=seed)
    except DeviceKeyRefused:
        return REFUSED, None
    return ISSUED, None

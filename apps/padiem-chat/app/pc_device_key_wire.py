"""Wire helpers shared by Chat and the PC queue for #9124."""

from __future__ import annotations

import hashlib
import ipaddress
import re

from .direct_door import door_host
from .oracle_mesh_contract import ORACLE_MESH_HELPER_REPORT_PATH

REPORT_PUBLIC_HEADER = "X-Padiem-Device-Public-Key"
REPORT_TIME_HEADER = "X-Padiem-Device-Time"
REPORT_NONCE_HEADER = "X-Padiem-Device-Nonce"
WRAP_PUBLIC_FIELD = "device_key_wrap_public"
REPORT_SIGNATURE_DOMAIN = "padiem-pc-device-report:v1"
KEY_WRAP_CONTEXT = b"padiem-pc-device-key-wrap:v1"
#: The helper's own door (#9124): one more signing context, never the report's.
CONNECT_PATH = "/api/pc/helper/connect"
CONNECT_SIGNATURE_DOMAIN = "padiem-pc-device-connect:v1"
CONNECT_PROOF_HEADER = "X-Padiem-Device-Proof"
#: Step five: taking the PC's jobs signs its own domain and path, never the connect's or a report's.
JOBS_TAKE_PATH = "/api/pc/helper/jobs/take"
JOBS_SIGNATURE_DOMAIN = "padiem-pc-device-jobs:v1"
#: What the helper says about itself (versions, update result, drives): its own domain and path as well.
STATUS_PATH = "/api/pc/helper/status"
STATUS_SIGNATURE_DOMAIN = "padiem-pc-device-status:v1"

_HEX_24 = re.compile(r"[0-9a-f]{24}")
_HEX_32 = re.compile(r"[0-9a-f]{32}")
_HEX_96 = re.compile(r"[0-9a-f]{96}")
_HEX_64 = re.compile(r"[0-9a-f]{64}")
_HEX_128 = re.compile(r"[0-9a-f]{128}")
_TIMESTAMP = re.compile(r"[1-9][0-9]{0,9}")


def hex_32_bytes(value: object) -> bool:
    return isinstance(value, str) and _HEX_64.fullmatch(value) is not None


def valid_key_envelope(value: object) -> bool:
    return (
        isinstance(value, dict)
        and set(value) == {"version", "ephemeral_public", "nonce", "ciphertext"}
        and value["version"] == "1" and hex_32_bytes(value["ephemeral_public"])
        and isinstance(value["nonce"], str) and _HEX_24.fullmatch(value["nonce"]) is not None
        and isinstance(value["ciphertext"], str) and _HEX_96.fullmatch(value["ciphertext"]) is not None
    )


def valid_report_proof(public: object, sent_at: object, nonce: object, signature: object) -> bool:
    return (
        hex_32_bytes(public)
        and isinstance(sent_at, str) and _TIMESTAMP.fullmatch(sent_at) is not None
        and isinstance(nonce, str) and _HEX_32.fullmatch(nonce) is not None
        and isinstance(signature, str) and _HEX_128.fullmatch(signature) is not None
    )


def report_message(dispatch_id: str, seq: int, sent_at: str, nonce: str,
                   body_sha256: str) -> bytes:
    return "\n".join((
        REPORT_SIGNATURE_DOMAIN, "POST", ORACLE_MESH_HELPER_REPORT_PATH,
        dispatch_id, str(seq), sent_at, nonce, body_sha256,
    )).encode("ascii")


def connect_message(sent_at: str, nonce: str, body_sha256: str) -> bytes:
    """What a helper signs to connect: its own domain and path, never a report's."""
    return "\n".join((
        CONNECT_SIGNATURE_DOMAIN, "POST", CONNECT_PATH, sent_at, nonce, body_sha256,
    )).encode("ascii")


def jobs_message(sent_at: str, nonce: str, body_sha256: str) -> bytes:
    """What a helper signs to take its jobs: its own domain and path."""
    return "\n".join((
        JOBS_SIGNATURE_DOMAIN, "POST", JOBS_TAKE_PATH, sent_at, nonce, body_sha256,
    )).encode("ascii")


def status_message(sent_at: str, nonce: str, body_sha256: str) -> bytes:
    """What a helper signs to report its own state: its own domain and path."""
    return "\n".join((
        STATUS_SIGNATURE_DOMAIN, "POST", STATUS_PATH, sent_at, nonce, body_sha256,
    )).encode("ascii")


def _door_forwarded_source(request, peer):
    """The caller's address on the direct door, taken from the tunnel and nowhere else.

    The dedicated tunnel connects from this host's own loopback and carries the
    caller's address in one Cloudflare header. A request that did not come from
    loopback, or that carries the header twice, is read by its own connection.
    """
    try:
        if not ipaddress.ip_address(peer).is_loopback:
            return peer
    except ValueError:
        return peer
    forwarded = request.headers.getlist("cf-connecting-ip")
    return forwarded[0] if len(forwarded) == 1 else peer


def source_digest(request) -> str:
    # The signed front path supplies the Cloudflare source. For other callers
    # use the ASGI connection identity. Never take an arbitrary IP header.
    peer = request.client.host if request.client is not None else None
    if request.scope.get("com2_edge_verified_verifier") is not None:
        peer = request.headers.get("cf-connecting-ip") or peer
    elif door_host(request.scope) is not None:
        peer = _door_forwarded_source(request, peer)
    try:
        address = ipaddress.ip_address(peer)
        address = getattr(address, "ipv4_mapped", None) or address
        source = address.compressed
    except ValueError:
        source = "unavailable"
    return hashlib.sha256(("padiem-pc-device-source|" + source).encode("ascii")).hexdigest()

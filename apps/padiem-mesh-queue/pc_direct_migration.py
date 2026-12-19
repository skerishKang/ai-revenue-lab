"""Move a PC that is already linked onto the helper's direct path (#9124, CTO decision 12-19).

A PC paired by the old install keeps the tag of that install as its helper device id and has
no direct-path settings file. Reinstalling it just to get a device key is not allowed. This
one-use handoff issues a key to the link that already exists, without a fresh ten minute code.

* Off unless the operator sets ``MESH_QUEUE_PC_HELPER_DIRECT_MIGRATION=on``. Off, no ticket
  is sealed, no exchange opens and no key is written; every refusal is the same 404.
* One ticket is bound to (link, the helper device id that link already showed). ``seal`` makes
  it only for an active, unpaused, key-enabled, managed link whose own claimed pairing code
  carries that device id. ``claim`` opens it only when the presented device id hashes to the
  same tag, the link is still eligible, and the ticket is unexpired and unspent.
* Single use and expiry. The consuming write clears the sealed body and fills ``registered_at``
  in one conditional UPDATE, so a second claim of the same handle finds nothing. The lifetime is
  the pairing code's own ten minutes; no new number is added here.
* A ticket that leaves the PC is useless without the device id it names, and a device id of
  another PC (or of no link) never matches the tag the ticket was sealed with. The sealed body
  is AES-GCM under the handle, so the database alone never yields a code or a token.
* The key goes through the same sealing and rotation the registration path uses: the link's
  previous key keeps the existing grace window.
"""

from __future__ import annotations

from datetime import timedelta
import json
import re
import secrets

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.pc_device_key_wire import hex_32_bytes
from app.pc_device_pairing_store import PAIRING_CODE_TTL_SECONDS, _hash, _stamp, _user_id
from pc_device_key_store import ROTATION_GRACE_SECONDS, _seal_device_key

DEVICE_ID = re.compile(r"pd-[0-9a-f]{8}")
_REGISTRATION = ({"wrap_public", "source_sha256"},)

#: Only a link an administrator marked managed, still active and allowed a key, qualifies.
_LINK = """
    SELECT l.link_id, l.mesh_node_id, l.user_id FROM pc_device_links AS l
    WHERE l.link_id=? AND l.state='active' AND l.paused_at IS NULL
      AND l.device_keys_disabled=0 AND l.managed_at IS NOT NULL
"""
#: The device id is the tag of a pairing this very account and node already completed.
_TAG = """
    SELECT 1 FROM pc_pairing_codes AS c
    WHERE c.tag_sha256=? AND c.state='claimed' AND c.user_id=? AND c.mesh_node_id=?
"""


def _context(link_id, tag_sha256):
    return f"pc-helper-direct-migration:v1:{link_id}:{tag_sha256}".encode("ascii")


#: The link that device id already belongs to: its own claimed code and its own active link.
_DEVICE_LINK = """
    SELECT l.link_id, l.user_id FROM pc_pairing_codes AS c
    JOIN pc_device_links AS l ON l.user_id=c.user_id AND l.mesh_node_id=c.mesh_node_id
    WHERE c.tag_sha256=? AND c.state='claimed' AND l.state='active' AND l.paused_at IS NULL
      AND l.device_keys_disabled=0 AND l.managed_at IS NOT NULL
      AND NOT EXISTS (SELECT 1 FROM pc_device_keys AS k WHERE k.link_id=l.link_id)
    ORDER BY c.claimed_at DESC LIMIT 1
"""


async def seal(store, *, user_id, link_id, device_id, now, enabled):
    """Seal one single-use ticket for an existing link, or None for every refusal."""
    if enabled is not True or not isinstance(device_id, str):
        return None
    if DEVICE_ID.fullmatch(device_id) is None or not isinstance(link_id, str):
        return None
    owner = _user_id(user_id)
    link = await store._first(_LINK, link_id)
    if link is None or link.get("user_id") != owner:
        return None
    tag_sha = _hash(device_id)
    if await store._first(_TAG, tag_sha, owner, link["mesh_node_id"]) is None:
        return None
    return await _seal_link(store, owner, link_id, link["mesh_node_id"], tag_sha, device_id, now)


async def seal_for_device(store, *, device_id, now, enabled):
    """The old update path hands this PC only its own ticket; the device id picks the link."""
    if enabled is not True or not isinstance(device_id, str):
        return None
    if DEVICE_ID.fullmatch(device_id) is None:
        return None
    tag_sha = _hash(device_id)
    row = await store._first(_DEVICE_LINK, tag_sha)
    if row is None:
        return None
    return await _seal_link(store, row["user_id"], row["link_id"], None, tag_sha, device_id, now)


async def _seal_link(store, owner, link_id, node, tag_sha, device_id, now):
    if node is None:
        link = await store._first(_LINK, link_id)
        if link is None or link.get("user_id") != owner:
            return None
        node = link["mesh_node_id"]
    ticket_id = "pcdir_" + secrets.token_hex(16)
    handle = secrets.token_bytes(32)
    expires_at = _stamp(now + timedelta(seconds=PAIRING_CODE_TTL_SECONDS))
    body = {"ticket_id": ticket_id, "link_id": link_id, "node": node,
            "device_id": device_id, "expires_at": expires_at}
    nonce = secrets.token_bytes(12)
    sealed = nonce + AESGCM(handle).encrypt(
        nonce, json.dumps(body).encode("ascii"), _context(link_id, tag_sha))
    row = await store._first("""
        INSERT INTO queue_helper_direct_tickets
            (ticket_id, link_id, device_tag_sha256, handle_sha256, sealed, created_at, expires_at)
        VALUES (?, ?, ?, ?, ?, ?, ?) RETURNING ticket_id
    """, ticket_id, link_id, tag_sha, _hash(handle.hex()), sealed, _stamp(now), expires_at)
    if row is None:
        return None
    return {"handle": handle.hex(), "expires_at": expires_at, "link_id": link_id}


async def claim(store, device_keys, *, handle, device_id, registration, now, enabled):
    """Open the ticket with the named device id and issue the link's key once."""
    if enabled is not True:
        return {"outcome": "unknown"}
    if (not hex_32_bytes(handle) or not isinstance(device_id, str)
            or DEVICE_ID.fullmatch(device_id) is None
            or not isinstance(registration, dict) or set(registration) not in _REGISTRATION):
        return {"outcome": "unknown"}
    source = registration["source_sha256"]
    if not hex_32_bytes(source):
        return {"outcome": "unknown"}
    epoch, stamp = int(now.timestamp()), _stamp(now)
    retry_after = await device_keys._retry_after("registration", source, epoch)
    if retry_after:
        return {"outcome": "throttled", "retry_after": retry_after}
    tag_sha = _hash(device_id)
    row = await store._first("""
        SELECT h.ticket_id, h.link_id, h.sealed, h.expires_at FROM queue_helper_direct_tickets AS h
        WHERE h.handle_sha256=? AND h.device_tag_sha256=? AND h.sealed IS NOT NULL
          AND h.registered_at IS NULL AND h.failed_at IS NULL AND h.expires_at>?
    """, _hash(handle), tag_sha, stamp)
    if row is None:
        await device_keys._record_failure("registration", source, epoch)
        return {"outcome": "unknown"}
    link = await store._first(_LINK, row["link_id"])
    if link is None:
        return {"outcome": "unknown"}
    try:
        ticket = json.loads(AESGCM(bytes.fromhex(handle)).decrypt(
            row["sealed"][:12], row["sealed"][12:],  # tier-limit-keep: 1 AES-GCM nonce prefix
            _context(row["link_id"], tag_sha)))
    except (InvalidTag, ValueError, TypeError):
        return {"outcome": "unknown"}
    if (ticket.get("link_id") != row["link_id"] or ticket.get("device_id") != device_id
            or ticket.get("expires_at") != row["expires_at"]):
        return {"outcome": "unknown"}
    try:
        fingerprint, envelope = _seal_device_key(registration["wrap_public"])
    except ValueError:
        return {"outcome": "unknown"}
    spent = store.db.prepare("""
        UPDATE queue_helper_direct_tickets SET sealed=NULL, used_at=?, registered_at=?
        WHERE ticket_id=? AND sealed=? AND registered_at IS NULL AND expires_at>?
        RETURNING ticket_id
    """).bind(stamp, stamp, row["ticket_id"], row["sealed"], stamp)
    issued = store.db.prepare("""
        INSERT INTO pc_device_keys(link_id, current_sha256, paired_at)
        SELECT l.link_id, ?, ? FROM pc_device_links AS l
        WHERE l.link_id=? AND l.state='active' AND l.paused_at IS NULL
          AND l.device_keys_disabled=0 AND l.managed_at IS NOT NULL
        ON CONFLICT(link_id) DO UPDATE SET
            previous_sha256=pc_device_keys.current_sha256,
            previous_until=?,
            current_sha256=excluded.current_sha256,
            paired_at=excluded.paired_at
        WHERE excluded.paired_at > pc_device_keys.paired_at
        RETURNING link_id
    """).bind(fingerprint, stamp, row["link_id"], epoch + ROTATION_GRACE_SECONDS)
    written = await store.db.batch([spent, issued])
    if len(written) != 2 or not written[0]["results"] or not written[1]["results"]:
        return {"outcome": "unknown"}
    return {"outcome": "issued", "device_key": envelope, "node": link["mesh_node_id"]}

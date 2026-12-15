"""One-use handoff for an independently observed PC (#9124).

The download carries only a random redemption handle and its deadline in
addition to the existing install URL. Neither the database nor the link tag
supplies the key to the sealed ticket. A lost exchange needs a fresh download.
"""
from __future__ import annotations

import json
import secrets

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.pc_device_pairing_store import _hash, _stamp, _user_id, derive_install_tag


def _context(code_id, tag):
    return f"pc-helper-install:v1:{code_id}:{tag}".encode("ascii")


async def seal(store, *, user_id, code, install_token, now):
    """A browser-supplied code and token must match the same live owner row."""
    stamp = _stamp(now)
    tag = derive_install_tag(code)
    fields = (_user_id(user_id), _hash(code), _hash(install_token), stamp, stamp)
    fresh = """
        FROM pc_pairing_codes c JOIN pc_install_tokens t
          ON t.code_id=c.code_id AND t.user_id=c.user_id
        WHERE c.user_id=? AND c.code_sha256=? AND t.token_sha256=?
          AND c.state='pending' AND t.revoked_at IS NULL AND c.device_key_issued_at IS NULL
          AND c.expires_at>? AND t.expires_at>?
    """
    row = await store._first("SELECT c.code_id, c.expires_at " + fresh, *fields)
    if not row:
        return None
    ticket = {"code": code, "install_token": install_token, "expires_at": row["expires_at"]}
    key = AESGCM.generate_key(bit_length=256)
    nonce = secrets.token_bytes(12)
    sealed = nonce + AESGCM(key).encrypt(
        nonce, json.dumps(ticket).encode("ascii"), _context(row["code_id"], tag))
    written = await store._first("""
        INSERT INTO queue_helper_install_tickets(code_id, handle_sha256, sealed)
        SELECT c.code_id, ?, ?
    """ + fresh + """
          AND c.code_id=? AND c.expires_at=?
        ON CONFLICT(code_id) DO NOTHING RETURNING code_id
    """, _hash(key.hex()), sealed, *fields, row["code_id"], row["expires_at"])
    return key.hex() if written else None


async def annotate(store, *, user_id, codes, now):
    if not codes:
        return codes
    marks = ",".join("?" for _ in codes)
    rows = await store._all("""
        SELECT c.code_id, h.failed_at, h.connected_at, c.device_key_observed_link_id
        FROM queue_helper_install_tickets h JOIN pc_pairing_codes c ON c.code_id=h.code_id
        WHERE c.user_id=? AND c.code_id IN (""" + marks + ")",
        _user_id(user_id), *(item["code_id"] for item in codes))
    by_code = {row["code_id"]: row for row in rows}
    for item in codes:
        row = by_code.get(item["code_id"])
        if row is None:
            continue
        if row["connected_at"] and row["device_key_observed_link_id"]:
            state = "confirmed"
        elif row["failed_at"] or item["install_token_state"] != "active" or item["expires_at"] <= _stamp(now):
            state = "failed"
        else:
            state = "waiting"
        item["helper_direct"] = state
    return codes


_LIVE_CODE = """
    SELECT c.code_id FROM pc_pairing_codes c
    JOIN pc_install_tokens t ON t.code_id=c.code_id AND t.user_id=c.user_id
    WHERE c.tag_sha256=? AND (? IS NULL OR c.user_id=?)
      AND t.revoked_at IS NULL AND c.state IN ('pending','claimed')
      AND c.expires_at>? AND t.expires_at>?
"""
_OBSERVED = """
    AND c.state='claimed' AND c.device_key_issued_at IS NULL AND EXISTS (
        SELECT 1 FROM pc_device_links l WHERE l.link_id=c.device_key_observed_link_id
          AND l.user_id=c.user_id AND l.mesh_node_id=c.mesh_node_id
          AND l.state='active' AND l.paused_at IS NULL AND l.device_keys_disabled=0
    )
"""


async def exchange(store, *, handle, tag, user_id, failed, now):
    """The opaque handle is a bearer capability, never a choice of account or node."""
    stamp = _stamp(now)
    proof = (_hash(handle), _hash(tag), user_id, user_id, stamp, stamp)
    if failed:
        # A client can report its own failure, never its own success.
        row = await store._first("""
            UPDATE queue_helper_install_tickets SET failed_at=?
            WHERE handle_sha256=? AND sealed IS NULL AND connected_at IS NULL
              AND failed_at IS NULL AND code_id IN (""" + _LIVE_CODE + ") RETURNING code_id",
            stamp, *proof)
        return {"outcome": "failed" if row else "unknown"}
    row = await store._first("""
        SELECT h.code_id, h.sealed, c.device_key_observed_link_id
        FROM queue_helper_install_tickets h JOIN pc_pairing_codes c ON c.code_id=h.code_id
        WHERE h.handle_sha256=? AND h.sealed IS NOT NULL AND c.device_key_issued_at IS NULL
          AND c.code_id IN (""" + _LIVE_CODE + ")", *proof)
    if not row:
        return {"outcome": "unknown"}
    if not row["device_key_observed_link_id"]:
        return {"outcome": "pending"}
    sealed = row["sealed"]
    ticket = AESGCM(bytes.fromhex(handle)).decrypt(
        sealed[:12], sealed[12:], _context(row["code_id"], tag))  # tier-limit-keep: 1 AES-GCM nonce prefix
    # Recheck the trusted observation and both lifetimes in the consuming write.
    taken = await store._first("""
        UPDATE queue_helper_install_tickets SET sealed=NULL
        WHERE code_id=? AND sealed=? AND handle_sha256=?
          AND code_id IN (""" + _LIVE_CODE + _OBSERVED + ") RETURNING code_id",
        row["code_id"], sealed, *proof)
    if not taken:
        return {"outcome": "unknown"}
    return {"outcome": "opened", "ticket": json.loads(ticket)}


async def confirm(db, *, link_id, node, public, now):
    """Only the admitted connect door writes this receipt, not registration or take.

    Register sets paired_at to this code's claimed_at, strictly increasing on
    rotation. Re-check that exact generation and the verified fingerprint here:
    a newer install can race a knock that has already passed signature checks.
    """
    import hashlib

    fingerprint = hashlib.sha256(bytes.fromhex(public)).hexdigest()
    stamp = _stamp(now)
    await db.prepare("""
        UPDATE queue_helper_install_tickets SET connected_at=?
        WHERE sealed IS NULL AND connected_at IS NULL AND code_id IN (
            SELECT c.code_id FROM pc_pairing_codes c
            JOIN pc_install_tokens t ON t.code_id=c.code_id AND t.user_id=c.user_id
            JOIN pc_device_links l ON l.link_id=c.device_key_observed_link_id
              AND l.mesh_node_id=c.mesh_node_id AND l.user_id=c.user_id
            JOIN pc_device_keys k ON k.link_id=l.link_id AND k.paired_at=c.claimed_at
            WHERE l.link_id=? AND l.mesh_node_id=? AND k.current_sha256=?
              AND c.state='claimed' AND c.device_key_issued_at IS NOT NULL
              AND l.state='active' AND l.paused_at IS NULL AND l.device_keys_disabled=0
              AND t.revoked_at IS NULL AND t.expires_at>? AND c.expires_at>?
        )
    """).bind(stamp, link_id, node, fingerprint, stamp, stamp).run()

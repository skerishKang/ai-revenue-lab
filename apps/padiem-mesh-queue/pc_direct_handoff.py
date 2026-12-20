"""#9124 A2: an already-linked PC is moved onto the direct path over the Mesh-authenticated lane.

Who may start it: a server-side caller acting for the signed-in administrator or an internal
batch (``start``), only for a link an administrator marked managed, still active, allowed a
key, with no key yet and no attempt in progress. Nothing a PC claims about itself starts it,
and no public endpoint is involved.

The two rounds (both plain ``kind='command'`` dispatches to that link's Mesh node, so the
existing executor and MeshCentral run them on that PC only):

1. ``key``      PC generates a one-use X25519 key pair, keeps the private half in an
                administrator-only file with a short expiry and prints only the public half.
                The command text carries nothing secret.
2. ``sealed``   server binds the printed public key to *that* first dispatch and *that* node,
                seals one link ticket under it (X25519 + HKDF-SHA256 + AES-256-GCM) and sends
                only the ciphertext. The PC opens it, writes the helper's settings and ticket
                files with administrator-only ACLs, deletes the private half and prints one
                fixed done word. The plaintext ticket never appears in a command line, a
                result, a log or a record.

Every refusal (wrong switch, unlinked device id, expired or foreign result, an attempt already
in progress) leaves the old path exactly as it was. The switch defaults to off.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
import struct
from datetime import timedelta

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.pc_device_pairing_store import PAIRING_CODE_TTL_SECONDS, _hash, _stamp
import pc_direct_handoff_command as _command_text
from pc_direct_handoff_command import command_head, result_name, step_two_command  # noqa: F401
from pc_direct_migration import (  # noqa: F401
    _LINK, _TAG, DEVICE_ID, UNBOUND_TAG, has_own_pairing_code, node_is_known, tag_may_bind,
)

#: One-use key pair lifetime on the PC and of the whole handoff: the pairing code's own TTL.
HANDOFF_TTL_SECONDS = PAIRING_CODE_TTL_SECONDS
KEY_WRAP_INFO = b"padiem-direct-handoff:v1"
DEVICE_MARKER = "PADIEM-DIRECT-DEVICE="
KEY_MARKER = "PADIEM-DIRECT-KEY="
DONE_MARKER = "PADIEM-DIRECT-DONE=1"
_HEX_32 = re.compile(r"[0-9a-f]{64}")

#: Stage words: one in progress per link is the database's own partial unique index.
KEY, SEALED, DONE, FAILED = "key", "sealed", "done", "failed"


def step_one_command(dispatch_id: str) -> str:
    """Fixed command text: the PC makes its own one-use pair; no secret travels to it."""
    return _command_text.step_one_command(dispatch_id, HANDOFF_TTL_SECONDS)


def pc_public_key(pc_public_hex: str) -> X25519PublicKey:
    return X25519PublicKey.from_public_bytes(bytes.fromhex(pc_public_hex))


def seal_for_pc(pc_public_hex: str, payload: dict) -> str:
    """Seal ``payload`` under the PC's one-use public key; return the base64 envelope."""
    ephemeral = X25519PrivateKey.generate()
    shared = ephemeral.exchange(pc_public_key(pc_public_hex))
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=KEY_WRAP_INFO).derive(shared)
    nonce = secrets.token_bytes(12)
    body = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("ascii")
    sealed = AESGCM(key).encrypt(nonce, body, KEY_WRAP_INFO + ephemeral.public_key().public_bytes_raw())
    envelope = {"v": 1, "epk": ephemeral.public_key().public_bytes_raw().hex(),
                "nonce": nonce.hex(), "ct": sealed.hex()}
    return base64.b64encode(json.dumps(envelope, separators=(",", ":")).encode("ascii")).decode("ascii")


def _output_lines(output: str | bytes) -> dict[str, str]:
    text = output.decode("utf-8", "replace") if isinstance(output, (bytes, bytearray)) else str(output)
    found = {}
    for line in text.splitlines():
        line = line.strip()
        for marker in (DEVICE_MARKER, KEY_MARKER):
            if line.startswith(marker) and marker not in found:
                found[marker] = line[len(marker):].strip()
    return found


async def _dispatch(store, dispatch_id):
    return await store.db.prepare(
        "SELECT dispatch_id, user_id, node_ref, device_id, state, kind FROM oracle_mesh_dispatch "
        "WHERE dispatch_id=?").bind(dispatch_id).first()


async def _create_dispatch(store, *, node_ref, user_id, command_text, now, dispatch_id=None):
    dispatch_id = dispatch_id or "dsp_" + secrets.token_hex(16)
    token = secrets.token_hex(16)
    expires = _stamp(now + timedelta(seconds=HANDOFF_TTL_SECONDS))
    created = _stamp(now)
    await store.db.prepare(
        "INSERT INTO oracle_mesh_dispatch "
        "(dispatch_id, user_id, run_id, command_id, tool_request_ref, request_id, "
        "revision_ref, evidence_ref, request_fingerprint, account_ref, workspace_ref, "
        "device_id, binding_ref, node_ref, root_ref, path_relative, file_path, "
        "kind, command_text, tool_call_ref, read_only, nonce_sha256, state, expires_at, "
        "created_at, user_mode) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, 'command', ?, NULL, 0, "
        "NULL, 'pending', ?, ?, 0)"
    ).bind(
        dispatch_id, user_id, "rundm_" + token, "cmddm_" + token, "reqdm_" + token,
        "reqdm_" + token, "revdm_" + token, "evidm_" + token, _hash(dispatch_id + token),
        "acctdm", "workdm", node_ref, node_ref, "padiem-helper", "direct-handoff",
        "padiem-direct-handoff", command_text, expires, created,
    ).run()
    return dispatch_id


async def start(store, *, user_id, link_id, now, enabled, door_origin, report_origin):
    """Open one attempt for a managed, keyless link; the caller must be the server's own.

    The device id tag comes from the link's own claimed pairing code. A link an administrator adopted
    has none: it starts only on a node Mesh sees now that no other active link uses, and carries the
    unbound tag until that node's first answer names the device (see ``_bind``).
    """
    if enabled is not True or not door_origin or not report_origin:
        return None
    if not isinstance(link_id, str) or not link_id:
        return None
    link = await store._first(_LINK, link_id)
    if link is None or link.get("user_id") != user_id:
        return None
    key = await store.db.prepare("SELECT 1 FROM pc_device_keys WHERE link_id=?").bind(link_id).first()
    if key is not None:
        return None
    tag = await store.db.prepare(
        "SELECT tag_sha256 FROM pc_pairing_codes AS c WHERE c.state='claimed' AND c.user_id=? "
        "AND c.mesh_node_id=? ORDER BY c.claimed_at DESC LIMIT 1").bind(user_id, link["mesh_node_id"]).first()
    if tag is not None:
        tag_sha = tag["tag_sha256"]
    elif not await node_is_known(store, link):
        return None  # no pairing code names the device, so the node itself must be one Mesh knows
    else:
        tag_sha = UNBOUND_TAG  # bound by the node's own first answer, never by the request
    handoff_id = "pcdh_" + secrets.token_hex(16)
    first = "dsp_" + secrets.token_hex(16)
    expires = _stamp(now + timedelta(seconds=HANDOFF_TTL_SECONDS))
    try:
        inserted = await store._first(
            "INSERT INTO queue_helper_direct_handoffs "
            "(handoff_id, link_id, user_id, device_tag_sha256, mesh_node_id, stage, "
            "first_dispatch_id, created_at, expires_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, 'key', ?, ?, ?, ?) RETURNING handoff_id",
            handoff_id, link_id, user_id, tag_sha, link["mesh_node_id"],
            first, _stamp(now), expires, _stamp(now))
    except Exception as exc:
        if "unique" in str(exc).lower() or "constraint" in str(exc).lower():
            return None
        raise
    if inserted is None:
        return None
    try:
        await _create_dispatch(store, node_ref=link["mesh_node_id"], user_id=user_id,
                               command_text=step_one_command(first), now=now, dispatch_id=first)
    except Exception as failed:
        await _fail(store, handoff_id, now)
        raise failed
    return {"handoff_id": handoff_id, "first_dispatch_id": first, "expires_at": expires}


async def on_command_output(store, *, dispatch_id, output, node, now, enabled, door_origin,
                            report_origin):
    """Advance one attempt from the output of the dispatch that just finished on ``node``."""
    if enabled is not True:
        return {"outcome": "unknown"}
    row = await store.db.prepare(
        "SELECT * FROM queue_helper_direct_handoffs WHERE first_dispatch_id=? OR second_dispatch_id=?"
    ).bind(dispatch_id, dispatch_id).first()
    if row is None:
        return {"outcome": "unknown"}
    asked = await _dispatch(store, dispatch_id)
    if asked is None or asked["state"] not in ("done", "failed", "received"):
        return {"outcome": "refused"}
    if str(node or "") != str(row["mesh_node_id"]) or str(asked["node_ref"]) != str(row["mesh_node_id"]):
        await _fail(store, row["handoff_id"], now)
        return {"outcome": "refused"}
    if str(row["expires_at"]) <= _stamp(now):
        await _fail(store, row["handoff_id"], now)
        return {"outcome": "expired"}
    if row["stage"] == KEY and dispatch_id == row["first_dispatch_id"]:
        found = _output_lines(output)
        device_id = found.get(DEVICE_MARKER, "")
        public = found.get(KEY_MARKER, "")
        if DEVICE_ID.fullmatch(device_id) is None or _HEX_32.fullmatch(public) is None:
            await _fail(store, row["handoff_id"], now)
            return {"outcome": "refused"}
        if row["device_tag_sha256"] == UNBOUND_TAG:
            if not await _bind(store, row, _hash(device_id), now):
                await _fail(store, row["handoff_id"], now)
                return {"outcome": "refused"}
        elif _hash(device_id) != row["device_tag_sha256"]:
            await _fail(store, row["handoff_id"], now)
            return {"outcome": "refused"}
        ticket = await store.seal_direct_migration_ticket(
            user_id=row["user_id"], link_id=row["link_id"], device_id=device_id, now=now)
        if not isinstance(ticket, dict):
            await _fail(store, row["handoff_id"], now)
            return {"outcome": "refused"}
        payload = {"v": 1, "handle": ticket["handle"], "device_id": device_id,
                   "expires_at": ticket["expires_at"], "door_origin": door_origin,
                   "report_origin": report_origin}
        envelope = seal_for_pc(public, payload)
        second = "dsp_" + secrets.token_hex(16)  # the round's result file is named after it
        await _create_dispatch(store, node_ref=row["mesh_node_id"], user_id=row["user_id"],
                               command_text=step_two_command(envelope, second), now=now,
                               dispatch_id=second)
        await store.db.prepare(
            "UPDATE queue_helper_direct_handoffs SET stage='sealed', pc_public=?, "
            "second_dispatch_id=?, updated_at=? WHERE handoff_id=? AND stage='key'"
        ).bind(public, second, _stamp(now), row["handoff_id"]).run()
        return {"outcome": "sealed", "handoff_id": row["handoff_id"]}
    if row["stage"] == SEALED and dispatch_id == row["second_dispatch_id"]:
        text = output.decode("utf-8", "replace") if isinstance(output, (bytes, bytearray)) else str(output)
        word = DONE if DONE_MARKER in text and asked["state"] in ("received", "done") else FAILED
        await store.db.prepare(
            "UPDATE queue_helper_direct_handoffs SET stage=?, updated_at=? WHERE handoff_id=? AND stage='sealed'"
        ).bind(word, _stamp(now), row["handoff_id"]).run()
        return {"outcome": word, "handoff_id": row["handoff_id"]}
    return {"outcome": "unknown"}


async def _bind(store, row, tag_sha, now) -> bool:
    """Bind the device id the node answered with to a code-less link's handoff, once, if it may be."""
    link = await store._first(_LINK, row["link_id"])
    if (link is None or link["user_id"] != row["user_id"] or link["mesh_node_id"] != row["mesh_node_id"]
            or await has_own_pairing_code(store, link) or not await node_is_known(store, link)
            or not await tag_may_bind(store, link, tag_sha)):
        return False
    bound = await store._first(
        "UPDATE queue_helper_direct_handoffs SET device_tag_sha256=?, updated_at=? "
        "WHERE handoff_id=? AND stage='key' AND device_tag_sha256=? RETURNING handoff_id",
        tag_sha, _stamp(now), row["handoff_id"], UNBOUND_TAG)
    return bound is not None


async def finish(store, *, dispatch_id, outcome, now):
    """A handoff dispatch that ended without a usable output ends the attempt as failed."""
    row = await store.db.prepare(
        "SELECT handoff_id, stage FROM queue_helper_direct_handoffs "
        "WHERE (first_dispatch_id=? OR second_dispatch_id=?) AND stage IN ('key','sealed')"
    ).bind(dispatch_id, dispatch_id).first()
    if row is None:
        return None
    if row["stage"] == KEY or outcome != "done":
        await _fail(store, row["handoff_id"], now)
    return {"outcome": "failed"}


async def _fail(store, handoff_id, now):
    await store.db.prepare(
        "UPDATE queue_helper_direct_handoffs SET stage='failed', failed_at=?, updated_at=? "
        "WHERE handoff_id=? AND stage IN ('key','sealed')"
    ).bind(_stamp(now), _stamp(now), handoff_id).run()

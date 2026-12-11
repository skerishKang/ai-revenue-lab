"""#9758 stage 2 completion - a phone registers without a Mesh observation.

The PC path is unchanged: a key registration without the trusted
observation stays pending. A phone-kind registration instead creates its
own pending link (server-derived node id, no roots), and the first signed
connect promotes that link to active. Driven against the real stores over
the real queue schema; no HTTP layer is needed to prove the contract.
"""
from __future__ import annotations

import asyncio
import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

QUEUE = Path(__file__).resolve().parents[1]
CHAT = QUEUE.with_name("padiem-chat")
import sys  # noqa: E402

for _path in (QUEUE, CHAT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from schema import open_queue  # noqa: E402

from pc_device_key_store import PcDeviceKeyStore  # noqa: E402

from app.pc_device_key_wire import connect_message  # noqa: E402
from app.pc_device_pairing_store import D1PcPairingStore  # noqa: E402

NOW = datetime(2026, 12, 11, 1, 0, tzinfo=timezone.utc)
OWNER = "account-alpha"
SOURCE = hashlib.sha256(b"phone-registration-test").hexdigest()
WRAP_CONTEXT = b"padiem-pc-device-key-wrap:v1"


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=30))


class _Store:
    def __init__(self, tmp_path):
        connection, self.db = open_queue(str(tmp_path / "queue.sqlite3"))
        self.conn = connection
        self.pairing = D1PcPairingStore(self.db)
        self.keys = PcDeviceKeyStore(self.db)
        self.keys._now = lambda: NOW

    async def issue(self, *, issued_at=None):
        return await self.pairing.issue_code(user_id=OWNER, issued_at=issued_at or NOW)

    def register(self, issued, wrap, *, kind: str | None = "phone", token=None, extra=None,
                 shares=None):
        registration = {
            "wrap_public": wrap.public_key().public_bytes_raw().hex(),
            "source_sha256": SOURCE,
        }
        if kind is not None:
            registration["device_kind"] = kind
        if shares is not None:
            registration["shares"] = shares
        if extra:
            registration.update(extra)
        return _run(self.keys.register(
            code=issued["code"],
            install_token=token if token is not None else issued["install_token"],
            registration=registration,
        ))

    def link_rows(self):
        return self.conn.execute(
            "SELECT mesh_node_id, state, device_kind, roots_json FROM pc_device_links"
        ).fetchall()

    def connect(self, key, node):
        body_sha = hashlib.sha256(b"{}").hexdigest()
        sent_at = str(int(NOW.timestamp()))
        nonce = secrets.token_hex(16)
        proof = {
            "public": key.public_key().public_bytes_raw().hex(),
            "sent_at": sent_at,
            "nonce": nonce,
            "signature": key.sign(connect_message(sent_at, nonce, body_sha)).hex(),
            "source_sha256": SOURCE,
        }
        return _run(self.keys.authorize_connect(
            node=node, body_sha256=body_sha, device_proof=proof))


def _unwrap(sealed, recipient):
    sender = bytes.fromhex(sealed["ephemeral_public"])
    shared = recipient.exchange(X25519PublicKey.from_public_bytes(sender))
    wrap_key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None,
                    info=WRAP_CONTEXT).derive(shared)
    seed = AESGCM(wrap_key).decrypt(
        bytes.fromhex(sealed["nonce"]), bytes.fromhex(sealed["ciphertext"]),
        WRAP_CONTEXT + sender + recipient.public_key().public_bytes_raw(),
    )
    return Ed25519PrivateKey.from_private_bytes(seed)


def test_phone_registration_issues_pending_link_without_observation(tmp_path):
    store = _Store(tmp_path)
    issued = _run(store.issue())
    wrap = X25519PrivateKey.generate()
    result = store.register(issued, wrap)
    assert result["outcome"] == "issued", result
    key = _unwrap(result["device_key"], wrap)
    assert result["node"].startswith("phone-")
    assert key.public_key().public_bytes_raw()  # the sealed key opens
    rows = store.link_rows()
    assert len(rows) == 1
    node, state, kind, roots = rows[0]
    assert node == result["node"]
    assert state == "pending_verification"
    assert kind == "phone"
    assert roots == "[]"
    # Pending is not usable: a signed connect is the promotion, and before
    # it the door still refuses signer-shaped checks on other surfaces.
    assert store.connect(key, node)["outcome"] == "verified"
    rows = store.link_rows()
    assert rows[0][1] == "active"


def test_phone_registration_refusals_and_reuse(tmp_path):
    store = _Store(tmp_path)

    expired = _run(store.issue(issued_at=NOW - timedelta(minutes=11)))
    wrap = X25519PrivateKey.generate()
    assert store.register(expired, wrap)["outcome"] == "unknown"
    assert store.link_rows() == []

    issued = _run(store.issue())
    assert store.register(issued, wrap, token="not-the-token")["outcome"] == "unknown"
    assert store.link_rows() == []

    assert store.register(issued, wrap, extra={"node": "node//spoofed"})["outcome"] == "unknown"
    assert store.link_rows() == []

    first = store.register(issued, wrap)
    assert first["outcome"] == "issued", first
    assert store.register(issued, wrap)["outcome"] == "unknown"  # code consumed

    second_code = _run(store.issue())
    second = store.register(second_code, wrap)
    assert second["outcome"] == "issued", second
    assert second["node"] == first["node"]
    assert len(store.link_rows()) == 1


def test_pc_registration_without_observation_still_waits(tmp_path):
    store = _Store(tmp_path)
    issued = _run(store.issue())
    wrap = X25519PrivateKey.generate()
    result = store.register(issued, wrap, kind=None)
    assert result["outcome"] == "pending"
    assert store.link_rows() == []
    assert store.conn.execute("SELECT COUNT(*) FROM pc_device_keys").fetchone()[0] == 0


def _roots_of(store):
    import json

    row = store.conn.execute(
        "SELECT roots_json FROM pc_device_links WHERE device_kind='phone'"
    ).fetchone()
    return json.loads(row[0]) if row else []


def test_phone_registration_seeds_only_valid_share_candidates(tmp_path):
    store = _Store(tmp_path)
    download = "/storage/emulated/0/Download"
    pictures = "/storage/emulated/0/Pictures"
    issued = _run(store.issue())
    wrap = X25519PrivateKey.generate()
    result = store.register(issued, wrap, shares=[
        download, "relative/path", pictures, download + "/../escape",
    ])
    assert result["outcome"] == "issued", result
    roots = _roots_of(store)
    assert [root["path"] for root in roots] == [download, pictures]
    assert all(root["state"] == "candidate" for root in roots)

    # A fresh registration from the same wrap refreshes the candidate list
    # instead of adding a second link.
    second_code = _run(store.issue())
    second = store.register(second_code, wrap, shares=[pictures])
    assert second["outcome"] == "issued", second
    assert second["node"] == result["node"]
    assert [root["path"] for root in _roots_of(store)] == [pictures]


def test_phone_registration_over_the_candidate_cap_is_refused(tmp_path):
    store = _Store(tmp_path)
    issued = _run(store.issue())
    wrap = X25519PrivateKey.generate()
    shares = [f"/storage/emulated/0/folder-{index}" for index in range(9)]
    assert store.register(issued, wrap, shares=shares)["outcome"] == "unknown"
    assert store.link_rows() == []

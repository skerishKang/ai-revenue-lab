"""#9124 direct migration on the helper: an already-linked PC opens its one-use ticket.

Synthetic material, in-memory keys, no sockets. The ticket's handle and the key never reach
stdout, stderr or the log.
"""
from __future__ import annotations

import json
import logging
import secrets
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from claw_connect import WEB_URL, helper_device_registration as registration
from claw_connect import helper_direct_migration as migration
from claw_connect import helper_door_client as door
from claw_connect import helper_install_startup as startup
from claw_connect import user_helper_provisioning as provisioning
from claw_connect.device_key_storage import DeviceKey, DeviceKeyRefused

NOW = datetime(2026, 12, 20, 2, tzinfo=timezone.utc)
STAMP = "2026-12-20T02:10:00.000Z"
TAG = "pd-4717abcd"
NODE = "node//fixture123456"


def _envelope(public, seed):
    recipient = X25519PublicKey.from_public_bytes(bytes.fromhex(public))
    private = X25519PrivateKey.generate()
    sender = private.public_key().public_bytes_raw()
    context = registration.KEY_WRAP_CONTEXT
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=context).derive(
        private.exchange(recipient))
    nonce = secrets.token_bytes(12)
    sealed = AESGCM(key).encrypt(nonce, seed, context + sender + recipient.public_bytes_raw())
    return {"version": "1", "ephemeral_public": sender.hex(), "nonce": nonce.hex(),
            "ciphertext": sealed.hex()}


class Wire:
    def __init__(self, status=201):
        self.handle = secrets.token_hex(32)
        self.activation = (self.handle + "." + STAMP).encode("ascii")
        self.record = TAG.encode("ascii") + b"\n" + self.activation
        self.status = status
        self.key = Ed25519PrivateKey.generate()
        self.posted = []
        self.kept = []

    def store(self, path, *, node, seed):
        self.kept.append(DeviceKey(node=node, seed=seed))

    def factory(self, host):
        def post(path, headers, body):
            data = json.loads(body)
            self.posted.append((host, path, data))
            if self.status != 201:
                return door.DoorAnswer(self.status, {}, b'{"ok":false}')
            return door.DoorAnswer(201, {}, json.dumps({
                "ok": True, "node": NODE,
                "device_key": _envelope(data["device_key_wrap_public"], self.key.private_bytes_raw()),
            }).encode())
        return post


def test_the_ticket_is_opened_once_with_this_pcs_own_device_id(capsys, caplog):
    wire = Wire()
    with caplog.at_level(logging.DEBUG):
        outcome = migration.activate_direct_migration(
            wire.activation, device_id=TAG, now=NOW, post_factory=wire.factory, store=wire.store)
    assert outcome == "issued"
    assert len(wire.posted) == 1
    host, path, data = wire.posted[0]
    assert host == urlsplit(WEB_URL).hostname and path == registration.CLAIM_PATH
    assert data == {"direct_handle": wire.handle, "install_tag": TAG,
                    "device_key_wrap_public": data["device_key_wrap_public"]}
    assert len(wire.kept) == 1 and wire.kept[0].node == NODE
    shown = capsys.readouterr()
    written = shown.out + shown.err + caplog.text
    assert wire.handle not in written and wire.key.private_bytes_raw().hex() not in written


@pytest.mark.parametrize("status", [404, 400, 409, 429, 500])
def test_any_refusal_starts_nothing_and_keeps_no_key(status, capsys, caplog):
    wire = Wire(status)
    with caplog.at_level(logging.DEBUG):
        outcome = migration.activate_direct_migration(
            wire.activation, device_id=TAG, now=NOW, post_factory=wire.factory, store=wire.store)
    assert outcome != "issued"
    assert not wire.kept
    shown = capsys.readouterr()
    assert wire.handle not in shown.out + shown.err + caplog.text


def test_an_expired_ticket_never_contacts_chat():
    wire = Wire()
    outcome = migration.activate_direct_migration(
        wire.activation, device_id=TAG, now=datetime.fromisoformat(STAMP),
        post_factory=wire.factory, store=wire.store)
    assert outcome == "expired"
    assert not wire.posted and not wire.kept


@pytest.mark.parametrize("broken", [b"", b"?", b"a" * 64 + b"." + STAMP.encode() + b"\n"])
def test_a_malformed_ticket_never_contacts_chat(broken):
    wire = Wire()
    outcome = migration.activate_direct_migration(
        broken, device_id=TAG, now=NOW, post_factory=wire.factory, store=wire.store)
    assert outcome == "refused"
    assert not wire.posted and not wire.kept


class Security:
    user = "S-1-5-21-101-202-303-1001"

    def __init__(self, directory, owner=provisioning.ADMINISTRATORS_SID):
        self.directory = directory
        self.links = set()
        self.owners = {directory: owner}
        self.acls = {
            directory: f"O:{owner}D:PAI(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;0x1200a9;;;{self.user})",
        }

    def add(self, path: Path, owner=provisioning.ADMINISTRATORS_SID):
        self.owners[path] = owner
        self.acls[path] = f"O:{owner}D:PAI(A;;FA;;;SY)(A;;FA;;;BA)(A;;FR;;;{self.user})"

    def current_user_sid(self):
        return self.user

    def owner_sid(self, path):
        return self.owners[Path(path)]

    def describe(self, path):
        return self.acls[Path(path)]

    def canonical(self, sddl):
        return sddl

    def is_link(self, path):
        return Path(path) in self.links


def _ticket(tmp_path, wire, security, *, name="helper-direct.ticket", tag=TAG, body=None):
    path = tmp_path / name
    path.write_bytes(wire.record if body is None else body)
    security.add(path)
    return path


def test_only_this_pcs_trusted_ticket_is_read(tmp_path):
    security = Security(tmp_path)
    wire = Wire()
    _ticket(tmp_path, wire, security)
    secret = str(tmp_path / "helper.secret")
    assert startup.read_direct_ticket(secret, device_id=TAG, security=security) == wire.activation
    assert startup.read_direct_ticket(secret, device_id="pd-4717abce", security=security) is None
    security.owners[tmp_path / "helper-direct.ticket"] = security.user
    assert startup.read_direct_ticket(secret, device_id=TAG, security=security) is None


class FakeHandle:
    def __init__(self):
        self.stopped = False

    def stop(self):
        self.stopped = True


@pytest.fixture
def helper(tmp_path, monkeypatch):
    from claw_connect import device_key_storage, helper_direct_jobs, helper_direct_settings

    security = Security(tmp_path)
    secret = tmp_path / "helper.secret"
    secret.write_bytes(b"fixture")
    wire = Wire()
    started = []
    monkeypatch.setattr(startup, "_security", lambda _: security)
    monkeypatch.setattr(startup, "_utc_now", lambda: NOW)
    monkeypatch.setattr(door, "https_post", wire.factory)
    monkeypatch.setattr(device_key_storage, "store_device_key", wire.store)

    def load(path):
        if not wire.kept:
            raise DeviceKeyRefused("no_key")
        return wire.kept[-1]

    monkeypatch.setattr(device_key_storage, "load_device_key", load)
    monkeypatch.setattr(helper_direct_jobs, "start_direct_helper",
                        lambda **kw: started.append(kw) or FakeHandle())
    return wire, security, started, str(secret), tmp_path


def _settings_folder(tmp_path):
    path = tmp_path / "helper-direct.json"
    path.write_bytes(b'{"version":1}')
    return path


def test_the_ticket_alone_starts_nothing_and_never_contacts_chat(helper):
    wire, security, started, secret, tmp_path = helper
    _ticket(tmp_path, wire, security)
    assert startup.start_helper_path(device_id=TAG, secret_file=secret, secret=b"fixture") is None
    assert not wire.posted and not wire.kept and not started


def test_with_settings_and_no_key_the_ticket_issues_the_key_and_starts_the_direct_loop(helper):
    wire, security, started, secret, tmp_path = helper
    _settings_folder(tmp_path)
    _ticket(tmp_path, wire, security)
    handle = startup.start_helper_path(device_id=TAG, secret_file=secret, secret=b"fixture")
    assert handle is not None
    handle._thread.join(10)
    assert len(wire.kept) == 1 and len(wire.posted) == 1
    assert started == [{"secret_file": secret, "secret": b"fixture"}]
    handle.stop()
    assert handle._handle.stopped


def test_a_refused_ticket_leaves_the_old_path_alone(helper):
    wire, security, started, secret, tmp_path = helper
    wire.status = 404
    _settings_folder(tmp_path)
    _ticket(tmp_path, wire, security)
    handle = startup.start_helper_path(device_id=TAG, secret_file=secret, secret=b"fixture")
    assert handle is not None
    handle._thread.join(10)
    assert len(wire.posted) == 1 and not wire.kept and not started
    handle.stop()


def test_a_helper_that_already_holds_its_key_does_not_open_the_ticket(helper):
    wire, security, started, secret, tmp_path = helper
    wire.kept.append(DeviceKey(node=NODE, seed=b"k" * 32))
    _settings_folder(tmp_path)
    _ticket(tmp_path, wire, security)
    handle = startup.start_helper_path(device_id=TAG, secret_file=secret, secret=b"fixture")
    assert isinstance(handle, FakeHandle)
    assert not wire.posted and len(wire.kept) == 1
    assert len(started) == 1

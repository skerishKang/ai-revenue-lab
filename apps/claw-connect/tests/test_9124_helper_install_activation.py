"""An installer handoff, with synthetic material, in-memory keys and no sockets."""
from __future__ import annotations

import hashlib
import json
import secrets
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from claw_connect import WEB_URL, helper_install_ticket as install
from claw_connect import helper_device_registration as registration
from claw_connect import helper_door_client as door
from claw_connect import user_helper_provisioning as provisioning
from claw_connect.device_key_storage import DeviceKey

NOW = datetime(2026, 12, 15, 2, tzinfo=timezone.utc)
STAMP = "2026-12-15T02:10:00.000Z"
TAG = "pd-0d89cd8b"
CHAT = urlsplit(WEB_URL).hostname
DIRECT = "door.invalid"
NODE = "node//fixture123456"


def _answer(status, data):
    return door.DoorAnswer(status, {}, json.dumps(data).encode())


def _envelope(public, seed):
    recipient = X25519PublicKey.from_public_bytes(bytes.fromhex(public))
    private = X25519PrivateKey.generate()
    sender = private.public_key().public_bytes_raw()
    context = registration.KEY_WRAP_CONTEXT
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=context).derive(private.exchange(recipient))
    nonce = secrets.token_bytes(12)
    sealed = AESGCM(key).encrypt(nonce, seed, context + sender + recipient.public_bytes_raw())
    return {"version": "1", "ephemeral_public": sender.hex(), "nonce": nonce.hex(), "ciphertext": sealed.hex()}


class Wire:
    def __init__(self):
        self.handle = secrets.token_hex(32)
        self.activation = self.handle + "." + STAMP
        self.record = (TAG + "\n" + self.activation).encode("ascii")
        self.exchange = {"install_handle": self.handle, "install_tag": TAG}
        self.ticket: dict = {"code": "ABCDEFGHJKLM", "install_token": "pt_" + secrets.token_hex(16), "expires_at": STAMP}
        self.reply = {"ok": True, "ticket": self.ticket, "door_origin": "https://" + DIRECT}
        self.key = Ed25519PrivateKey.generate()
        self.calls = []
        self.kept = []
        self.now = NOW

    def store(self, path, *, node, seed):
        self.kept.append((path, DeviceKey(node=node, seed=seed)))

    def load(self, path):
        return self.kept[-1][1]

    def factory(self, host):
        def post(path, headers, body):
            data = json.loads(body)
            self.calls.append((host, path, headers, data))
            return self.answer(data)
        return post

    def answer(self, data):
        if "install_handle" in data:
            return _answer(200, self.reply)
        if "code" in data:
            envelope = _envelope(data[registration.WRAP_PUBLIC_FIELD], self.key.private_bytes_raw())
            return _answer(201, {"ok": True, "device_key": envelope, "node": NODE})
        return _answer(200, {"ok": True, "connected": True, "pc": NODE[-6:], "server_time": int(self.now.timestamp())})

    def run(self, *, wait=lambda seconds: pytest.fail("unexpected wait")):
        return install.activate_install(
            self.activation, device_id=TAG, now=lambda: self.now, post_factory=self.factory,
            store=self.store, load=self.load, wait=wait)

    def check_connected(self):
        exchange, claim, connect = self.calls
        front = (CHAT, registration.CLAIM_PATH, {"Content-Type": "application/json"})
        assert exchange == (*front, self.exchange)
        assert claim[:3] == front
        assert set(claim[3]) == {"code", "install_token", registration.WRAP_PUBLIC_FIELD}
        assert all(claim[3][field] == self.ticket[field] for field in ("code", "install_token"))
        [(path, stored)] = self.kept
        assert path is None and stored.node == NODE
        assert connect[:2] == (DIRECT, door.CONNECT_PATH)
        headers = connect[2]
        assert headers[door.PUBLIC_KEY_HEADER] == stored.public_hex == self.key.public_key().public_bytes_raw().hex()
        assert headers[door.TIME_HEADER] == str(int(self.now.timestamp()))
        assert connect[3] == {"node": NODE}
        digest = hashlib.sha256(json.dumps(connect[3], separators=(",", ":")).encode()).hexdigest()
        message = door.connect_message(headers[door.TIME_HEADER], headers[door.NONCE_HEADER], digest)
        self.key.public_key().verify(bytes.fromhex(headers[door.PROOF_HEADER]), message)


def test_handle_claim_and_single_signed_connect_are_separate_requests():
    wire = Wire()
    assert wire.run() == door.CONNECTED
    wire.check_connected()


@pytest.mark.parametrize("stage", ["claim", "store", "load", "wrong_key", "knock", "timeout", "expired"])
def test_terminal_failure_after_exchange_reports_only_the_handle_and_tag_once(stage, caplog, capsys):
    wire = Wire()
    normal = wire.answer

    def fail(*args, **kwargs):
        raise OSError(wire.handle)

    def answer(data):
        if "failed" in data:
            return fail()
        if "code" in data and stage == "claim":
            return _answer(404, {"ok": False})
        if "node" in data:
            if stage == "timeout":
                return fail()
            if stage == "knock":
                return _answer(429, {"ok": False})
        return normal(data)

    def load(path):
        if stage == "load":
            return fail()
        if stage == "wrong_key":
            return DeviceKey(node=NODE, seed=secrets.token_bytes(32))
        if stage == "expired":
            wire.now = datetime.fromisoformat(STAMP)
        return wire.kept[-1][1]

    wire.answer = answer
    wire.load = load
    if stage == "store":
        wire.store = fail
    assert wire.run() != door.CONNECTED
    paths = [registration.CLAIM_PATH, registration.CLAIM_PATH]
    if stage in ("knock", "timeout"):
        paths.append(door.CONNECT_PATH)
    assert [path for _, path, _, _ in wire.calls] == [*paths, registration.CLAIM_PATH]
    assert wire.calls[-1] == (CHAT, registration.CLAIM_PATH, {"Content-Type": "application/json"},
                              {**wire.exchange, "failed": True})
    assert capsys.readouterr() == ("", "")
    assert all(value not in caplog.text for value in (wire.handle, wire.ticket["code"], wire.ticket["install_token"]))


@pytest.mark.parametrize("change", [
    {"ok": 1}, {"extra": True}, {"ticket": None}, {"door_origin": "http://door.invalid"},
    {"door_origin": "https://door.invalid/path"}, {"door_origin": "https://door.invalid:444"},
    {"door_origin": "https://@door.invalid"}, {"door_origin": "https://door.invalid#"},
    {"door_origin": "https://door.invalid\n"}, {"door_origin": "https://door.invalid?arg"},
])
def test_invalid_exchange_is_not_a_ticket_or_a_reason_to_retry(change):
    wire = Wire()
    wire.reply.update(change)
    assert wire.run() == door.REFUSED
    assert len(wire.calls) == 1 and not wire.kept


def test_duplicate_fields_and_mismatched_expiry_cannot_reach_claim():
    wire = Wire()
    wire.ticket["expires_at"] = "2026-12-15T02:11:00.000Z"
    assert wire.run() == door.REFUSED
    assert len(wire.calls) == 1 and not wire.kept
    wire.ticket["expires_at"] = STAMP
    duplicate = b'{"ok":false,' + json.dumps(wire.reply).encode()[1:]
    wire.answer = lambda data: door.DoorAnswer(200, {}, duplicate)
    assert wire.run() == door.REFUSED
    assert len(wire.calls) == 2 and not wire.kept


@pytest.mark.parametrize("field", ["code", "install_token", "extra"])
def test_exchange_requires_the_exact_nested_ticket_before_consuming_it(field):
    wire = Wire()
    if field == "extra":
        wire.ticket[field] = True
    else:
        del wire.ticket[field]
    assert wire.run() == door.REFUSED
    assert [body for _, _, _, body in wire.calls] == [wire.exchange]
    assert not wire.kept


@pytest.mark.parametrize("stage", ["exchange", "claim"])
def test_expiry_in_flight_never_replaces_the_key_or_connects(stage):
    wire = Wire()
    normal = wire.answer

    def answer(data):
        if ("install_handle" if stage == "exchange" else "code") in data:
            wire.now = datetime.fromisoformat(STAMP)
        return normal(data)

    wire.answer = answer
    assert wire.run() != door.CONNECTED
    assert not wire.kept
    assert all(path == registration.CLAIM_PATH for _, path, _, _ in wire.calls)
    assert wire.calls[-1][3] == {**wire.exchange, "failed": True}


@pytest.mark.parametrize("status", [400, 403, 404, 410, 429, 503])
def test_no_retry_after_refusal_or_without_a_throttle_delay(status):
    wire = Wire()
    wire.answer = lambda data: _answer(status, {"ok": False})
    assert wire.run() != door.CONNECTED
    assert [body for _, _, _, body in wire.calls] == [wire.exchange]
    assert not wire.kept


@pytest.mark.parametrize("stage", ["exchange", "claim"])
def test_wait_for_observation_and_retry_after_without_replaying_consumed_handles(stage):
    wire = Wire()
    normal = wire.answer
    pauses = []
    pending = [_answer(409, {"ok": False}), door.DoorAnswer(429, {"retry-after": "37"}, b"")]

    def answer(data):
        if pending and ("install_handle" if stage == "exchange" else "code") in data:
            return pending.pop(0)
        return normal(data)

    def wait(seconds):
        pauses.append(seconds)
        wire.now += timedelta(seconds=seconds)

    wire.answer = answer
    assert wire.run(wait=wait) == door.CONNECTED
    assert len(pauses) == 2 and pauses[0] > 0 and pauses[1] >= 37
    bodies = [body for _, _, _, body in wire.calls]
    assert bodies.count(wire.exchange) == (3 if stage == "exchange" else 1)
    assert [body for body in bodies if "node" in body] == [{"node": NODE}]
    wraps = {body[registration.WRAP_PUBLIC_FIELD] for body in bodies if "code" in body}
    assert len(wraps) == (1 if stage == "exchange" else 3)


def test_wait_rechecks_time_and_can_be_interrupted_even_with_a_fixed_clock():
    for cancelled in (False, True):
        wire = Wire()
        wire.answer = lambda data: _answer(409, {"ok": False})
        pauses = []

        def wait(seconds):
            pauses.append(seconds)
            if not cancelled:
                wire.now = datetime.fromisoformat(STAMP)
            return cancelled

        assert wire.run(wait=wait) != door.CONNECTED
        assert len(pauses) == 1 and len(wire.calls) == 1


def test_a_frozen_clock_cannot_extend_the_remaining_wait_budget():
    wire = Wire()
    wire.now = datetime.fromisoformat(STAMP) - timedelta(seconds=5)
    wire.answer = lambda data: _answer(409, {"ok": False})
    pauses = []

    def wait(seconds):
        pauses.append(seconds)
        assert seconds > 0 and sum(pauses) <= 5
        if sum(pauses) > 5:
            pytest.fail("exceeded ticket lifetime")

    assert wire.run(wait=wait) != door.CONNECTED
    assert pauses and len(wire.calls) == len(pauses) + 1


def test_throttle_delay_past_expiry_does_not_sleep_or_resend():
    wire = Wire()
    wire.answer = lambda data: door.DoorAnswer(429, {"retry-after": "7200"}, b"")
    assert wire.run() != door.CONNECTED
    assert len(wire.calls) == 1 and not wire.kept


class Security:
    user = "S-1-5-21-101-202-303-1001"

    def __init__(self, directory, owner=provisioning.ADMINISTRATORS_SID):
        self.file = directory / "helper-install.ticket"
        self.links = set()
        self.owners = {directory: owner, self.file: owner}
        self.acls = {
            directory: f"O:{owner}D:PAI(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;0x1200a9;;;{self.user})",
            self.file: f"O:{owner}D:PAI(A;;FA;;;SY)(A;;FA;;;BA)(A;;FR;;;{self.user})",
        }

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


@pytest.mark.parametrize("owner", [provisioning.ADMINISTRATORS_SID, provisioning.SYSTEM_SID])
def test_only_the_exact_installer_descriptor_is_accepted(tmp_path, owner):
    from claw_connect import helper_install_startup as startup

    security = Security(tmp_path, owner)
    wire = Wire()
    security.file.write_bytes(wire.record)
    activation = startup.read_activation(str(tmp_path / "helper.secret"), device_id=TAG, security=security)
    assert activation == wire.activation.encode("ascii")
    assert security.file.read_bytes() == wire.record


@pytest.mark.parametrize("target", ["file", "folder"])
@pytest.mark.parametrize("issue", ["owner", "reparse", "foreign", "extra", "inherited", "writable", "missing"])
def test_untrusted_files_or_parents_are_rejected_before_open(tmp_path, monkeypatch, target, issue):
    from claw_connect import helper_install_startup as startup

    security = Security(tmp_path)
    security.file.write_bytes(Wire().record)
    path = security.file if target == "file" else tmp_path
    if issue == "reparse":
        security.links.add(path)
    elif issue == "owner":
        security.owners[path] = security.user
    else:
        acl = security.acls[path]
        security.acls[path] = {
            "foreign": acl.replace(security.user, security.user + "2"),
            "extra": acl + "(A;;FR;;;WD)",
            "inherited": acl.replace("D:PAI", "D:AI"),
            "writable": acl.replace("FR", "FA").replace("0x1200a9", "FA"),
            "missing": acl.rsplit("(", 1)[0],
        }[issue]
    monkeypatch.setattr(Path, "open", lambda *a, **kw: pytest.fail("untrusted read"))
    assert startup.read_activation(str(tmp_path / "helper.secret"), device_id=TAG, security=security) is None


@pytest.fixture
def console(tmp_path, monkeypatch):
    from claw_connect import device_key_storage, helper_direct_jobs, helper_install_startup
    from claw_connect import user_helper_service as service
    from claw_connect import user_helper_share_candidates, user_helper_update_notice, user_helper_update_signal

    security = Security(tmp_path)
    secret = tmp_path / "helper.secret"
    secret.write_bytes(b"fixture")
    wire = Wire()
    started = []
    monkeypatch.setattr(helper_install_startup, "_security", lambda _: security)
    monkeypatch.setattr(helper_install_startup, "_utc_now", lambda: wire.now)
    monkeypatch.setattr(door, "https_post", wire.factory)
    monkeypatch.setattr(device_key_storage, "store_device_key", wire.store)
    monkeypatch.setattr(device_key_storage, "load_device_key", wire.load)
    monkeypatch.setattr(helper_direct_jobs, "start_direct_helper",
                        lambda **kw: started.append({key: value for key, value in kw.items() if key != "sessions"}))
    monkeypatch.setattr(user_helper_share_candidates, "share_candidate_refresh", lambda **kw: None)
    monkeypatch.setattr(user_helper_update_notice, "windows_notice", lambda **kw: lambda: None)
    monkeypatch.setattr(user_helper_update_signal, "announce_ready", lambda: None)
    monkeypatch.setattr(user_helper_update_signal, "update_requested", lambda: False)

    def run(on_pipe=lambda: None, tag=TAG):
        def serve(**kwargs):
            assert kwargs["device_id"] == tag and kwargs["secret"] == b"fixture"
            kwargs["announce_ready"]()
            assert not kwargs["update_requested"]()
            on_pipe()
            return service.ServeStats()

        monkeypatch.setattr(service, "serve_pipe", serve)
        assert service.main(["--device-id", tag, "--secret-file", str(secret)]) == 0

    return wire, security, started, run


@pytest.mark.parametrize("settings", [False, True])
def test_startup_serves_the_pipe_during_exchange_and_only_connects_once(console, settings, capsys):
    wire, security, started, run = console
    security.file.write_bytes(wire.record)
    if settings:
        security.file.with_name("helper-direct.json").write_bytes(b"{}")
    expected = {file.name: file.read_bytes() for file in security.file.parent.iterdir()}
    entered = threading.Event()
    connected = threading.Event()
    normal = wire.answer

    def answer(data):
        if not entered.wait(3):
            raise TimeoutError
        if "node" in data:
            connected.set()
        return normal(data)

    def on_pipe():
        entered.set()
        assert connected.wait(3)

    wire.answer = answer
    run(on_pipe)
    assert capsys.readouterr() == ("served=0 refused=0\n", "")
    assert not started
    wire.check_connected()
    assert expected == {file.name: file.read_bytes() for file in security.file.parent.iterdir()}


@pytest.mark.parametrize("bad", [
    "missing", "link", "expired", "uppercase", "non_ascii", "newline", "date", "tag", "malformed_tag", "separator",
])
def test_bad_activation_never_breaks_the_pipe_or_contacts_chat(console, bad):
    wire, security, started, run = console
    record = wire.activation.encode("ascii")
    tag = {"tag": "other", "malformed_tag": "pd-0d89cd8X"}.get(bad, TAG)
    if bad == "link":
        security.links.add(security.file)
    if bad == "expired":
        wire.now = datetime.fromisoformat(STAMP)
    if bad != "missing":
        activation = {
            "uppercase": b"A" + record[1:], "non_ascii": b"\xff" + record[1:], "newline": record + b"\n",
            "date": record.replace(b"12-15", b"13-15"),
        }.get(bad, record)
        separator = b"\r" if bad == "separator" else b"\n"
        security.file.write_bytes(tag.encode("ascii") + separator + activation)
    run(tag=tag)
    assert not wire.calls and not wire.kept and not started


def test_absent_or_stale_handoff_does_not_disable_regular_settings(console):
    wire, security, started, run = console
    security.file.with_name("helper-direct.json").write_bytes(b"{}")
    run()
    security.file.write_bytes(wire.record)
    wire.now = datetime.fromisoformat(STAMP)
    run()
    assert started == [{"secret_file": str(security.file.with_name("helper.secret")), "secret": b"fixture"}] * 2
    assert not wire.calls and not wire.kept


@pytest.mark.parametrize("tagged", [False, True])
def test_legacy_reinstall_ignores_an_unexpired_ticket_from_another_install(console, tagged):
    wire, security, started, run = console
    record = wire.record if tagged else wire.activation.encode("ascii")
    security.file.write_bytes(record)
    security.file.with_name("helper-direct.json").write_bytes(b"{}")
    assert wire.now < datetime.fromisoformat(STAMP)

    run(tag="pd-0d89cd8c")

    assert started == [{"secret_file": str(security.file.with_name("helper.secret")), "secret": b"fixture"}]
    assert not wire.calls and not wire.kept
    assert security.file.read_bytes() == record


def test_garbled_handoff_cannot_displace_existing_direct_settings(console):
    wire, security, started, run = console
    security.file.write_bytes((TAG + "\n").encode("ascii") + b"?" * len(wire.activation))
    security.file.with_name("helper-direct.json").write_bytes(b"{}")
    run()
    assert len(started) == 1 and not wire.calls and not wire.kept

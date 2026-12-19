"""#9124 A2 helper CLI: two one-shot modes, synthetic keys, no sockets, nothing secret printed."""
from __future__ import annotations

import base64
import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from claw_connect import helper_direct_handoff as handoff

NOW = datetime(2026, 12, 20, 2, tzinfo=timezone.utc)
DEVICE = "pd-4717abcd"
USER_SID = "S-1-5-21-101-202-303-1001"
SYSTEM = "S-1-5-18"
FOLDER_ACL = ("O:S-1-5-18D:PAI(A;OICI;FA;;;S-1-5-18)(A;OICI;FA;;;S-1-5-32-544)")


class Security:
    def __init__(self, root: Path):
        self.root = root
        self.acls = {str(root): FOLDER_ACL}
        self.links = set()

    def create_file(self, path, sddl, payload):
        target = Path(path)
        if target.exists():
            raise OSError("exists")
        target.write_bytes(payload)
        final = str(target)
        if final.endswith(".new"):
            final = final.rsplit(".", 2)[0]
        self.acls[final] = sddl

    def owner_sid(self, path):
        return self.acls[str(Path(path))].split("D:", 1)[0].split("O:", 1)[1].split("G:", 1)[0]

    def describe(self, path):
        return self.acls[str(Path(path))]

    def canonical(self, sddl):
        return sddl

    def is_link(self, path):
        return str(Path(path)) in self.links


@pytest.fixture
def vault(tmp_path):
    (tmp_path / "helper-status.json").write_text(
        json.dumps({"status": {"device_id": DEVICE}}), encoding="utf-8")
    return tmp_path, Security(tmp_path)


def _envelope(public_hex: str, payload: dict) -> str:
    recipient = X25519PublicKey.from_public_bytes(bytes.fromhex(public_hex))
    ephemeral = X25519PrivateKey.generate()
    shared = ephemeral.exchange(recipient)
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=handoff.WRAP_INFO).derive(shared)
    nonce = __import__("secrets").token_bytes(12)
    body = json.dumps(payload, separators=(",", ":")).encode("ascii")
    sealed = AESGCM(key).encrypt(nonce, body, handoff.WRAP_INFO + ephemeral.public_key().public_bytes_raw())
    raw = {"v": 1, "epk": ephemeral.public_key().public_bytes_raw().hex(),
           "nonce": nonce.hex(), "ct": sealed.hex()}
    return base64.b64encode(json.dumps(raw, separators=(",", ":")).encode("ascii")).decode("ascii")


def _payload(public_hex, *, expires=NOW + timedelta(minutes=5)):
    stamp = expires.strftime("%Y-%m-%dT%H:%M:%S.") + "%03dZ" % (expires.microsecond // 1000)
    return {"v": 1, "handle": "a" * 64, "device_id": DEVICE, "expires_at": stamp,
            "door_origin": "https://mcp.padiem.net", "report_origin": "https://chat.padiem.net"}


def test_round_one_prints_only_the_device_and_public_half_with_a_locked_key(vault, capsys):
    folder, security = vault
    device, public = handoff.create_key(folder, ttl_seconds=600, now=NOW, security=security)
    assert device == DEVICE and len(public) == 64
    key = folder / handoff.KEY_NAME
    acl = security.acls[str(key)]
    assert "S-1-5-18" in acl and "S-1-5-32-544" in acl and USER_SID not in acl and "WD" not in acl
    stored = json.loads(key.read_text(encoding="utf-8"))
    assert stored["expires_at"] == "2026-12-20T02:10:00.000Z"
    shown = capsys.readouterr()
    assert stored["private"] not in shown.out + shown.err


def test_an_unexpired_key_is_never_overwritten_and_a_loose_acl_is_refused(vault):
    folder, security = vault
    handoff.create_key(folder, ttl_seconds=600, now=NOW, security=security)
    key = folder / handoff.KEY_NAME
    before = key.read_bytes()
    with pytest.raises(handoff.HandoffRefused) as refused:
        handoff.create_key(folder, ttl_seconds=600, now=NOW + timedelta(minutes=1), security=security)
    assert refused.value.code == "key_exists"
    assert key.read_bytes() == before
    security.acls[str(key)] = security.acls[str(key)] + "(A;;FA;;;WD)"
    with pytest.raises(handoff.HandoffRefused) as loose:
        handoff.create_key(folder, ttl_seconds=600, now=NOW + timedelta(minutes=11), security=security)
    assert loose.value.code == "key_untrusted"
    assert key.read_bytes() == before


def test_round_two_writes_the_locked_files_deletes_the_key_and_never_prints_the_ticket(vault, capsys, caplog):
    folder, security = vault
    device, public = handoff.create_key(folder, ttl_seconds=600, now=NOW, security=security)
    envelope = _envelope(public, _payload(public))
    with caplog.at_level(logging.DEBUG):
        outcome = handoff.apply_envelope(envelope, folder, now=NOW + timedelta(minutes=1),
                                         security=security, user_sid=USER_SID)
    assert outcome == "done" and device == DEVICE
    assert not (folder / handoff.KEY_NAME).exists()
    ticket = (folder / handoff.TICKET_NAME).read_text(encoding="ascii")
    assert ticket == DEVICE + "\n" + "a" * 64 + ".2026-12-20T02:05:00.000Z"
    assert "S-1-5-21-101-202-303-1001" in security.acls[str(folder / handoff.TICKET_NAME)]
    settings = json.loads((folder / handoff.SETTINGS_NAME).read_text(encoding="utf-8"))
    assert settings == {"version": 1, "door_origin": "https://mcp.padiem.net",
                        "report_origin": "https://chat.padiem.net"}
    written = capsys.readouterr()
    assert "a" * 64 not in written.out + written.err + caplog.text


def test_an_existing_settings_file_is_not_overwritten(vault):
    folder, security = vault
    _device, public = handoff.create_key(folder, ttl_seconds=600, now=NOW, security=security)
    settings = folder / handoff.SETTINGS_NAME
    settings.write_text('{"version":1,"door_origin":"https://other.example","report_origin":"https://x.example"}',
                        encoding="utf-8")
    outcome = handoff.apply_envelope(_envelope(public, _payload(public)), folder,
                                     now=NOW, security=security, user_sid=USER_SID)
    assert outcome == "done"
    assert settings.read_text(encoding="utf-8").count("other.example") == 1


def test_an_expired_key_is_deleted_and_opens_nothing(vault):
    folder, security = vault
    _device, public = handoff.create_key(folder, ttl_seconds=600, now=NOW, security=security)
    late = NOW + timedelta(minutes=11)
    outcome = handoff.apply_envelope(_envelope(public, _payload(public, expires=late)),
                                     folder, now=late, security=security, user_sid=USER_SID)
    assert outcome == "expired"
    assert not (folder / handoff.KEY_NAME).exists()
    assert not (folder / handoff.TICKET_NAME).exists() and not (folder / handoff.SETTINGS_NAME).exists()


def test_the_cli_modes_print_markers_only(vault, capsys, monkeypatch):
    from claw_connect import user_helper_provisioning, user_helper_service

    folder, security = vault
    monkeypatch.setattr(handoff, "_security", lambda _: security)
    monkeypatch.setattr(handoff, "_console_user_sid", lambda: USER_SID)
    monkeypatch.setattr(user_helper_provisioning, "SECRET_DIR", folder)
    assert user_helper_service.main(["--direct-handoff-key", "--ttl", "600"]) == 0
    first = capsys.readouterr()
    lines = first.out.splitlines()
    assert lines[0] == handoff.DEVICE_MARKER + DEVICE and lines[1].startswith(handoff.KEY_MARKER)
    public = lines[1][len(handoff.KEY_MARKER):]
    envelope = _envelope(public, _payload(public, expires=datetime.now(timezone.utc) + timedelta(minutes=5)))
    assert user_helper_service.main(["--direct-handoff-apply", envelope]) == 0
    second = capsys.readouterr()
    assert second.out.strip() == handoff.DONE_MARKER
    assert "a" * 64 not in first.out + second.out + first.err + second.err

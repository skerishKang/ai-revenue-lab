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
# The descriptor the installer's own folder function writes: SYSTEM and the Administrators in full, the
# signed-in user read and execute (it has to run the helper from there); the Administrators own it.
FOLDER_ACL = ("O:S-1-5-32-544D:PAI(A;OICI;FA;;;S-1-5-18)(A;OICI;FA;;;S-1-5-32-544)"
              f"(A;OICI;0x1200a9;;;{USER_SID})")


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


def test_the_settings_file_round_two_writes_is_one_the_helpers_own_reader_accepts(vault):
    from claw_connect import helper_direct_settings

    folder, security = vault
    _device, public = handoff.create_key(folder, ttl_seconds=600, now=NOW, security=security)
    handoff.apply_envelope(_envelope(public, _payload(public)), folder, now=NOW,
                           security=security, user_sid=USER_SID)
    found = helper_direct_settings.read_direct_settings(folder, security=security)
    assert (found.door_host, found.report_host) == ("mcp.padiem.net", "chat.padiem.net")


def test_the_console_user_lookup_names_the_signed_in_user():
    import ctypes
    import sys

    if sys.platform != "win32":
        assert handoff._console_user_sid() is None
        return
    from claw_connect.user_helper_provisioning import WindowsSecurity

    # Only a process in the console session can be compared with the console user.
    own = ctypes.c_ulong()
    ctypes.windll.kernel32.ProcessIdToSessionId(ctypes.windll.kernel32.GetCurrentProcessId(), ctypes.byref(own))
    if own.value != ctypes.windll.kernel32.WTSGetActiveConsoleSessionId():
        pytest.skip("this process is not in the console session")
    assert handoff._console_user_sid() == WindowsSecurity().current_user_sid()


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


# ---- result file mode: the windowless EXE answers in a file, not on a console (#9124 A2) ----

RESULT = "helper-direct-result-" + "0123456789abcdef" * 2 + ".txt"
SYSTEM_BA = ("S-1-5-18", "S-1-5-32-544")


def _cli(vault, monkeypatch):
    from claw_connect import user_helper_provisioning, user_helper_service

    folder, security = vault
    monkeypatch.setattr(handoff, "_security", lambda _: security)
    monkeypatch.setattr(handoff, "_console_user_sid", lambda: USER_SID)
    monkeypatch.setattr(user_helper_provisioning, "SECRET_DIR", folder)
    return folder, security, user_helper_service.main


def _only_expected_files(folder: Path, *expected: str) -> None:
    assert sorted(p.name for p in folder.iterdir()) == sorted(("helper-status.json", *expected))


def test_a_named_result_file_gets_the_markers_and_the_console_stays_silent(vault, capsys, monkeypatch):
    folder, security, main = _cli(vault, monkeypatch)
    assert main(["--direct-handoff-key", "--ttl", "600", "--result-name", RESULT]) == 0
    shown = capsys.readouterr()
    assert shown.out == "" and shown.err == ""
    lines = (folder / RESULT).read_text(encoding="ascii").splitlines()
    assert lines[0] == handoff.DEVICE_MARKER + DEVICE and len(lines) == 2
    public = lines[1][len(handoff.KEY_MARKER):]
    assert lines[1].startswith(handoff.KEY_MARKER) and len(public) == 64
    stored = json.loads((folder / handoff.KEY_NAME).read_text(encoding="utf-8"))
    assert stored["public"] == public and stored["private"] not in (folder / RESULT).read_text()
    # Only SYSTEM and the Administrators may read the answer: no console user, no Users, no Everyone.
    acl = security.acls[str(folder / RESULT)]
    assert all(sid in acl for sid in SYSTEM_BA)
    assert USER_SID not in acl and "S-1-5-32-545" not in acl and "WD" not in acl
    # Written whole under a temporary name and renamed: no temporary file is left behind.
    _only_expected_files(folder, RESULT, handoff.KEY_NAME)


def test_round_two_answers_in_its_own_file_and_the_ticket_keeps_its_own_locks(vault, capsys, monkeypatch):
    folder, security, main = _cli(vault, monkeypatch)
    assert main(["--direct-handoff-key", "--ttl", "600", "--result-name", RESULT]) == 0
    public = (folder / RESULT).read_text(encoding="ascii").splitlines()[1][len(handoff.KEY_MARKER):]
    second = "helper-direct-result-" + "fedcba9876543210" * 2 + ".txt"
    envelope = _envelope(public, _payload(public, expires=datetime.now(timezone.utc) + timedelta(minutes=5)))
    assert main(["--direct-handoff-apply", envelope, "--result-name", second]) == 0
    shown = capsys.readouterr()
    assert shown.out == "" and shown.err == ""
    assert (folder / second).read_text(encoding="ascii") == handoff.DONE_MARKER + "\n"
    assert "a" * 64 not in (folder / second).read_text() and envelope not in (folder / second).read_text()
    # The result is locked like the key file; the ticket keeps its console-user read, the settings theirs.
    assert USER_SID not in security.acls[str(folder / second)]
    assert USER_SID in security.acls[str(folder / handoff.TICKET_NAME)]
    assert "S-1-5-32-545" in security.acls[str(folder / handoff.SETTINGS_NAME)]
    assert not (folder / handoff.KEY_NAME).exists()
    _only_expected_files(folder, RESULT, second, handoff.TICKET_NAME, handoff.SETTINGS_NAME)


def test_a_refusal_is_one_word_in_the_file_with_a_failing_exit_code(vault, capsys, monkeypatch):
    folder, security, main = _cli(vault, monkeypatch)
    assert main(["--direct-handoff-apply", "AAAA", "--result-name", RESULT]) == 2
    shown = capsys.readouterr()
    assert shown.out == "" and shown.err == ""
    assert (folder / RESULT).read_text(encoding="ascii") == handoff.REFUSED_MARKER + "no_key\n"
    assert USER_SID not in security.acls[str(folder / RESULT)]
    # A key whose envelope does not open ends the same way: only a word, and the key is deleted.
    other = "helper-direct-result-" + "1" * 32 + ".txt"
    assert main(["--direct-handoff-key", "--ttl", "600", "--result-name", other]) == 0
    third = "helper-direct-result-" + "2" * 32 + ".txt"
    assert main(["--direct-handoff-apply", "AAAA", "--result-name", third]) == 2
    assert (folder / third).read_text(encoding="ascii") == handoff.REFUSED_MARKER + "envelope_refused\n"
    assert not (folder / handoff.KEY_NAME).exists()


@pytest.mark.parametrize("name", [
    "../helper-direct-result-" + "0" * 32 + ".txt",
    "C:\\ProgramData\\Padiem\\helper-direct-result-" + "0" * 32 + ".txt",
    "helper-direct-result-" + "0" * 32 + ".txt.bak",
    "helper-direct-result-" + "0" * 31 + ".txt",
    "helper-direct-result-" + "A" * 32 + ".txt",
    "helper-direct-result-" + "0" * 32 + ".txt\n",
    "helper-status.json",
    "helper-direct.key",
    "",
])
def test_only_a_result_name_of_the_queue_shape_is_accepted_and_nothing_runs_for_another(
        vault, capsys, monkeypatch, name):
    folder, _security, main = _cli(vault, monkeypatch)
    before = sorted(p.name for p in folder.iterdir())
    assert main(["--direct-handoff-key", "--ttl", "600", "--result-name", name]) == 2
    assert capsys.readouterr().err.strip() == "result_name_invalid"
    assert sorted(p.name for p in folder.iterdir()) == before  # no key made, no file written


def test_a_failed_rename_leaves_no_temporary_file_and_reports_a_word(vault, capsys, monkeypatch):
    folder, _security, main = _cli(vault, monkeypatch)

    def refused(source, target):
        raise OSError("rename refused")

    monkeypatch.setattr(handoff.os, "replace", refused)
    assert main(["--direct-handoff-key", "--ttl", "600", "--result-name", RESULT]) == 2
    assert capsys.readouterr().err.strip() == "result_unwritable"
    assert not (folder / RESULT).exists() and not (folder / handoff.KEY_NAME).exists()
    assert not [p for p in folder.iterdir() if p.name.endswith(".new")]
    _only_expected_files(folder)


def test_a_loose_folder_gets_no_result_file(vault, capsys, monkeypatch):
    folder, security, main = _cli(vault, monkeypatch)
    security.acls[str(folder)] = security.acls[str(folder)] + "(A;;FA;;;WD)"
    assert main(["--direct-handoff-key", "--ttl", "600", "--result-name", RESULT]) == 2
    assert capsys.readouterr().err.strip() == "result_unwritable"
    assert not (folder / RESULT).exists() and not (folder / handoff.KEY_NAME).exists()


def test_a_result_that_cannot_be_written_is_never_reported_as_success(vault, capsys, monkeypatch):
    _folder, _security, main = _cli(vault, monkeypatch)

    def refused(*_args, **_kwargs):
        raise OSError("result refused")

    # The key itself was made (exit 0 on the console path); only the answer could not be handed over.
    monkeypatch.setattr(handoff, "write_result", refused)
    assert main(["--direct-handoff-key", "--ttl", "600", "--result-name", RESULT]) == 2
    shown = capsys.readouterr()
    assert shown.out == "" and shown.err.strip() == "result_unwritable"


def test_an_unexpected_crash_is_reported_as_a_word_without_its_text(vault, capsys, monkeypatch):
    folder, _security, main = _cli(vault, monkeypatch)

    def broken(*_args, **_kwargs):
        raise RuntimeError("secret-looking text " + "9" * 64)

    monkeypatch.setattr(handoff, "create_key", broken)
    assert main(["--direct-handoff-key", "--ttl", "600", "--result-name", RESULT]) == 2
    answer = (folder / RESULT).read_text(encoding="ascii")
    assert answer == handoff.REFUSED_MARKER + "internal_error\n"
    assert "secret-looking" not in answer and "9" * 64 not in answer


def test_a_helper_without_a_console_never_touches_its_standard_streams(vault, monkeypatch):
    import sys

    folder, _security, main = _cli(vault, monkeypatch)
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    assert main(["--direct-handoff-key", "--ttl", "600", "--result-name", RESULT]) == 0
    assert (folder / RESULT).read_text(encoding="ascii").startswith(handoff.DEVICE_MARKER)


def test_without_a_result_name_the_console_modes_behave_as_before(vault, capsys, monkeypatch):
    folder, _security, main = _cli(vault, monkeypatch)
    assert main(["--direct-handoff-apply", "AAAA"]) == 2
    shown = capsys.readouterr()
    assert shown.out == "" and shown.err.strip() == "no_key"
    assert not [p for p in folder.iterdir() if p.name.startswith("helper-direct-result-")]

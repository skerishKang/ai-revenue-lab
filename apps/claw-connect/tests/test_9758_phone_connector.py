"""#9758 stage 1 - phone (non-Windows) key storage and the file executor.

Outcomes asserted here are the stage-1 contract: a ``0600`` user file with
nothing printed, allowed-folder confinement, and a move that cannot run
before the server-side confirmation marker arrives - then leaves a record
an undo can reverse. Everything runs on local temp folders; no network.
"""
from __future__ import annotations

import base64
import json
import os
import stat
import sys
from pathlib import Path

import pytest

from claw_connect import device_key_storage, helper_device_key_posix
from claw_connect.helper_device_key import DeviceKey, DeviceKeyRefused
from claw_connect.phone_files import (
    COPY_OP, MOVE_OP, SEARCH_OP, PhoneFilesExecutor, PhoneRefused, build_phone_request,
    make_phone_execute,
)

SEED = bytes(range(1, 33))
NODE = "phone-node-01"


# -- POSIX key storage -------------------------------------------------------

def test_posix_key_roundtrip_prints_nothing(tmp_path, capsys):
    target = tmp_path / "device-key" / "helper-device-key.json"
    helper_device_key_posix.store_device_key_posix(target, node=NODE, seed=SEED)
    loaded = helper_device_key_posix.load_device_key_posix(target)
    assert loaded.node == NODE
    assert loaded.public_hex == DeviceKey(node=NODE, seed=SEED).public_hex
    out, err = capsys.readouterr()
    assert out == "" and err == ""
    text = target.read_text(encoding="utf-8")
    assert SEED.hex() not in text
    assert SEED.decode("latin1") not in text


@pytest.mark.skipif(sys.platform == "win32" or os.name != "posix", reason="mode bits are POSIX-only")
def test_posix_key_file_and_folder_modes(tmp_path):
    target = tmp_path / "device-key" / "helper-device-key.json"
    helper_device_key_posix.store_device_key_posix(target, node=NODE, seed=SEED)
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert stat.S_IMODE(target.parent.stat().st_mode) == 0o700


def test_posix_key_refusals_carry_codes_only(tmp_path):
    target = tmp_path / "k.json"
    with pytest.raises(DeviceKeyRefused) as missing:
        helper_device_key_posix.load_device_key_posix(target)
    assert missing.value.code == "device_key_missing"

    helper_device_key_posix.store_device_key_posix(target, node=NODE, seed=SEED)
    record = json.loads(target.read_text(encoding="utf-8"))
    record["public"] = "0" * 64
    target.write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(DeviceKeyRefused) as mismatch:
        helper_device_key_posix.load_device_key_posix(target)
    assert mismatch.value.code == "device_key_mismatch"
    assert SEED.hex() not in str(mismatch.value)


def test_posix_key_symlinked_folder_refused(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    try:
        link.symlink_to(real, target_is_directory=True)
    except OSError:
        pytest.skip("symlink creation unavailable")
    with pytest.raises(DeviceKeyRefused) as refused:
        helper_device_key_posix.store_device_key_posix(
            link / "helper-device-key.json", node=NODE, seed=SEED)
    assert refused.value.code == "device_key_folder_untrusted"


def test_dispatcher_uses_posix_off_windows(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    target = tmp_path / "k.json"
    device_key_storage.store_device_key(target, node=NODE, seed=SEED)
    assert device_key_storage.load_device_key(target).public_hex == DeviceKey(node=NODE, seed=SEED).public_hex


def test_dispatcher_delegates_to_windows_store_on_win32(monkeypatch):
    calls = []

    def fake_store(path, *, node, seed, security=None, protect=None):
        calls.append((path, node, seed, security, protect))

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr("claw_connect.helper_device_key.store_device_key", fake_store)
    sentinel = object()
    device_key_storage.store_device_key("some-path", node=NODE, seed=SEED, security=sentinel)
    assert calls == [("some-path", NODE, SEED, sentinel, None)]


# -- Phone executor ------------------------------------------------------------

class _Phone:
    def __init__(self, tmp_path: Path) -> None:
        self.download = tmp_path / "Download"
        self.pictures = tmp_path / "Pictures"
        self.outside = tmp_path / "outside"
        (self.download / "sub").mkdir(parents=True)
        self.pictures.mkdir(parents=True)
        self.outside.mkdir()
        (self.download / "a.txt").write_text("hello phone", encoding="utf-8")
        (self.download / "sub" / "b.txt").write_text("nested", encoding="utf-8")
        (self.pictures / "photo.PNG").write_bytes(b"\x89PNG")
        (self.outside / "secret.txt").write_text("not yours", encoding="utf-8")
        self.record = tmp_path / "state" / "moves.jsonl"
        self.executor = PhoneFilesExecutor([self.download, self.pictures], record_path=self.record)

    def run(self, operation):
        return self.executor.execute(operation)


@pytest.fixture
def phone(tmp_path) -> _Phone:
    return _Phone(tmp_path)


def test_list_and_read_shapes(phone):
    listed = phone.run({"op": "claw.pc.list_files", "path": str(phone.download), "depth": 0})
    names = [e["name"] for e in listed["entries"]]
    # #9758 stage 2: folders first, then name - the PC page order.
    assert names == ["sub", "a.txt"]
    assert listed["entries"][1]["type"] == "file"
    assert listed["entries"][1]["size"] == len("hello phone")
    assert listed["items"][0]["PSIsContainer"] is True
    assert listed["total"] == 2 and listed["has_more"] is False
    assert phone.run({"op": "claw.pc.read_file", "path": str(phone.download / "a.txt")})["content"] == "hello phone"


def test_search_filters_name_extension_size_date(phone):
    by_ext = phone.run({"op": SEARCH_OP, "path": str(phone.pictures), "extension": "png"})
    assert [e["name"] for e in by_ext["entries"]] == ["photo.PNG"]
    by_name = phone.run({"op": SEARCH_OP, "path": str(phone.download), "name_contains": "B.TXT"})
    assert [e["name"] for e in by_name["entries"]] == ["b.txt"]
    by_size = phone.run({"op": SEARCH_OP, "path": str(phone.download), "min_size": 10})
    assert [e["name"] for e in by_size["entries"]] == ["a.txt"]
    future = phone.run({"op": SEARCH_OP, "path": str(phone.download),
                        "modified_after": "2999-01-01T00:00:00Z"})
    assert future["entries"] == []


def test_read_binary_and_oversize(phone):
    with pytest.raises(PhoneRefused) as binary:
        phone.run({"op": "claw.pc.read_file", "path": str(phone.pictures / "photo.PNG")})
    assert binary.value.code == "phone_read_not_text"
    (phone.download / "big.txt").write_text("x" * 70_000, encoding="utf-8")
    read = phone.run({"op": "claw.pc.read_file", "path": str(phone.download / "big.txt")})
    assert read["truncated"] is True
    assert len(read["content"]) == 65536


@pytest.mark.parametrize("operation", [
    {"op": "claw.pc.list_files", "path": "{outside}"},
    {"op": "claw.pc.read_file", "path": "{outside}/secret.txt"},
    {"op": SEARCH_OP, "path": "{outside}"},
    {"op": MOVE_OP, "path": "{outside}/secret.txt", "destination": "{download}/stolen.txt", "confirmed": True},
    {"op": "claw.pc.read_file", "path": "relative/path.txt"},
    {"op": "claw.pc.read_file", "path": "{download}/../outside/secret.txt"},
])
def test_outside_allowed_folders_refused(phone, operation):
    operation = {k: v.format(download=phone.download, outside=phone.outside)
                 if isinstance(v, str) else v for k, v in operation.items()}
    with pytest.raises(PhoneRefused) as refused:
        phone.run(operation)
    assert refused.value.code == "phone_path_outside_scope"
    assert (phone.outside / "secret.txt").read_text(encoding="utf-8") == "not yours"


def test_symlink_escape_refused(phone):
    link = phone.download / "escape.txt"
    try:
        link.symlink_to(phone.outside / "secret.txt")
    except OSError:
        pytest.skip("symlink creation unavailable")
    with pytest.raises(PhoneRefused) as refused:
        phone.run({"op": "claw.pc.read_file", "path": str(link)})
    assert refused.value.code == "phone_path_outside_scope"


@pytest.mark.parametrize("op", ["shell", "claw.pc.write_file", "claw.pc.delete_file",
                                "claw.pc.mkdir", "claw.pc.browser.open", "claw.pc.session.start"])
def test_non_file_operations_refused(phone, op):
    with pytest.raises(PhoneRefused) as refused:
        phone.run({"op": op, "path": str(phone.download)})
    assert refused.value.code == "phone_operation_refused"


def test_move_requires_confirmation_then_undoes(phone):
    source = phone.download / "a.txt"
    destination = phone.pictures / "a.txt"
    with pytest.raises(PhoneRefused) as refused:
        phone.run({"op": MOVE_OP, "path": str(source), "destination": str(destination)})
    assert refused.value.code == "phone_move_confirmation_required"
    assert source.exists() and not destination.exists()
    assert not phone.record.exists()

    moved = phone.run({"op": MOVE_OP, "path": str(source), "destination": str(destination),
                       "confirmed": True})
    assert destination.exists() and not source.exists()
    records = [json.loads(line) for line in phone.record.read_text(encoding="utf-8").splitlines()]
    assert records[0]["from"] == str(source.resolve())
    assert records[0]["to"] == str(destination.resolve())

    undone = phone.run({"op": "claw.pc.undo_move", "record_id": moved["record_id"]})
    assert undone["undone_record_id"] == moved["record_id"]
    assert source.exists() and not destination.exists()
    with pytest.raises(PhoneRefused) as again:
        phone.run({"op": "claw.pc.undo_move", "record_id": moved["record_id"]})
    assert again.value.code == "phone_record_not_found"


def test_move_destination_guards(phone):
    source = phone.download / "a.txt"
    with pytest.raises(PhoneRefused) as exists:
        phone.run({"op": MOVE_OP, "path": str(source),
                   "destination": str(phone.download / "sub" / "b.txt"), "confirmed": True})
    assert exists.value.code == "phone_destination_exists"
    with pytest.raises(PhoneRefused) as outside_dest:
        phone.run({"op": MOVE_OP, "path": str(source),
                   "destination": str(phone.outside / "x.txt"), "confirmed": True})
    assert outside_dest.value.code == "phone_path_outside_scope"
    assert source.exists()


def test_copy_requires_confirmation_and_verifies_copy(phone):
    import hashlib

    source = phone.download / "a.txt"
    destination = phone.pictures / "copy.txt"
    with pytest.raises(PhoneRefused) as refused:
        phone.run({"op": COPY_OP, "path": str(source), "destination": str(destination)})
    assert refused.value.code == "phone_copy_confirmation_required"
    assert source.read_text(encoding="utf-8") == "hello phone"
    assert not destination.exists()

    result = phone.run({"op": COPY_OP, "path": str(source), "destination": str(destination),
                        "confirmed": True})
    content = destination.read_bytes()
    assert source.exists()  # copy must not remove or alter the source
    assert result == {
        "op": COPY_OP, "from": str(source.resolve()), "to": str(destination.resolve()),
        "size": len(content), "sha256": hashlib.sha256(content).hexdigest(),
    }
    assert content == source.read_bytes()


def test_copy_destination_and_scope_guards(phone):
    source = phone.download / "a.txt"
    existing = phone.download / "sub" / "b.txt"
    with pytest.raises(PhoneRefused) as overwrite:
        phone.run({"op": COPY_OP, "path": str(source), "destination": str(existing),
                   "confirmed": True})
    assert overwrite.value.code == "phone_destination_exists"
    with pytest.raises(PhoneRefused) as outside:
        phone.run({"op": COPY_OP, "path": str(source),
                   "destination": str(phone.outside / "copy.txt"), "confirmed": True})
    assert outside.value.code == "phone_path_outside_scope"
    with pytest.raises(PhoneRefused) as outside_source:
        phone.run({"op": COPY_OP, "path": str(phone.outside / "secret.txt"),
                   "destination": str(phone.download / "copy.txt"), "confirmed": True})
    assert outside_source.value.code == "phone_path_outside_scope"
    assert source.exists() and existing.read_text(encoding="utf-8") == "nested"


def test_failed_copy_leaves_no_partial_file_or_temp(phone, monkeypatch):
    source = phone.download / "a.txt"
    destination = phone.pictures / "copy.txt"

    def broken_copy(src, dst):
        dst.write(b"part")
        raise OSError("disk full")

    monkeypatch.setattr("claw_connect.phone_files.shutil.copyfileobj", broken_copy)
    with pytest.raises(PhoneRefused) as failed:
        phone.run({"op": COPY_OP, "path": str(source), "destination": str(destination),
                   "confirmed": True})
    assert failed.value.code == "phone_copy_failed"
    assert not destination.exists()
    assert list(phone.pictures.glob(".padiem-copy-*")) == []
    assert source.read_text(encoding="utf-8") == "hello phone"


def test_copy_operation_adapter_accepts_file_op(phone):
    operation = {"op": COPY_OP, "path": str(phone.download / "a.txt"),
                 "destination": str(phone.pictures / "a-copy.txt"), "confirmed": True}
    assert build_phone_request({"kind": "file", "operation": operation}) == operation
    assert build_phone_request({"kind": "command", "command_text": json.dumps(operation),
                                "operation": {"phone_file": True}}) == operation


def test_build_phone_request_and_execute_frames(phone):
    assert build_phone_request({"kind": "command", "operation": {"op": "claw.pc.list_files"}}) is None
    assert build_phone_request({"kind": "file", "operation": {"op": "shell"}}) is None
    job_op = {"op": "claw.pc.list_files", "path": str(phone.download)}
    assert build_phone_request({"kind": "file", "operation": job_op}) == job_op

    frames = []

    class Sink:
        def send(self, frame):
            frames.append(frame)

    make_phone_execute(phone.executor)(job_op, Sink())
    assert frames[0] == {"status": "started"}
    payload = json.loads(base64.b64decode(frames[1]["data_b64"]))
    assert payload["op"] == "claw.pc.list_files"
    assert frames[-1] == {"status": "ok", "exit_code": 0}

    frames.clear()
    make_phone_execute(phone.executor)(
        {"op": MOVE_OP, "path": str(phone.download / "a.txt"),
         "destination": str(phone.pictures / "a.txt")}, Sink())
    assert frames[-1]["status"] == "error"
    assert base64.b64decode(frames[-1]["stderr_b64"]).decode() == "phone_move_confirmation_required"
    assert (phone.download / "a.txt").exists()


def test_stage2_command_lane_job_with_phone_marker_runs(phone):
    gateway = {"op": "claw.pc.list_files", "path": str(phone.download), "depth": 1, "offset": 0}
    job = {
        "kind": "command",
        "command_text": json.dumps(gateway),
        "operation": {"op": "list", "path": ".", "phone_file": True},
    }
    assert build_phone_request(job) == gateway
    # A command-lane job without the marker stays a shell job: refused here.
    assert build_phone_request({
        "kind": "command", "command_text": "Get-ChildItem",
        "operation": {"op": "shell", "detached": False},
    }) is None
    # The marker with a shell operation inside the text is refused too.
    assert build_phone_request({
        "kind": "command", "command_text": json.dumps({"op": "shell"}),
        "operation": {"op": "list", "phone_file": True},
    }) is None


def test_stage2_read_frame_carries_file_text_and_search_envelope(phone):
    frames = []

    class Sink:
        def send(self, frame):
            frames.append(frame)

    make_phone_execute(phone.executor)(
        {"op": "claw.pc.read_file", "path": str(phone.download / "a.txt")}, Sink())
    assert base64.b64decode(frames[1]["data_b64"]).decode("utf-8") == "hello phone"

    searched = phone.run({"op": SEARCH_OP, "path": str(phone.download), "name_contains": "txt"})
    assert searched["ok"] is True
    assert searched["mode"] == "name"
    assert searched["count"] == len(searched["entries"]) == 2
    assert all("size_bytes" in entry and "modified_utc" in entry for entry in searched["entries"])


def test_claim_body_carries_device_kind_only_when_named():
    from claw_connect.helper_device_registration import claim_device_key
    from claw_connect.helper_door_client import DoorAnswer

    bodies = []

    def fake_post(path, headers, body):
        bodies.append(json.loads(body))
        return DoorAnswer(status=409, headers={}, body=b"{}")

    outcome, _retry = claim_device_key(
        code="code-1", install_token="token-1", post=fake_post, device_kind="phone")
    assert outcome == "pending"
    assert bodies[-1]["device_kind"] == "phone"

    outcome, _retry = claim_device_key(code="code-1", install_token="token-1", post=fake_post)
    assert outcome == "pending"
    assert "device_kind" not in bodies[-1]


def test_claim_body_carries_phone_share_candidates(tmp_path):
    from claw_connect.helper_device_registration import claim_device_key
    from claw_connect.helper_door_client import DoorAnswer
    from claw_connect.phone_connector import phone_share_candidates

    shared = tmp_path / "shared"
    (shared / "Download").mkdir(parents=True)
    (shared / "DCIM").mkdir()
    found = phone_share_candidates([shared / "Download", shared / "Pictures"])
    assert found == [str((shared / "Download").resolve()), str((shared / "DCIM").resolve())]

    bodies = []

    def fake_post(path, headers, body):
        bodies.append(json.loads(body))
        return DoorAnswer(status=409, headers={}, body=b"{}")

    claim_device_key(code="code-1", install_token="token-1", post=fake_post,
                     device_kind="phone", shares=found)
    assert bodies[-1]["shares"] == found

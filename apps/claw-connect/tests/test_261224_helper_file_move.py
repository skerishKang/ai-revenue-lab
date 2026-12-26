"""#9124 files level 4: moves, deletes into the Recycle Bin, and chat attachments on the helper.

The deletes here put small entries named padiem-test-* into this user's real Recycle Bin and leave
them there: nothing in this repository empties a bin.
"""
from __future__ import annotations

import base64
import hashlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_261224_helper_file_write import NEW, OLD, _account, _measured, _names, _op, root, windows  # noqa: E402,F401

from claw_connect import helper_file_move as moves  # noqa: E402
from claw_connect import helper_file_wire as mine  # noqa: E402
from claw_connect import helper_file_write as changes  # noqa: E402
from claw_connect.helper_recycle_bin import RecycleUnavailable, recycle  # noqa: E402
from padiem_ai_core import pc_file_op_wire as wire  # noqa: E402
from padiem_ai_core.pc_action_verification import (  # noqa: E402
    PC_RECYCLE_UNAVAILABLE_ANSWER, mutation_observation, verify_pc_action,
)

TOKEN = "0123456789abcdef"


def _change(folder, op, relative, data=None, **more):
    return _account(changes.run_file_write(_op(folder, relative, op, **more), data or {}))


def _verdict(op, told, relative="글.txt", **extra):
    return verify_pc_action(operation=op, path=relative, extra=extra, account=told, state="done",
                            termination="exited", exit_code=0)


# -- the wire ---------------------------------------------------------------------------------------------
def test_the_two_copies_judge_the_fourth_level_the_same(root):  # noqa: F811
    piece = _op(root, "글.txt", "attachment_chunk", token=TOKEN, offset=0, **_measured("", b"x"))
    whole = _op(root, "글.txt", "attachment_commit", token=TOKEN, bytes=50_000_000, sha256="a" * 64)
    good = [_op(root, "글.txt", "move", destination="안/새.txt"), _op(root, "글.txt", "delete"), piece, whole]
    bad = [{**good[0], "destination": value} for value in ("", "../밖.txt", "새.txt.", "새.txt ", "a:b", "NUL", "E:/x", None)]
    bad += [{**good[1], "relative": value} for value in ("", "..", "글.txt.", "안/../글.txt")]
    bad += [{**piece, **change} for change in ({"token": "../../../../x"}, {"token": TOKEN + "0"}, {"offset": -1},
                                               {"bytes": wire.READ_LENGTH_MAX + 1}, {"sha256": "x"})]
    bad += [{**whole, "bytes": -1}, {**whole, "offset": 0}]
    for value in good:
        assert mine.checked_op(value) == wire.checked_file_op(value) == value
        assert wire.op_level(value) == wire.LEVEL_MOVE <= mine.FILES_LEVEL and wire.is_change(value)
    for value in bad:
        assert mine.checked_op(value) is None and wire.checked_file_op(value) is None, value
    assert mine.CHANGE_OPS == wire.CHANGE_OPS and mine._KEYS == wire._KEYS
    assert set(moves.RUNNERS) == set(wire.MOVE_OPS)


# -- delete: the bin or nothing ------------------------------------------------------------------------------
@windows
@pytest.mark.parametrize("kind", ["file", "folder", "read-only"])
def test_a_delete_goes_to_the_recycle_bin_with_no_other_copy(root, tmp_path, kind):  # noqa: F811
    name = "padiem-test-" + kind + "-한글"
    if kind == "folder":
        (root / name / "안").mkdir(parents=True)
        (root / name / "안" / "글.txt").write_bytes(OLD)
    else:
        (root / name).write_bytes(OLD)
        if kind == "read-only":
            os.chmod(root / name, 0o444)
    told = _change(root, "delete", name)
    assert (told["ok"], told["reason"], told["kind"]) == (True, None, "folder" if kind == "folder" else "file")
    assert not (root / name).exists() and _names(root) == ["글.txt"]
    assert told["backup"] is None and not (tmp_path / "backup").exists()
    assert told["verification"]["recycled"] is True and _verdict("delete", told, name)["status"] == "verified"


@windows
@pytest.mark.parametrize("folder", [False, True])
def test_what_the_bin_cannot_hold_is_not_deleted_and_the_reason_is_said(root, monkeypatch, folder):  # noqa: F811
    target = root / "padiem-test-남음"
    if folder:
        target.mkdir()
        (target / "안.txt").write_bytes(OLD)
    else:
        target.write_bytes(OLD)
    monkeypatch.setattr(moves, "recycle", lambda path: (_ for _ in ()).throw(RecycleUnavailable("no bin")))
    told = _change(root, "delete", target.name)
    assert (told["ok"], told["reason"]) == (False, "recycle_unavailable") and target.exists()
    verdict = _verdict("delete", told, target.name)
    assert (verdict["status"], verdict["reason"]) == ("failed", "recycle_unavailable")
    assert mutation_observation(verification=verdict, account=told)["answer"] == PC_RECYCLE_UNAVAILABLE_ANSWER


@windows
def test_the_shell_itself_is_stopped_where_there_is_no_bin(root):  # noqa: F811
    # A share has no Recycle Bin: Windows would delete for good. The same file, reached through one.
    target = root / "padiem-test-share.txt"
    target.write_bytes(OLD)
    drive, rest = os.path.splitdrive(str(target))
    share = "\\\\localhost\\" + drive.rstrip(":") + "$" + rest
    if not os.path.exists(share):
        pytest.skip("this account cannot reach its own drive through a share")
    with pytest.raises(RecycleUnavailable):
        recycle(share)
    assert target.read_bytes() == OLD


@windows
def test_a_file_in_use_stays_whole_and_so_does_a_folder_that_holds_one(root):  # noqa: F811
    (root / "padiem-test-폴더").mkdir()
    inside = root / "padiem-test-폴더" / "열림.txt"
    for relative, path in (("글.txt", root / "글.txt"), ("padiem-test-폴더", inside)):
        path.write_bytes(OLD)
        with open(path, "rb"):
            told = _change(root, "delete", relative)
        assert told["ok"] is False and told["reason"] == "path_invalid", told
        assert path.read_bytes() == OLD


@windows
def test_a_folder_with_a_junction_inside_is_not_deleted_and_the_other_side_is_untouched(root, tmp_path):  # noqa: F811
    outside = tmp_path / "밖"
    outside.mkdir()
    (outside / "비밀.txt").write_bytes(OLD)
    (root / "폴더" / "깊이").mkdir(parents=True)
    link = root / "폴더" / "깊이" / "지름길"
    if subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)], capture_output=True).returncode:
        pytest.skip("this account cannot make a junction")
    try:
        for relative in ("폴더", "폴더/깊이/지름길", "폴더/깊이/지름길/비밀.txt"):
            told = _change(root, "delete", relative)
            assert (told["ok"], told["reason"]) == (False, changes.LINK_MESSAGE)
        assert (outside / "비밀.txt").read_bytes() == OLD and link.exists()
    finally:
        os.rmdir(link)


def test_a_delete_of_nothing_says_so(root):  # noqa: F811
    told = _change(root, "delete", "없음.txt")
    assert (told["ok"], told["reason"], told["kind"]) == (False, "path_invalid", None)


# -- move ------------------------------------------------------------------------------------------------------
def test_a_move_onto_a_folder_or_out_of_a_missing_place_changes_nothing(root):  # noqa: F811
    (root / "폴더").mkdir()
    for relative, destination in (("글.txt", "폴더"), ("없음.txt", "새.txt"), ("폴더", "새 폴더"), ("글.txt", "없는 폴더/새.txt")):
        told = _change(root, "move", relative, destination=destination)
        assert (told["ok"], told["reason"]) == (False, "path_invalid"), relative
    assert _names(root) == ["글.txt", "폴더"] and _names(root / "폴더") == [] and (root / "글.txt").read_bytes() == OLD


def test_a_move_whose_destination_cannot_be_kept_first_does_not_happen(root, monkeypatch):  # noqa: F811
    (root / "있던.txt").write_bytes(NEW)
    monkeypatch.setattr(changes.helper_backup_store.shutil, "copy2",
                        lambda *_: (_ for _ in ()).throw(OSError(28, "no space")))
    told = _change(root, "move", "글.txt", destination="있던.txt")
    assert (told["ok"], told["reason"]) == (False, "backup_failed")
    assert (root / "글.txt").read_bytes() == OLD and (root / "있던.txt").read_bytes() == NEW


@windows
def test_a_move_through_a_junction_is_refused_on_either_side(root, tmp_path):  # noqa: F811
    outside = tmp_path / "밖"
    outside.mkdir()
    (outside / "비밀.txt").write_bytes(NEW)
    if subprocess.run(["cmd", "/c", "mklink", "/J", str(root / "길"), str(outside)], capture_output=True).returncode:
        pytest.skip("this account cannot make a junction")
    try:
        for relative, destination in (("글.txt", "길/새.txt"), ("글.txt", "길/비밀.txt"), ("길/비밀.txt", "새.txt")):
            assert _change(root, "move", relative, destination=destination)["reason"] == changes.LINK_MESSAGE
        assert _names(outside) == ["비밀.txt"] and (outside / "비밀.txt").read_bytes() == NEW
        assert (root / "글.txt").read_bytes() == OLD
    finally:
        os.rmdir(root / "길")


# -- attachments ---------------------------------------------------------------------------------------------------
def _piece(folder, relative, offset, raw):
    return _change(folder, "attachment_chunk", relative, {"content": raw}, token=TOKEN, offset=offset, **_measured("", raw))


def _finish(folder, relative, raw):
    return _change(folder, "attachment_commit", relative, token=TOKEN, **_measured("", raw))


def test_an_attachment_lands_only_whole_and_a_piece_sent_twice_adds_nothing(root):  # noqa: F811
    raw = os.urandom(150_000)
    pieces = [(at, raw[at:at + 65_536]) for at in range(0, len(raw), 65_536)]
    for at, piece in pieces:
        assert _piece(root, "글.txt", at, piece) == {
            "ok": True, "op": "attachment_chunk", "reason": None, "offset": at, "bytes": len(piece)}
        again = _piece(root, "글.txt", at, piece)
        assert (again["ok"], again["reason"], again["bytes"]) == (False, "attachment_offset", 0)
        assert (root / "글.txt").read_bytes() == OLD                 # nothing shows before the last step
    told = _finish(root, "글.txt", raw)
    assert (told["ok"], told["op"], told["bytes"]) == (True, "write", len(raw))
    assert told["verification"]["target_sha256"] == hashlib.sha256(raw).hexdigest()
    assert (root / "글.txt").read_bytes() == raw and _names(root) == ["글.txt"]
    assert Path(told["backup"]).read_bytes() == OLD


def test_a_transfer_that_is_not_the_approved_file_never_replaces_anything(root):  # noqa: F811
    raw = b"approved"
    assert _finish(root, "글.txt", raw)["reason"] == "attachment_missing"
    _piece(root, "글.txt", 0, b"approveD")
    told = _finish(root, "글.txt", raw)
    assert (told["ok"], told["reason"]) == (False, "attachment_verify_failed")
    assert (root / "글.txt").read_bytes() == OLD and _names(root) == ["글.txt"]


def test_an_attachment_needs_its_folder_and_never_lands_on_one(root):  # noqa: F811
    (root / "폴더").mkdir()
    assert _piece(root, "없는 폴더/글.txt", 0, b"x")["reason"] == "parent_missing"
    assert _piece(root, "폴더", 0, b"x")["reason"] == "target_is_directory"
    assert _names(root) == ["글.txt", "폴더"]


def test_an_empty_attachment_piece_is_a_file_of_nothing(root):  # noqa: F811
    assert _piece(root, "빈.txt", 0, b"")["ok"] is True
    assert _finish(root, "빈.txt", b"")["ok"] is True and (root / "빈.txt").read_bytes() == b""


def test_only_the_named_bytes_are_a_piece(root):  # noqa: F811
    op = _op(root, "글.txt", "attachment_chunk", token=TOKEN, offset=0, **_measured("", b"x"))
    job = {"kind": "command", "read_only": False, "command_text": None, "file_op": op,
           "file_data": {"content": base64.b64encode(b"y").decode("ascii")}}
    assert changes.write_request(job) is None

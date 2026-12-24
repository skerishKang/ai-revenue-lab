"""#9124 files level 5: one whole file on the helper - its wire copy, what it refuses and what it never sends."""
from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[1]
for _path in (str(APP), str(APP.parents[1] / "packages" / "padiem-ai-core")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from claw_connect import helper_file_ops as ops  # noqa: E402
from claw_connect import helper_file_whole as whole  # noqa: E402
from claw_connect import helper_file_wire as mine  # noqa: E402
from padiem_ai_core import pc_file_op_wire as wire  # noqa: E402

DATA = "한글 😀\r\n".encode("utf-8") + bytes(range(256))
windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows sharing and junctions")


@pytest.fixture()
def root(tmp_path):
    folder = tmp_path / "승인 폴더"
    (folder / "하위").mkdir(parents=True)
    (folder / "하위" / "글.bin").write_bytes(DATA)
    return folder


def _op(root, relative="하위/글.bin", **more):
    return {"v": 1, "op": "read_file", "root": str(root).replace("\\", "/"), "relative": relative,
            "max_bytes": 1000, **more}


def _refused(op, **more):
    with pytest.raises(ops.FileOpRefused) as refused:
        ops.run_file_op(op, **more)
    return refused.value.code


def test_the_two_copies_judge_a_whole_file_the_same(root):
    good = _op(root)
    assert mine.checked_op(good) == wire.checked_file_op(good) == good
    assert wire.op_level(good) == wire.LEVEL_FILE == mine.FILES_LEVEL and not wire.is_change(good)
    for change in ({"relative": ""}, {"relative": "../밖.txt"}, {"relative": "글.txt."}, {"relative": "a:b"},
                   {"root": "//server/share"}, {"max_bytes": 0}, {"max_bytes": True}, {"max_bytes": None}, {"offset": 0}):
        assert mine.checked_op({**good, **change}) is None and wire.checked_file_op({**good, **change}) is None, change
    assert mine._KEYS == wire._KEYS


def test_only_a_read_job_carries_it_and_a_read_job_carries_only_it(root):
    job = {"kind": "read", "read_only": True, "file_op": _op(root)}
    assert ops.file_request(job) == _op(root)
    listing = {"v": 1, "op": "list", "root": "D:/문서", "relative": "", "offset": 0, "page_size": 5}
    for other in ({**job, "kind": "command"}, {**job, "read_only": False}, {**job, "file_op": listing}):
        assert ops.file_request(other) is None
    assert ops.file_request({**job, "kind": "command", "file_op": listing}) == listing


def test_the_bytes_come_as_they_are_up_to_the_bound(root):
    assert ops.run_file_op(_op(root, max_bytes=len(DATA))) == DATA
    assert _refused(_op(root, max_bytes=len(DATA) - 1)) == "too_large"
    (root / "빈.txt").write_bytes(b"")
    assert ops.run_file_op(_op(root, "빈.txt")) == b""


def test_what_is_not_a_file_there_is_said_with_its_own_word(root):
    assert _refused(_op(root, "하위/없음.txt")) == _refused(_op(root, "없는 폴더/글.txt")) == "not_found"
    assert _refused(_op(root, "하위")) == "read_failed"


@pytest.mark.parametrize("change", ["grown", "shrunk", "replaced"])
def test_a_file_that_changes_under_the_read_is_never_handed_over(root, monkeypatch, change):
    target, looks = root / "하위" / "글.bin", []
    face = whole._face

    def seen(status):
        looks.append(1)
        value = face(status)
        if len(looks) == 1:
            if change == "replaced":
                (root / "새.bin").write_bytes(DATA[::-1])
                os.utime(root / "새.bin", ns=(1, 1))
                os.rename(target, root / "옛.bin")
                os.rename(root / "새.bin", target)
            else:
                target.write_bytes(DATA + b"x" if change == "grown" else DATA[:5])
        return value

    monkeypatch.setattr(whole, "_face", seen)
    assert _refused(_op(root)) == "changed_during_read"


def test_a_stop_and_the_machine_account_end_it(root):
    stop = threading.Event()
    stop.set()
    assert _refused(_op(root), stop=stop) == "file_op_stopped"
    if sys.platform == "win32":
        assert _refused(_op(root), env={"USERNAME": "SYSTEM"}) == "file_op_not_user_session"


@windows
def test_a_junction_on_the_way_is_refused(root, tmp_path):
    outside = tmp_path / "밖"
    outside.mkdir()
    (outside / "비밀.txt").write_bytes(b"secret")
    if subprocess.run(["cmd", "/c", "mklink", "/J", str(root / "길"), str(outside)], capture_output=True).returncode:
        pytest.skip("this account cannot make a junction")
    try:
        assert _refused(_op(root, "길/비밀.txt")) == "link_refused"
    finally:
        os.rmdir(root / "길")


@windows
def test_a_file_in_use_is_not_called_a_missing_right_and_a_shared_one_is_read(root):
    target = root / "하위" / "글.bin"
    import ctypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.restype = ctypes.c_void_p
    kernel.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
                                   ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
    held = kernel.CreateFileW(str(target), 0x80000000, 0, None, 3, 0, None)          # nobody else may open it
    try:
        assert _refused(_op(root)) == "read_failed"
    finally:
        kernel.CloseHandle(ctypes.c_void_p(held))
    with open(target, "r+b"):                                                     # an editor that shares it
        assert ops.run_file_op(_op(root)) == DATA


@windows
def test_a_file_the_member_may_not_read_is_access_denied(root):
    target = root / "하위" / "글.bin"
    who = subprocess.run(["whoami"], capture_output=True, text=True).stdout.strip()
    if subprocess.run(["icacls", str(target), "/deny", who + ":(RD)"], capture_output=True).returncode:
        pytest.skip("this account cannot deny itself a file")
    try:
        assert _refused(_op(root)) == "access_denied"
    finally:
        subprocess.run(["icacls", str(target), "/remove:d", who], capture_output=True)

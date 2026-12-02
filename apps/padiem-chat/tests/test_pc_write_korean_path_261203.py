"""A change step whose path is not plain ASCII reaches the PC intact.

The PC's agent feeds the one-line write script to "powershell -command -"
through standard input, and Windows PowerShell decodes that input with the
machine's legacy code page (cp949 on a Korean installation). A Korean folder or
file name written into the script as characters arrived as different
characters, GetFullPath refused them, and the step stopped before printing its
account line: every write, edit, folder, move and delete on a Korean path
answered "evidence_missing" and changed nothing.

The command now carries every non-ASCII value as UTF-8 Base64, like the search
and listing commands, so it is ASCII only. ASCII values keep the literals they
always had.
"""
from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

import pytest

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from app.oracle_mesh_read_return_routes import (  # noqa: E402
    PC_WRITE_ACCOUNT_PREFIX,
    _pc_write_command,
)

BS = "\\"
ROOT = "D:" + BS + "자료"
TARGET = ROOT + BS + "한글 폴더" + BS + "노트.txt"
DESTINATION = ROOT + BS + "옮긴 곳" + BS + "노트 사본.txt"
RELATIVE = "한글 폴더/노트.txt"
TEXT = base64.b64encode("본문".encode("utf-8")).decode("ascii")
_ENCODED = re.compile(r"FromBase64String\('([A-Za-z0-9+/=]+)'\)")


def _command(op, **extra):
    options = {"content_b64": TEXT} if op == "write" else {}
    if op == "edit":
        options = {"old_text_b64": TEXT, "new_text_b64": TEXT}
    if op == "move":
        options = {"destination": DESTINATION}
    options.update(extra)
    return _pc_write_command(op=op, root=ROOT, target=TARGET, backup_dir="D:" + BS + ".padiem-backup",
                             relative=RELATIVE, **options)


def _decoded(command):
    return {base64.b64decode(value).decode("utf-8") for value in _ENCODED.findall(command)}


@pytest.mark.parametrize("op,extra", [
    ("write", {}), ("write", {"append": True}), ("edit", {}), ("mkdir", {}),
    ("move", {}), ("delete", {}),
])
def test_every_change_step_is_ascii_and_carries_the_exact_korean_path(op, extra):
    command = _command(op, **extra)
    assert command.isascii(), op
    values = _decoded(command)
    assert TARGET in values
    assert ROOT + BS in values
    if op != "mkdir":  # a new folder has no original to back up
        assert RELATIVE in values
    # The refusal the owner reads is Korean too, and must not arrive garbled.
    assert "이 위치는 바로가기 폴더를 거쳐서 바꿀 수 없습니다." in values
    if op == "move":
        assert DESTINATION in values


def test_ascii_paths_keep_the_literals_they_always_had():
    command = _pc_write_command(op="write", root="C:" + BS + "work", target="C:" + BS + "work" + BS + "a.txt",
                                backup_dir="C:" + BS + ".padiem-backup", relative="a.txt", content_b64=TEXT)
    assert "$target = 'C:" + BS + "work" + BS + "a.txt'" in command
    assert "$guardRoot = 'C:" + BS + "work" + BS + "'" in command


def _run_like_the_agent(command):
    """Feed the script to Windows PowerShell's stdin, as the PC's agent does."""
    done = subprocess.run(["powershell", "-noprofile", "-nologo", "-command", "-"],
                          input=(command + "\n").encode("utf-8"), capture_output=True, timeout=120)
    for line in done.stdout.decode("utf-8", "replace").splitlines():
        if line.startswith(PC_WRITE_ACCOUNT_PREFIX):
            return json.loads(base64.b64decode(line[len(PC_WRITE_ACCOUNT_PREFIX):]).decode("utf-8"))
    raise AssertionError("no account line: " + done.stderr.decode("utf-8", "replace")[-400:])


@pytest.mark.skipif(os.name != "nt" or shutil.which("powershell") is None,
                    reason="the PC side is Windows PowerShell reading its script from stdin")
def test_korean_names_are_written_moved_made_and_deleted_on_windows(tmp_path):
    root = str(tmp_path / "자료")
    folder = os.path.join(root, "한글 폴더")
    os.makedirs(folder)
    target = os.path.join(folder, "노트.txt")
    moved = os.path.join(folder, "옮긴 노트.txt")
    backup = str(tmp_path / ".padiem-backup")

    def step(op, path, **options):
        return _run_like_the_agent(_pc_write_command(
            op=op, root=root, target=path, backup_dir=backup,
            relative=os.path.relpath(path, root).replace(BS, "/"), **options))

    written = step("write", target, content_b64=TEXT)
    assert written["ok"] is True and written["target"] in (target, target.replace(BS, "/"))
    with open(target, "rb") as handle:
        assert handle.read() == "본문".encode("utf-8")
    assert step("move", target, destination=moved)["ok"] is True
    assert os.path.exists(moved) and not os.path.exists(target)
    made = step("mkdir", os.path.join(root, "새 폴더"))
    assert made["ok"] is True and os.path.isdir(os.path.join(root, "새 폴더"))
    removed = step("delete", moved)
    assert removed["ok"] is True and not os.path.exists(moved)
    # The original was copied aside before it was removed.
    assert removed["backup"] and os.path.exists(removed["backup"])

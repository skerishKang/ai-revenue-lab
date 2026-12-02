"""A Korean path reaches the PC intact on the executor's read lane and image preview.

The PC's agent feeds every command to "powershell -command -" through standard
input, and Windows PowerShell decodes that input with the machine's legacy code
page (cp949 on a Korean installation). The read lane's one-round-trip script and
its link guard wrote the granted folder and the file path as characters: the round
trip answered read_error for a Korean path, and the guard walked a garbled path,
stopped at the first Korean folder and answered "no link", so a junction with a
Korean name was never seen. The image preview failed with "Illegal characters in
path".

Past ASCII the path now rides as UTF-8 Base64; ASCII paths keep their literals.
"""
from __future__ import annotations

import base64
import contextlib
import os
import re
import shutil
import subprocess
import types

import pytest

from kagent import local_agent_oracle_mesh_executor as ex
from kagent.local_agent_meshcentral_command_port import _wrap
from kagent.local_agent_pc_image_preview import preview_script

BS = "\\"
ROOT = "D:" + BS + "자료"
TARGET = ROOT + BS + "한글 폴더" + BS + "노트.txt"
_ENCODED = re.compile(r"FromBase64String\('([A-Za-z0-9+/=]+)'\)")
_REPARSE_NO = "PADIEM_PC_REPARSE=" + base64.b64encode(b'{"hit":false}').decode("ascii")


def _decoded(command):
    return {base64.b64decode(value).decode("utf-8") for value in _ENCODED.findall(command)}


class _Port:
    """Hands each script to ``answer`` and records it."""

    def __init__(self, answer):
        self.answer = answer
        self.scripts = []

    def run_command(self, *, node_ref, command, timeout_seconds):
        self.scripts.append(command)
        return types.SimpleNamespace(termination="no_exit_code", output=self.answer(command).encode("utf-8"))


def _guard(port, *, granted_root, file_path):
    owner = types.SimpleNamespace(_command_port=port, _console_lock=lambda node: contextlib.nullcontext())
    return ex.OracleMeshExecutor._pc_reparse_check(owner, granted_root=granted_root, file_path=file_path,
                                                    node_ref="node//probe")


def test_the_read_round_trip_and_the_guard_carry_a_korean_path_as_ascii():
    script = ex._single_roundtrip_script(granted_root=ROOT, file_path=TARGET, max_bytes=1024)
    assert script.isascii()
    assert {ROOT + BS, TARGET} <= _decoded(script)
    port = _Port(lambda command: _REPARSE_NO)
    assert _guard(port, granted_root=ROOT, file_path=TARGET) == (False, None, None)
    assert port.scripts[0].isascii()
    assert {ROOT + BS, TARGET} <= _decoded(port.scripts[0])


def test_ascii_paths_keep_the_literals_they_always_had():
    script = ex._single_roundtrip_script(granted_root="C:" + BS + "work",
                                         file_path="C:" + BS + "work" + BS + "a.txt", max_bytes=1024)
    assert "$root = 'C:" + BS + "work" + BS + "';" in script
    assert "$target = 'C:" + BS + "work" + BS + "a.txt';" in script
    assert "$path='C:" + BS + "img" + BS + "a.png';" in preview_script("C:" + BS + "img" + BS + "a.png")


def test_the_image_preview_carries_a_korean_path_as_ascii():
    path = ROOT + BS + "사진.png"
    script = preview_script(path)
    assert script.isascii()
    assert path in _decoded(script)


_TAG = "dsp_" + "0" * 32 + ":" + "1" * 32
_ENVELOPE = re.compile(r"PADIEM_B64=" + re.escape(_TAG) + r":([A-Za-z0-9+/=]*)")


def _run_like_the_agent(script):
    """The executor's own wrapper, fed to Windows PowerShell's stdin as the PC's agent does."""
    done = subprocess.run(["powershell", "-noprofile", "-nologo", "-command", "-"],
                          input=(_wrap(script, envelope_tag=_TAG) + "\r\nexit\r\n").encode("utf-8"),
                          capture_output=True, timeout=120)
    found = _ENVELOPE.search(done.stdout.decode("utf-8", "replace"))
    assert found, done.stderr.decode("utf-8", "replace")[-400:]
    return base64.b64decode(found.group(1)).decode("utf-8")


_WINDOWS = pytest.mark.skipif(os.name != "nt" or shutil.which("powershell") is None,
                              reason="the PC side is Windows PowerShell reading its script from stdin")


@pytest.fixture
def korean_tree(tmp_path):
    root = tmp_path / "자료"
    folder = root / "한글 폴더"
    outside = tmp_path / "outside"
    folder.mkdir(parents=True)
    outside.mkdir()
    (folder / "노트.txt").write_bytes("본문".encode("utf-8"))
    (outside / "secret.txt").write_bytes(b"secret")
    link = root / "링크"
    made = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)], capture_output=True)
    assert made.returncode == 0, made.stderr
    yield root, folder, link
    subprocess.run(["cmd", "/c", "rmdir", str(link)], capture_output=True)


@_WINDOWS
def test_the_round_trip_reads_a_korean_file_on_windows(korean_tree):
    root, folder, _link = korean_tree
    reply = _run_like_the_agent(ex._single_roundtrip_script(
        granted_root=str(root), file_path=str(folder / "노트.txt"), max_bytes=1024))
    verdict, _, body = reply.partition("\n")
    assert verdict.startswith("PADIEM_READ=6:"), reply
    assert base64.b64decode(body.strip()) == "본문".encode("utf-8")


@_WINDOWS
def test_the_guard_sees_a_junction_with_a_korean_name_on_windows(korean_tree):
    root, folder, link = korean_tree
    port = _Port(_run_like_the_agent)
    assert _guard(port, granted_root=str(root), file_path=str(link / "secret.txt"))[:2] == (True, "pc_hit")
    assert _guard(port, granted_root=str(root), file_path=str(folder / "노트.txt")) == (False, None, None)


@_WINDOWS
def test_the_image_preview_opens_a_korean_file_on_windows(tmp_path):
    folder = tmp_path / "사진 폴더"
    folder.mkdir()
    picture = folder / "사진.png"
    picture.write_bytes(base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="))
    assert "PADIEM_PC_PREVIEW=image/jpeg:" in _run_like_the_agent(preview_script(str(picture)))

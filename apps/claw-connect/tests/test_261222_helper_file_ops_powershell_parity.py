"""#9124 files: the helper's answers are the server's PowerShell command's answers.

Windows only (the server's own command is run by Windows PowerShell here). The same real folder
is asked both ways - the command the server builds, and the helper's own read - and the parsed
JSON must be the same: items and their order, paging, text ranges, BOMs, UTF-16, surrogate pairs,
bad UTF-8, folders, missing files. The command is also run with its switched-on header in front,
to hold that PowerShell reads the header as a comment and nothing else.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[1]
ROOT = APP.parents[1]
for _path in (str(APP), str(ROOT / "apps" / "padiem-chat"), str(ROOT / "packages" / "padiem-ai-core")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from app.claw_pc_read_command import pc_read_chunk_command  # noqa: E402
from app.oracle_mesh_pc_paths import PC_FILES_LIST_PAGE_SIZE  # noqa: E402
from app.oracle_mesh_pc_read import _pc_files_command  # noqa: E402
from app.pc_file_direct import list_header  # noqa: E402
from claw_connect import helper_file_ops as ops  # noqa: E402
from padiem_ai_core import pc_file_op_wire as wire  # noqa: E402

POWERSHELL = shutil.which("powershell.exe")
pytestmark = pytest.mark.skipif(sys.platform != "win32" or POWERSHELL is None,
                                reason="the server's own command needs Windows PowerShell")

KOREAN = ("가나다라마바사 PADIEM 한글 문장 입니다.\n" * 30).encode("utf-8")
FILES = {
    "ko.txt": KOREAN, "bom8.txt": b"\xef\xbb\xbf" + KOREAN,
    "le.txt": "유니코드 텍스트 😀 끝".encode("utf-16"),
    "be.txt": b"\xfe\xff" + "유니코드 텍스트 😀 끝".encode("utf-16-be"),
    "bin.dat": b"ab\x00cd", "empty.txt": b"", "only-bom.txt": b"\xef\xbb\xbf",
    "emoji.txt": ("😀가" * 40).encode("utf-8"), "crlf.txt": b"line1\r\nline2\r\nline3",
    "bad8.txt": b"abc\xff\xfedef",
}
FOLDERS = ["하위", "Beta", "alpha-dir", "_under", "10", "2", "Alpha", "가나"]
LISTED = ["a.txt", "b-c.txt", "bc.txt", "가.txt", "나.txt", "Zeta.txt", "co-op.txt", "coop.txt",
          "it's.txt", "숫자1.txt", ".hidden", "한글 이름.txt", "(괄호).txt", "z10.txt", "z2.txt",
          "ÀÉ.txt", "résumé.txt"]


@pytest.fixture(scope="module")
def tree(tmp_path_factory):
    base = tmp_path_factory.mktemp("parity")
    root = base / "승인 폴더"
    root.mkdir()
    for name in FOLDERS:
        (root / name).mkdir()
    for name in LISTED:
        (root / name).write_bytes(("내용 " + name).encode("utf-8"))
    for name, data in FILES.items():
        (root / name).write_bytes(data)
    (root / "하위" / "안쪽.txt").write_bytes("안쪽 글".encode("utf-8"))
    return base, root


def _spell(root) -> str:
    return str(root).replace("\\", "/")


def _powershell(script: str, base: Path) -> dict:
    target = base / "legacy-run.ps1"
    target.write_bytes(b"\xef\xbb\xbf" + ("[Console]::OutputEncoding=New-Object Text.UTF8Encoding $false\n"
                                           + script).encode("utf-8"))
    run = subprocess.run([POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(target)],
                         capture_output=True, timeout=120)
    return json.loads(run.stdout.decode("utf-8").strip())


def _helper(op: dict) -> dict:
    return json.loads(ops.run_file_op(op).decode("utf-8"))


def _list_both(base, root, relative, offset, size):
    command = _pc_files_command(op="list", root=_spell(root), relative=relative,
                                offset=offset, page_size=size)
    mine = _helper({"v": 1, "op": "list", "root": _spell(root), "relative": relative,
                    "offset": offset, "page_size": size})
    return _powershell(command, base), mine


def test_every_page_of_a_folder_lists_the_same_names_in_the_same_order(tree):
    base, root = tree
    seen = []
    offset = 0
    while True:
        legacy, mine = _list_both(base, root, "", offset, 7)
        assert mine == legacy, (offset, mine, legacy)
        seen += [item["Name"] for item in mine["items"]]
        if not mine["has_more"]:
            break
        offset += 7
    assert sorted(seen) == sorted(FOLDERS + LISTED + list(FILES))
    assert seen[0] == "_under"                      # the culture's order: symbols rank before digits


def test_a_subfolder_a_file_target_and_a_missing_folder_answer_the_same(tree):
    base, root = tree
    for relative in ("하위", "하위/안쪽.txt", "없는폴더", "ko.txt"):
        legacy, mine = _list_both(base, root, relative, 0, 50)
        assert mine == legacy, relative


def test_a_junction_in_the_way_is_refused_in_the_same_words(tree, tmp_path):
    base, root = tree
    outside = tmp_path / "밖"
    outside.mkdir()
    (outside / "secret.txt").write_bytes("밖의 비밀".encode("utf-8"))
    link = root / "shortcut"
    made = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)], capture_output=True)
    if made.returncode != 0:
        pytest.skip("this account cannot make a junction")
    try:
        legacy, mine = _list_both(base, root, "shortcut", 0, 50)
        assert mine == legacy == {"error": ops.LINK_MESSAGE_LIST}
        command = pc_read_chunk_command(root=_spell(root), relative="shortcut/secret.txt", offset=0, length=50)
        legacy = _powershell(command, base)
        mine = _helper({"v": 1, "op": "read_chunk", "root": _spell(root), "relative": "shortcut/secret.txt",
                        "offset": 0, "length": 50})
        assert mine == legacy and mine["error"] == "link_refused"
    finally:
        os.rmdir(link)


CHUNKS = [(0, 5), (0, 10), (0, 100_000), (1, 10), (2, 9), (3, 9), (4, 11)]


@pytest.mark.parametrize("name", sorted(FILES) + ["하위", "nope.txt"])
def test_text_ranges_come_back_as_the_same_json(tree, name):
    base, root = tree
    size = len(FILES.get(name, b""))
    for offset, length in CHUNKS + [(size, 5), (max(size - 1, 0), 5), (size + 1, 5)]:
        command = pc_read_chunk_command(root=_spell(root), relative=name, offset=offset, length=length)
        legacy = _powershell(command, base)
        mine = _helper({"v": 1, "op": "read_chunk", "root": _spell(root), "relative": name,
                        "offset": offset, "length": length})
        assert mine == legacy, (name, offset, length)


def test_the_switched_on_header_in_front_of_the_server_command_changes_nothing_in_powershell(
        tree, monkeypatch):
    base, root = tree
    plain_list = _pc_files_command(op="list", root=_spell(root), relative="하위", offset=0,
                                   page_size=PC_FILES_LIST_PAGE_SIZE)
    plain_read = pc_read_chunk_command(root=_spell(root), relative="ko.txt", offset=0, length=40)
    monkeypatch.setenv(wire.SWITCH_ENV, "on")
    header = list_header(root=_spell(root), relative="하위", offset=0, page_size=PC_FILES_LIST_PAGE_SIZE)
    led_read = pc_read_chunk_command(root=_spell(root), relative="ko.txt", offset=0, length=40)
    assert header.startswith(wire.HEADER_OPEN) and led_read.startswith(wire.HEADER_OPEN)
    assert _powershell(header + plain_list, base) == _powershell(plain_list, base)
    assert _powershell(led_read, base) == _powershell(plain_read, base)
    assert _powershell(led_read, base) == _helper(wire.decode_file_op(led_read))

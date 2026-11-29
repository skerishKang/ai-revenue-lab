"""#17 — a fresh Korean .ps1 written by the PC tool gets a UTF-8 BOM."""
from __future__ import annotations

import base64

from app.oracle_mesh_pc_write import _pc_write_command

BOM_EXPR = "[byte[]](0xEF,0xBB,0xBF) + "


def _write(target: str, text: str, *, append: bool = False) -> str:
    return _pc_write_command(
        op="write", root="C:/work", target=target, backup_dir="C:/work/.backup",
        relative="run.ps1", content_b64=base64.b64encode(text.encode("utf-8")).decode("ascii"),
        append=append,
    )


def test_a_korean_ps1_gets_the_bom_that_ps51_needs():
    command = _write("C:/work/run.ps1", "Write-Output '한글 테스트'\n")
    assert BOM_EXPR in command


def test_an_ascii_ps1_is_written_exactly_as_before():
    assert BOM_EXPR not in _write("C:/work/run.ps1", "Write-Output 'ascii'\n")


def test_a_korean_text_file_is_not_touched():
    assert BOM_EXPR not in _write("C:/work/notes.txt", "한글 메모\n")


def test_append_never_inserts_a_bom_in_the_middle_of_a_file():
    assert BOM_EXPR not in _write("C:/work/run.ps1", "이어 쓰기\n", append=True)


def test_content_that_already_has_a_bom_is_left_alone():
    text = "\ufeffWrite-Output '한글'\n"
    assert BOM_EXPR not in _write("C:/work/run.ps1", text)


def test_the_account_line_says_the_bom_was_added():
    command = _write("C:/work/run.ps1", "Write-Output '한글 테스트'\n")
    assert "PowerShell 5.1 호환을 위해 UTF-8 BOM을 붙였습니다." in command
    assert "$account['bom_note']" in command


def test_no_bom_note_when_no_bom_was_added():
    assert "$account['bom_note']" not in _write("C:/work/run.ps1", "Write-Output 'ascii'\n")

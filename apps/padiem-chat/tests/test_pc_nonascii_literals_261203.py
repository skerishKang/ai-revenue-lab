"""A web find or a document read whose name is not plain ASCII reaches the PC intact.

The PC's agent feeds every command to "powershell -command -" through standard
input, and Windows PowerShell decodes that input with the machine's legacy code
page (cp949 on a Korean installation). The web file exchange's find wrote the
granted folders, the folder being swept and the typed name into the command as
characters, so a Korean one arrived as other characters and the PC answered that
nothing was there. A document read wrote the file name and the sheet name the same
way, and one garbled character could swallow the closing quote, so the command
answered nothing at all.

Every such value now rides as UTF-8 Base64, like the listing, search and change
commands, so the command is ASCII only. ASCII values keep the literals they always
had.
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

import app.pc_file_exchange_routes as exchange  # noqa: E402
from app.claw_pc_document_read import pc_document_lines, pc_office_text_lines  # noqa: E402

BS = "\\"
ROOT = "D:" + BS + "자료"
FOLDER = ROOT + BS + "한글 폴더"
NAME = "견적서"
WORKBOOK = "견적서.xlsx"
SHEET = "1분기"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_ENCODED = re.compile(r"FromBase64String\('([A-Za-z0-9+/=]+)'\)")


def _decoded(command):
    return {base64.b64decode(value).decode("utf-8") for value in _ENCODED.findall(command)}


def test_a_find_over_korean_folders_for_a_korean_name_is_ascii_and_exact():
    seed = exchange._seed_search_command([{"path": ROOT}], NAME)
    sweep = exchange._sweep_command(FOLDER, NAME)
    for command in (seed, sweep):
        assert command.isascii()
        assert NAME in _decoded(command)
        # The name is still wildcard-escaped on the PC, after it is decoded there.
        assert "WildcardPattern]::Escape([Text.Encoding]::UTF8.GetString(" in command
    assert ROOT in _decoded(seed)
    assert FOLDER in _decoded(sweep)
    # The marks the result route reads keep their places.
    assert "Select-Object FullName, Name" in seed and " -Recurse " not in seed
    assert "Select-Object FullName, Name" in sweep and " -Recurse " in sweep


def test_an_ascii_find_keeps_the_literals_it_always_had():
    sweep = exchange._sweep_command("C:/work", "report")
    assert "WildcardPattern]::Escape('report')" in sweep
    assert "$padiemFindFolder = 'C:/work'; Get-ChildItem -LiteralPath $padiemFindFolder -Recurse" in sweep
    seed = exchange._seed_search_command([{"path": "C:/work"}], "report")
    assert "Get-ChildItem -LiteralPath @('C:/work')" in seed


@pytest.mark.parametrize("parser_ready", [True, False])
def test_a_korean_workbook_and_sheet_are_ascii_and_exact(parser_ready):
    command = "\n".join(pc_document_lines(name=WORKBOOK, sheet=SHEET, cell_range="A1:C3",
                                          source_max_bytes=None, parser_ready=parser_ready))
    assert command.isascii()
    assert {WORKBOOK, SHEET} <= _decoded(command)
    assert "'A1:C3'" in command


@pytest.mark.parametrize("parser_ready", [True, False])
def test_a_korean_pdf_and_office_document_name_are_ascii_and_exact(parser_ready):
    pdf = "\n".join(pc_document_lines(name="계약서.pdf", page=1, page_count=2,
                                      source_max_bytes=None, parser_ready=parser_ready))
    office = "\n".join(pc_office_text_lines(name="보고서.docx", media_type=DOCX,
                                            source_max_bytes=None, parser_ready=parser_ready))
    for command, name in ((pdf, "계약서.pdf"), (office, "보고서.docx")):
        assert command.isascii()
        assert name in _decoded(command)


def test_ascii_document_names_keep_the_literals_they_always_had():
    command = "\n".join(pc_document_lines(name="quote.xlsx", sheet="Sheet2", cell_range="B2:B2",
                                          source_max_bytes=None, parser_ready=True))
    assert "name='quote.xlsx'" in command and "sheet='Sheet2'" in command


def _run_like_the_agent(script):
    """Feed the script to Windows PowerShell's stdin, as the PC's agent does."""
    payload = "[Console]::OutputEncoding=[Text.Encoding]::UTF8;" + script + "\r\nexit\r\n"
    done = subprocess.run(["powershell", "-noprofile", "-nologo", "-command", "-"],
                          input=payload.encode("utf-8"), capture_output=True, timeout=120)
    return done.stdout.decode("utf-8", "replace")


_WINDOWS = pytest.mark.skipif(os.name != "nt" or shutil.which("powershell") is None,
                              reason="the PC side is Windows PowerShell reading its script from stdin")


@_WINDOWS
def test_a_korean_find_finds_the_file_on_windows(tmp_path):
    root = tmp_path / "자료"
    folder = root / "한글 폴더"
    folder.mkdir(parents=True)
    (folder / "견적서 최종.txt").write_bytes(b"x")
    seed = json.loads(_run_like_the_agent(exchange._seed_search_command([{"path": str(root)}], NAME)))
    assert seed["Name"] == "한글 폴더" and seed["PSIsContainer"] is True
    found = json.loads(_run_like_the_agent(exchange._sweep_command(str(folder), NAME)))
    assert found["Name"] == "견적서 최종.txt"


@_WINDOWS
@pytest.mark.parametrize("parser_ready", [True, False])
def test_a_korean_sheet_reaches_the_parser_header_on_windows(parser_ready):
    lines = pc_document_lines(name=WORKBOOK, sheet=SHEET, cell_range="A1:C3",
                              source_max_bytes=None, parser_ready=parser_ready)
    frame = next(line for line in lines if line.startswith(("$docHeader=", "$frame=")))
    shown = "$docHeader" if parser_ready else "(ConvertTo-Json -InputObject $frame -Compress)"
    header = json.loads(_run_like_the_agent("$size=1;" + frame + ";" + shown))
    assert header["name"] == WORKBOOK and header["sheet"] == SHEET

"""#9098: server grade and real Windows PC document selection/continuation."""
from __future__ import annotations

import asyncio
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest
from padiem_ai_core.pc_chunk_result import pc_chunk_projection
from padiem_ai_core.pc_tool_limits import ADMIN_LIMITS, MEMBER_LIMITS
from app import member_grade_access as grade
from app.claw_pc_read_command import pc_read_chunk_command
from app.mcp_gateway_transport import _static_tool_definitions, validate_tool_arguments

POWERSHELL = shutil.which("powershell.exe") or shutil.which("powershell")
ROOT = Path(__file__).resolve().parents[3]
MOD_PATH = os.pathsep.join((str(ROOT / "apps/korean-ai-code-agent/src"),
                            str(ROOT / "packages/padiem-ai-core")))
PYBIN = str(Path(sys.executable).parent)


def pdf_bytes(*texts: str, encrypt=False):
    from pypdf import PdfWriter
    from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject
    writer = PdfWriter()
    for text in texts:
        page = writer.add_blank_page(width=612, height=792)
        if not text:
            continue  # Real blank page: no PDF content stream.
        font = DictionaryObject({NameObject("/Type"): NameObject("/Font"),
              NameObject("/Subtype"): NameObject("/Type1"),
              NameObject("/BaseFont"): NameObject("/Helvetica")})
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})})
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 12 Tf 20 700 Td ({text}) Tj ET".encode("ascii"))
        page[NameObject("/Contents")] = writer._add_object(stream)
    if encrypt:
        writer.encrypt("synthetic-secret-only")
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


@pytest.mark.parametrize("answer", [True, False, None, "admin", "error"])
def test_verified_owner_grade_has_only_one_admin_spelling(monkeypatch, answer):
    grade._PC_TOOL_LIMITS_CACHE.clear()

    async def check(request, user):
        assert request is not None and user == "document-owner-9098"
        if answer == "error":
            raise RuntimeError("synthetic authority failure")
        return answer

    monkeypatch.setattr(grade, "is_model_admin", check)
    limits = asyncio.run(grade.verified_pc_tool_limits(object(), "document-owner-9098"))
    assert limits is (ADMIN_LIMITS if answer is True else MEMBER_LIMITS)
    large_pdf = {"path": "a.pdf", "page": 1, "page_count": 23}
    large_xlsx = {"path": "a.xlsx", "sheet": "Data", "range": "A1:D1001"}
    assert validate_tool_arguments("pc_read", large_pdf, file_limits=limits) is (answer is True)
    assert validate_tool_arguments("pc_read", large_xlsx, file_limits=limits) is (answer is True)
    assert limits.read_pdf_max_pages == (None if answer is True else 10)
    assert limits.read_xlsx_max_cells == (None if answer is True else 2000)
    tools = {row["name"]: row for row in _static_tool_definitions(file_limits=limits)}
    count_schema = tools["pc_read"]["inputSchema"]["properties"]["page_count"]
    if answer is True:
        assert "maximum" not in count_schema
    else:
        assert count_schema["maximum"] == 10


def _run_windows(tmp_path, filename, **selectors):
    assert POWERSHELL is not None
    code = pc_read_chunk_command(
        root=str(tmp_path), relative=filename, source_max_bytes=None,
        selection_unbounded=True, **selectors)
    assert "unbounded=$true" in code
    assert "PADIEM-PC-DOC/2" in code
    assert "ReparsePoint" in code and "ReadAllBytes" not in code
    command = tmp_path / "test-document-selection.ps1"
    command.write_text(code, encoding="utf-8-sig")
    env = dict(os.environ)
    env["PATH"] = PYBIN + os.pathsep + env.get("PATH", "")
    env["PYTHONPATH"] = MOD_PATH
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    done = subprocess.run(
        [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-File", str(command)], cwd=str(tmp_path), env=env, capture_output=True,
        timeout=90, check=True)
    output = [item for item in done.stdout.decode("utf-8-sig").splitlines() if item.strip()]
    assert len(output) == 1, (output, done.stderr[-500:])
    assert len(output[0].encode("utf-8")) <= 256 * 1024
    return json.loads(output[0])


@pytest.mark.skipif(POWERSHELL is None, reason="real Windows PowerShell required")
def test_real_windows_pdf_23_pages_admin_cursor_reaches_eof(tmp_path):
    (tmp_path / "selection.pdf").write_bytes(
        pdf_bytes(*(f"PAGE_{i:02}" for i in range(1, 24))))
    cursor, pages, chunks = 1, [], 0
    while True:
        result = _run_windows(tmp_path, "selection.pdf", page=cursor, page_count=23)
        assert result["ok"] is True, result
        projected = pc_chunk_projection(
            json.dumps(result, ensure_ascii=False),
            page=cursor, page_count=23, limits=ADMIN_LIMITS)
        assert projected["page_count"] <= 10
        assert projected["source_complete"] is True
        pages.extend(row["text"] for row in projected["pages"])
        chunks += 1
        if projected["eof"]:
            assert projected["next_cursor"] is None
            break
        assert projected["next_cursor"] > cursor
        cursor = projected["next_cursor"]
        assert chunks < 10
    assert chunks == 3
    assert pages == [f"PAGE_{i:02}" for i in range(1, 24)]


@pytest.mark.skipif(POWERSHELL is None, reason="real Windows PowerShell required")
def test_real_windows_xlsx_4004_cells_admin_cursor_reaches_eof(tmp_path):
    from openpyxl import Workbook
    book = Workbook()
    sheet = book.active
    sheet.title = "Data"
    for row in range(1, 1002):
        for col in range(1, 5):
            sheet.cell(row, col, f"R{row:04}C{col}")
    book.save(tmp_path / "selection.xlsx")
    cursor, observed, rounds = "A1:D1001", [], 0
    while True:
        result = _run_windows(tmp_path, "selection.xlsx",
                              sheet="Data", cell_range=cursor)
        assert result["ok"] is True, result
        projected = pc_chunk_projection(
            json.dumps(result, ensure_ascii=False),
            sheet="Data", cell_range=cursor, limits=ADMIN_LIMITS)
        assert 1 <= projected["cell_count"] <= 2000
        assert projected["cell_count"] % 4 == 0
        observed.extend(row["cell"] for row in projected["cells"])
        rounds += 1
        if projected["eof"]:
            assert projected["next_cursor"] is None
            break
        assert projected["next_cursor"] != cursor
        cursor = projected["next_cursor"]
        assert rounds < 10
    expected = [f"{col}{row}" for row in range(1,1002) for col in "ABCD"]
    assert observed == expected
    assert rounds == 3


def test_member_selection_rejections_remain_exact():
    with pytest.raises(ValueError):
        pc_read_chunk_command(root="D:/approved", relative="big.pdf",
                              page=1, page_count=11, source_max_bytes=20_000_000)
    with pytest.raises(ValueError):
        pc_read_chunk_command(root="D:/approved", relative="big.xlsx",
                              sheet="Data", cell_range="A1:D501", source_max_bytes=20_000_000)
    with pytest.raises(ValueError):
        pc_read_chunk_command(root="D:/approved", relative="big.pdf",
                              page=1, page_count=11, selection_unbounded="true")

"""XLSX metadata read uses the existing approved read command."""
import json
import shutil
import subprocess
from zipfile import ZipFile

import pytest

from app.claw_pc_read_command import pc_read_chunk_command
from padiem_ai_core.pc_chunk_result import pc_chunk_projection

PS = shutil.which("powershell.exe") or shutil.which("powershell") or shutil.which("pwsh")
pytestmark = pytest.mark.skipif(not PS, reason="PowerShell required")

NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG = "http://schemas.openxmlformats.org/package/2006/relationships"


def make_book(path):
    with ZipFile(path, "w") as z:
        z.writestr("xl/workbook.xml", f'<workbook xmlns="{NS}" xmlns:r="{REL}"><sheets>'
                   '<sheet name="First" sheetId="9" r:id="rId2"/>'
                   '<sheet name="Second" sheetId="3" r:id="rId1"/></sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels", f'<Relationships xmlns="{PKG}">'
                   f'<Relationship Id="rId1" Type="{REL}/worksheet" Target="worksheets/sheet7.xml"/>'
                   f'<Relationship Id="rId2" Type="{REL}/worksheet" Target="/xl/worksheets/sheet4.xml"/>'
                   '</Relationships>')
        z.writestr("xl/worksheets/sheet4.xml", f'<worksheet xmlns="{NS}"><dimension ref="A1:D2315"/>'
                   '<sheetData><row><c><v>DO_NOT_RETURN</v></c></row></sheetData></worksheet>')
        z.writestr("xl/worksheets/sheet7.xml", f'<worksheet xmlns="{NS}"><sheetData/></worksheet>')
        z.writestr("xl/sharedStrings.xml", "not even valid XML")


def run_pc(tmp_path, name):
    script = pc_read_chunk_command(root=str(tmp_path), relative=name, xlsx_list=True)
    p = tmp_path / "read.ps1"
    p.write_text(script, encoding="utf-8-sig")
    result = subprocess.run([PS, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                             "-File", str(p)], capture_output=True, check=True)
    return json.loads(result.stdout.decode("utf-8-sig"))


def test_xlsx_list_only_metadata(tmp_path):
    make_book(tmp_path / "book.xlsx")
    result = run_pc(tmp_path, "book.xlsx")
    assert result["ok"] is True
    projection = pc_chunk_projection(json.dumps(result), xlsx_list=True)
    assert projection["sheets"] == [{"name": "First", "range": "A1:D2315"},
                                    {"name": "Second", "range": "알 수 없음"}]
    assert "sheet 와 range 를 함께 주면 셀을 읽습니다" in projection["text"]
    assert "DO_NOT_RETURN" not in json.dumps(projection)
    assert projection["eof"] is True


def test_invalid_archive_refused(tmp_path):
    (tmp_path / "bad.xlsx").write_bytes(b"not a zip")
    assert run_pc(tmp_path, "bad.xlsx") == {"ok": False, "error": "xlsx_invalid_archive"}


def test_other_binary_does_not_enter_sheet_list(tmp_path):
    with pytest.raises(ValueError):
        pc_read_chunk_command(root=str(tmp_path), relative="other.bin", xlsx_list=True)


def test_encrypted_or_legacy_container_refused(tmp_path):
    (tmp_path / "locked.xlsx").write_bytes(bytes.fromhex("D0CF11E0A1B11AE1") + b"fixture")
    assert run_pc(tmp_path, "locked.xlsx") == {"ok": False, "error": "xlsx_encrypted_or_legacy"}


def test_zip_without_workbook_refused(tmp_path):
    with ZipFile(tmp_path / "fake.xlsx", "w") as z:
        z.writestr("plain.txt", "not a workbook")
    assert run_pc(tmp_path, "fake.xlsx") == {"ok": False, "error": "xlsx_invalid_workbook"}

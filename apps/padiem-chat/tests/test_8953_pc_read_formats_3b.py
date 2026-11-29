"""#8953 3b: CGI-only real PowerShell -> bounded PDF/XLSX selection child.

Pytest temp data never leaves the test-only directory. No real registered PC
or operator folder is accessed, and the test sets its own PYTHONPATH.
"""
from __future__ import annotations
import io
import json
import os
import subprocess
import shutil
import sys
import zipfile
from pathlib import Path
import pytest

from app.claw_pc_read_command import pc_read_chunk_command
from app.claw_pc_document_read import (
    PC_DOCUMENT_RESPONSE_MAX_BYTES, valid_xlsx_range,
)

from padiem_ai_core.pc_tool_limits import MEMBER_LIMITS

POWERSHELL = shutil.which("powershell.exe") or shutil.which("powershell")
ROOT = Path(__file__).resolve().parents[3]
PY = Path(sys.executable).parent
PY_MODULES = os.pathsep.join((
    str(ROOT / "apps/korean-ai-code-agent/src"),
    str(ROOT / "packages/padiem-ai-core"),
))


def pdf_bytes(*texts: str, encrypt=False):
    from pypdf import PdfWriter
    from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject
    writer=PdfWriter()
    for text in texts:
        page=writer.add_blank_page(width=612,height=792)
        if not text:
            continue  # Real blank page: no PDF content stream.
        font=DictionaryObject({NameObject("/Type"):NameObject("/Font"),
              NameObject("/Subtype"):NameObject("/Type1"),
              NameObject("/BaseFont"):NameObject("/Helvetica")})
        page[NameObject("/Resources")]=DictionaryObject({
            NameObject("/Font"):DictionaryObject({NameObject("/F1"):writer._add_object(font)})})
        stream=DecodedStreamObject()
        stream.set_data(f"BT /F1 12 Tf 20 700 Td ({text}) Tj ET".encode("ascii"))
        page[NameObject("/Contents")]=writer._add_object(stream)
    if encrypt:
        writer.encrypt("synthetic-secret-only")
    out=io.BytesIO()
    writer.write(out)
    return out.getvalue()


def workbook_bytes():
    from openpyxl import Workbook
    book=Workbook()
    a=book.active
    a.title="견적서"
    a["A1"]="항목"
    a["B1"]="단위"
    a["C1"]="계산식"
    a["A2"]="랜선"
    a["B2"]=12
    a["C2"]="=B2*2"
    book.create_sheet("다른시트")["A1"]="not selected"
    out=io.BytesIO()
    book.save(out)
    return out.getvalue()


def run_pc(tmp_path, name, content, selector, *, extractor=True, source_max=MEMBER_LIMITS.read_max_bytes):
    assert POWERSHELL, "Windows PowerShell required"
    path=tmp_path/name
    if content is not None:
        path.write_bytes(content)
    script=pc_read_chunk_command(
        root=str(tmp_path), relative=name, source_max_bytes=source_max, **selector,
    )
    assert "ReparsePoint" in script and "pc_document_binary_wire" in script
    assert "ReadAllBytes" not in script and "ToBase64String" not in script
    command=tmp_path/"read-document.ps1"
    command.write_text(script,encoding="utf-8-sig")
    env=os.environ.copy()
    env["PATH"]=str(PY)+os.pathsep+env.get("PATH","")
    env["PYTHONPATH"]=PY_MODULES if extractor else str(tmp_path)
    env["PYTHONDONTWRITEBYTECODE"]="1"
    result=subprocess.run(
       [POWERSHELL,"-NoProfile","-NonInteractive","-ExecutionPolicy","Bypass",
        "-File",str(command)],
       env=env,capture_output=True,timeout=90,check=True,
    )
    output=result.stdout.decode("utf-8-sig")
    payload=[line for line in output.splitlines() if line.strip()]
    assert len(payload)==1,(payload[-4:],result.stderr[-500:])
    assert len(payload[0].encode("utf-8"))<=PC_DOCUMENT_RESPONSE_MAX_BYTES
    return json.loads(payload[0])


@pytest.mark.skipif(not POWERSHELL,reason="Windows PowerShell required")
def test_selected_pdf_pages_are_original_numbers_and_can_resume(tmp_path):
    data=pdf_bytes("FIRST","SECOND","THIRD","FOURTH")
    first=run_pc(tmp_path,"trial.pdf",data,{"page":2,"page_count":2})
    assert first["ok"] is True,first
    assert [x["page"] for x in first["pages"]]==[2,3]
    assert first["pages"][0]["text"]=="SECOND"
    assert first["next_cursor"]==4
    assert first["truncated"] is True and first["truncation_reason"]=="page_count_limit"
    assert first["source_complete"] is True
    last=run_pc(tmp_path,"trial.pdf",data,{"page":first["next_cursor"],"page_count":10})
    assert last["ok"] is True and [x["page"] for x in last["pages"]]==[4]
    assert last["has_more"] is False and last["eof"] is True


@pytest.mark.skipif(not POWERSHELL,reason="Windows PowerShell required")
def test_excel_sheet_range_addresses_cached_value_and_formula(tmp_path):
    data=workbook_bytes()
    row=run_pc(tmp_path,"trial.xlsx",data,{"sheet":"견적서","cell_range":"A1:C2"})
    assert row["ok"] is True,row
    assert row["sheet"]=="견적서" and row["range"]=="A1:C2"
    assert row["cell_count"]==6 and row["cells"][-1]["formula"]=="=B2*2"
    assert row["cells"][3]=={"cell":"A2","value":"랜선"}
    assert row["cells"][4]=={"cell":"B2","value":"12"}
    assert "다른시트" not in row["text"]
    assert row["source_complete"] is True and row["eof"] is True


@pytest.mark.skipif(not POWERSHELL,reason="Windows PowerShell required")
def test_pdf_scanned_encrypted_and_missing_parser_are_closed(tmp_path):
    from pypdf import PdfWriter
    writer=PdfWriter()
    writer.add_blank_page(width=100,height=100)
    buf=io.BytesIO()
    writer.write(buf)
    assert run_pc(tmp_path,"trial.pdf",buf.getvalue(),{"page":1,"page_count":1})=={
        "ok":False,"error":"ocr_required"}
    assert run_pc(tmp_path,"trial.pdf",pdf_bytes("ONE",encrypt=True),{"page":1,"page_count":1})=={
        "ok":False,"error":"encrypted"}
    missing=run_pc(tmp_path,"trial.pdf",pdf_bytes("ONE"),
                  {"page":1,"page_count":1},extractor=False)
    assert missing=={"ok":False,"error":"extractor_unavailable"}


@pytest.mark.skipif(not POWERSHELL, reason="Windows PowerShell required")
def test_admin_pdf_above_64mib_is_complete_and_member_is_refused(tmp_path):
    path = tmp_path / "trial.pdf"
    raw = pdf_bytes("BEFORE", "AFTER")
    xref = raw.rindex(b"\nxref\n") + 1
    marker = raw.rindex(b"startxref\n") + len(b"startxref\n")
    footer = raw.index(b"\n", marker)
    padding = (b"%" + b"x" * 1022 + b"\n") * 1024
    with path.open("wb") as stream:
        stream.write(raw[:xref])
        for _ in range(65):
            stream.write(padding)
        stream.write(raw[xref:marker])
        stream.write(str(xref + 65 * len(padding)).encode("ascii"))
        stream.write(raw[footer:])
    size = path.stat().st_size
    assert size > 64 * 1024 * 1024
    selector = {"page": 2, "page_count": 1}
    assert run_pc(tmp_path, path.name, None, selector, extractor=False) == {
        "ok": False, "error": "source_limit_exceeded",
    }
    answer = run_pc(tmp_path, path.name, None, selector, source_max=None)
    assert answer["pages"] == [{"page": 2, "text": "AFTER"}]
    assert answer["size_bytes"] == size and answer["source_complete"] and answer["eof"]


@pytest.mark.skipif(not POWERSHELL, reason="Windows PowerShell required")
def test_xlsx_after_16mib_is_read_in_selection_and_text_modes(tmp_path):
    path = tmp_path / "trial.xlsx"
    raw = workbook_bytes()
    with zipfile.ZipFile(io.BytesIO(raw)) as source, zipfile.ZipFile(path, "w") as dest:
        with dest.open("xl/media/padding.bin", "w") as padding:
            block = b"x" * (1024 * 1024)
            for _ in range(17):
                padding.write(block)
        for member in source.infolist():
            dest.writestr(member, source.read(member))
    size = path.stat().st_size
    assert 16 * 1024 * 1024 < size < MEMBER_LIMITS.read_max_bytes
    output = run_pc(
        tmp_path, path.name, None, {"sheet": '견적서', "cell_range": "A2:C2"},
    )
    assert output["ok"] is True, output
    assert output["cells"][0]["value"] == '랜선'
    assert output["size_bytes"] == size
    first = run_pc(tmp_path, path.name, None, {"offset": 0, "length": 10})
    assert first["ok"] and not first["eof"] and first["next_offset"] == 10
    last = run_pc(tmp_path, path.name, None, {"offset": first["next_offset"], "length": 1000})
    assert last["ok"] and last["eof"] and last["partial"] is False
    assert last["size_bytes"] == size and last["next_offset"] == last["text_chars"]
    assert '랜선' in first["text"] + last["text"]
    at_eof = run_pc(tmp_path, path.name, None, {"offset": last["next_offset"], "length": 10})
    assert at_eof["eof"] and at_eof["text"] == ""
    assert at_eof["next_offset"] == last["next_offset"]


def test_reject_unbounded_or_mixed_selectors_before_any_pc_script():
    from padiem_ai_core.pc_document_selectors import (
        valid_pdf_selection,valid_xlsx_selection)
    assert valid_pdf_selection(1,10)
    assert not valid_pdf_selection(1,11)
    assert not valid_pdf_selection(True,1)
    assert valid_xlsx_range("A1:D30")
    assert valid_xlsx_selection("견적서","A1:D30")
    assert not valid_xlsx_selection("견적서","A1:Z100")
    for selector in (
        {"page":0,"page_count":1},
        {"page":1,"page_count":11},
        {"page":1,"page_count":1,"offset":0,"length":100},
        {"sheet":"견적서","cell_range":"A1:Z100"},
        {"sheet":"견적서","cell_range":"C3:A1"},
    ):
        with pytest.raises(ValueError):
            pc_read_chunk_command(root="C:/trial",relative="trial.pdf" if "page" in selector
                                  else "trial.xlsx",**selector)


@pytest.mark.skipif(not POWERSHELL, reason="Windows PowerShell required")
def test_pdf_middle_blank_page_survives_real_pc_child_roundtrip(tmp_path):
    content = pdf_bytes("PAGE_ONE", "", "PAGE_THREE")
    result = run_pc(tmp_path, "trial.pdf", content, {"page": 1, "page_count": 3})
    assert result["ok"] is True, result
    assert result["pages"] == [
        {"page": 1, "text": "PAGE_ONE"},
        {"page": 2, "text": "", "text_missing": True},
        {"page": 3, "text": "PAGE_THREE"},
    ]
    assert result["next_cursor"] is None and result["eof"] is True
    assert result["source_complete"] is True
    assert (tmp_path / "trial.pdf").read_bytes() == content


@pytest.mark.skipif(not POWERSHELL, reason="Windows PowerShell required")
def test_pdf_all_blank_pages_real_pc_child_refuses_ocr_required(tmp_path):
    content = pdf_bytes("", "", "")
    result = run_pc(tmp_path, "trial.pdf", content, {"page": 1, "page_count": 3})
    assert result == {"ok": False, "error": "ocr_required"}
    assert (tmp_path / "trial.pdf").read_bytes() == content

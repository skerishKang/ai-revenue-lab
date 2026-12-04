"""#8953 3c PR2: owned Windows PowerShell -> bundled PDF/XLSX parser EXE.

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
from _support.pc_paired_parser_fixture import make_bundle, rewrite_test_script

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


@pytest.fixture(scope="module", autouse=True)
def _paired_bundle(tmp_path_factory):
    global BUNDLE
    BUNDLE = make_bundle(tmp_path_factory.mktemp("paired_parser_fixture")) if POWERSHELL else None
    yield


def run_pc(tmp_path, name, content, selector, *, extractor=True,
           source_max=MEMBER_LIMITS.read_max_bytes, parser_ready=True,
           python_available=True):
    assert POWERSHELL, "Windows PowerShell required"
    path=tmp_path/name
    if content is not None:
        path.write_bytes(content)
    script=pc_read_chunk_command(
        root=str(tmp_path), relative=name, source_max_bytes=source_max,
        parser_ready=parser_ready, **selector,
    )
    assert "ReparsePoint" in script
    if parser_ready:
        assert "Invoke-PadiemDocumentParser" in script
        assert "Get-Command python" not in script
        assert "kagent.pc_document_binary_wire" not in script
        assert "PADIEM-PC-DOC/2" in script
        assert "[IO.File]::ReadAllBytes($path)" not in script
        assert "ToBase64String" not in script
    else:
        assert "Invoke-PadiemDocumentParser" not in script
        assert "kagent.pc_document_binary_wire" in script
    script = rewrite_test_script(script, BUNDLE) if parser_ready else script
    assert "16000000" not in script
    command=tmp_path/"read-document.ps1"
    command.write_text(script,encoding="utf-8-sig")
    env=os.environ.copy()
    if python_available:
        env["PATH"]=str(PY)+os.pathsep+env.get("PATH","")
    else:
        system_root=Path(os.environ.get("SystemRoot", r"C:\Windows"))
        env["PATH"]=os.pathsep.join((str(system_root/"System32"), str(system_root)))
    env["PYTHONPATH"]=PY_MODULES if python_available else str(tmp_path)
    env["PYTHONDONTWRITEBYTECODE"]="1"
    parser = BUNDLE / "padiem-document-parser.exe"
    parked = BUNDLE / "parser-fixture-only.parked"
    if not extractor:
        parser.rename(parked)
    try:
        result=subprocess.run(
           [POWERSHELL,"-NoProfile","-NonInteractive","-ExecutionPolicy","Bypass",
            "-File",str(command)],
           env=env,capture_output=True,timeout=140,check=True,
        )
    finally:
        if not extractor:
            parked.rename(parser)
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
    assert missing=={"ok":False,"error":"parser_unavailable"}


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


@pytest.mark.skipif(not POWERSHELL, reason="Windows PowerShell required")
def test_paired_parser_tamper_and_version_mismatch_never_fallback(tmp_path):
    content = pdf_bytes("TAMPER_TEST")
    parser = BUNDLE / "padiem-document-parser.exe"
    old = parser.read_bytes()
    try:
        parser.write_bytes(b"tampered")
        assert run_pc(tmp_path, "trial.pdf", content, {"page": 1, "page_count": 1}) == {
            "ok": False, "error": "parser_hash_mismatch"
        }
    finally:
        parser.write_bytes(old)
    status = BUNDLE / "helper-status.json"
    original = status.read_bytes()
    try:
        row = json.loads(original)
        row["version"] = "0.0.0"
        status.write_text(json.dumps(row), encoding="utf-8")
        assert run_pc(tmp_path, "trial.pdf", content, {"page": 1, "page_count": 1}) == {
            "ok": False, "error": "parser_version_mismatch"
        }
    finally:
        status.write_bytes(original)
    assert run_pc(tmp_path, "trial.pdf", content, {"page": 1, "page_count": 1})["ok"] is True


@pytest.mark.skipif(not POWERSHELL, reason="Windows PowerShell required")
@pytest.mark.parametrize(("suffix", "word"), (("docx", "TEST_DOCX"), ("hwpx", "TEST_HWPX")))
def test_paired_parser_existing_office_formats_are_streamed_without_python(tmp_path, suffix, word):
    import zipfile

    def archive(members):
        from io import BytesIO
        stream = BytesIO()
        with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as out:
            for name, body in members:
                out.writestr(name, body)
        return stream.getvalue()

    if suffix == "docx":
        content = archive([("word/document.xml",
            '<?xml version="1.0"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            '<w:body><w:p><w:r><w:t>TEST_DOCX</w:t></w:r></w:p></w:body></w:document>')])
    else:
        content = archive([("mimetype", "application/hwp+zip"),
                           ("Contents/section0.xml",
            '<?xml version="1.0"?><hs:sec xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section"'
            ' xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph">'
            '<hp:p><hp:r><hp:t>TEST_HWPX</hp:t></hp:r></hp:p></hs:sec>')])
    row = run_pc(tmp_path, f"example.{suffix}", content, {"offset": 0, "length": 1024})
    assert row["ok"] is True, row
    assert row["unit"] == "chars" and word in row["text"]
    assert row["partial"] is False and row["eof"] is True


@pytest.mark.skipif(not POWERSHELL, reason="Windows PowerShell required")
@pytest.mark.parametrize(("suffix", "word"), (("docx", "TEST_DOCX"), ("hwpx", "TEST_HWPX")))
def test_unpaired_pc_keeps_existing_python_office_reader(tmp_path, suffix, word):
    from io import BytesIO

    stream = BytesIO()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as out:
        if suffix == "docx":
            out.writestr("word/document.xml",
                '<?xml version="1.0"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                '<w:body><w:p><w:r><w:t>TEST_DOCX</w:t></w:r></w:p></w:body></w:document>')
        else:
            out.writestr("mimetype", "application/hwp+zip")
            out.writestr("Contents/section0.xml",
                '<?xml version="1.0"?><hs:sec xmlns:hs="http://schemas.openxmlformats.org/hwpml/2011/section"'
                ' xmlns:hp="http://schemas.openxmlformats.org/hwpml/2011/paragraph">'
                '<hp:p><hp:r><hp:t>TEST_HWPX</hp:t></hp:r></hp:p></hs:sec>')
    row = run_pc(tmp_path, f"example.{suffix}", stream.getvalue(),
                 {"offset": 0, "length": 1024}, extractor=False, parser_ready=False)
    assert row["ok"] is True, row
    assert row["unit"] == "chars" and word in row["text"]
    assert row["partial"] is False and row["eof"] is True


@pytest.mark.skipif(not POWERSHELL, reason="Windows PowerShell required")
def test_unpaired_pc_without_python_gets_explicit_extractor_error(tmp_path):
    row = run_pc(tmp_path, "example.docx", b"not-an-archive",
                 {"offset": 0, "length": 16}, extractor=False,
                 parser_ready=False, python_available=False)
    assert row == {"ok": False, "error": "legacy_python_missing"}


@pytest.mark.skipif(not POWERSHELL, reason="Windows PowerShell required")
@pytest.mark.parametrize(("suffix", "member", "word"), [
    ("docx", "word/document.xml", "TEST_DOCX"),
    ("hwpx", "Contents/section0.xml", "TEST_HWPX"),
])
def test_unpaired_pc_document_search_keeps_existing_python_path(tmp_path, suffix, member, word):
    from app.claw_pc_search_command import pc_search_command

    with zipfile.ZipFile(tmp_path / f"example.{suffix}", "w") as archive:
        if suffix == "docx":
            body = ('<?xml version="1.0"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                    '<w:body><w:p><w:r><w:t>TEST_DOCX</w:t></w:r></w:p></w:body></w:document>')
        else:
            archive.writestr("mimetype", "application/hwp+zip")
            body = ('<?xml version="1.0"?><hs:sec xmlns:hs="http://schemas.openxmlformats.org/hwpml/2011/section"'
                    ' xmlns:hp="http://schemas.openxmlformats.org/hwpml/2011/paragraph">'
                    '<hp:p><hp:r><hp:t>TEST_HWPX</hp:t></hp:r></hp:p></hs:sec>')
        archive.writestr(member, body)
    script = pc_search_command(
        roots=[{"label": "owned", "path": str(tmp_path)}],
        query=word, mode="content", parser_ready=False,
    )
    assert "Invoke-PadiemDocumentParser" not in script
    script_path = tmp_path / "search-legacy.ps1"
    script_path.write_text(script, encoding="utf-8-sig")
    env = os.environ.copy()
    env["PATH"] = str(PY) + os.pathsep + env.get("PATH", "")
    env["PYTHONPATH"] = PY_MODULES
    run = subprocess.run(
        [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-File", str(script_path)],
        capture_output=True, timeout=40, check=True, env=env,
    )
    result = json.loads(run.stdout.decode("utf-8-sig"))
    assert result["ok"] is True, result
    assert result["office"] == "parser"
    assert result["entries"][0]["content_state"] == "matched"
    assert word in result["entries"][0]["snippet"]


@pytest.mark.skipif(not POWERSHELL, reason="Windows PowerShell required")
def test_missing_paired_parser_refuses_document_content_search_not_empty_success(tmp_path):
    from app.claw_pc_search_command import pc_search_command
    (tmp_path / "trial.pdf").write_bytes(pdf_bytes("TEST_TEXT"))
    ps = pc_search_command(roots=[{"label": "owned", "path": str(tmp_path)}],
                           query="TEST_TEXT", mode="content", parser_ready=True)
    ps = rewrite_test_script(ps, BUNDLE)
    script_path = tmp_path / "search-owned.ps1"
    script_path.write_text(ps, encoding="utf-8-sig")
    exe = BUNDLE / "padiem-document-parser.exe"
    parked = BUNDLE / "parser-owned.parked"
    exe.rename(parked)
    try:
        run = subprocess.run(
            [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-File", str(script_path)],
            capture_output=True, timeout=40, check=True,
        )
        result = json.loads(run.stdout)
        assert result == {"ok": False, "error": "parser_unavailable"}, result
    finally:
        parked.rename(exe)


def test_admin_document_selection_carries_the_server_marker_to_the_parser_path(tmp_path):
    """#9098 6번 · #9030: the verified-admin selection marker reaches the fixed parser."""
    ps = pc_read_chunk_command(
        root=str(tmp_path), relative="a.pdf", page=1, page_count=23,
        parser_ready=True, selection_unbounded=True,
    )
    assert "page_count=23" in ps
    assert "unbounded=$true" in ps
    assert "padiem-document-parser.exe" in ps


def test_member_document_selection_keeps_the_page_cap_on_the_parser_path(tmp_path):
    """#9098 6번: without the server marker the member page cap still refuses first."""
    with pytest.raises(ValueError):
        pc_read_chunk_command(
            root=str(tmp_path), relative="a.pdf", page=1, page_count=23,
            parser_ready=True, selection_unbounded=False,
        )

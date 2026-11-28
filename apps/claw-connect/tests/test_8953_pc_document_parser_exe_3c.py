"""#8953 3c: binary document EXE contract and Windows process-tree timeout."""
from __future__ import annotations

from io import BytesIO
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import time
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

ROOT = Path(__file__).resolve().parents[3]
AGENT = ROOT / "apps" / "korean-ai-code-agent" / "src"
CORE = ROOT / "packages" / "padiem-ai-core"
CONNECT = ROOT / "apps" / "claw-connect"
for path in (str(AGENT), str(CORE), str(CONNECT)):
    if path not in sys.path:
        sys.path.insert(0, path)

from document_parser_entry import supervise
from kagent.pc_document_binary_wire import MAGIC, MAX_SELECTION_SOURCE_BYTES, parse_binary


def frame(meta: dict, source: bytes) -> bytes:
    header = json.dumps(meta, ensure_ascii=False, separators=(",", ":")).encode()
    return MAGIC + struct.pack("!I", len(header)) + header + source


def run_source(meta: dict, source: bytes) -> dict:
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join((str(AGENT), str(CORE), str(CONNECT)))
    proc = subprocess.run(
        [sys.executable, str(CONNECT / "document_parser_entry.py")],
        input=frame(meta, source), capture_output=True, timeout=15, env=env,
    )
    assert proc.returncode == 0, proc.stderr[:500]
    assert not proc.stderr
    return json.loads(proc.stdout)


def pdf_bytes(text="HELLO_PDF") -> bytes:
    from pypdf import PdfWriter
    from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject
    pdf = PdfWriter()
    page = pdf.add_blank_page(width=300, height=200)
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    })
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({NameObject("/F1"): pdf._add_object(font)})
    })
    contents = DecodedStreamObject()
    contents.set_data(f"BT /F1 14 Tf 30 90 Td ({text}) Tj ET".encode())
    page[NameObject("/Contents")] = pdf._add_object(contents)
    result = BytesIO()
    pdf.write(result)
    return result.getvalue()


def xlsx_bytes() -> bytes:
    from openpyxl import Workbook
    book = Workbook()
    ws = book.active
    ws.title = "내역"
    ws["A1"], ws["B1"] = "케이블", "=1+2"
    buf = BytesIO()
    book.save(buf)
    return buf.getvalue()


def zip_bytes(*members) -> bytes:
    buf = BytesIO()
    with ZipFile(buf, "w", ZIP_DEFLATED) as archive:
        for name, body in members:
            archive.writestr(name, body)
    return buf.getvalue()


def office_bytes(suffix: str) -> bytes:
    if suffix == "docx":
        return zip_bytes(("word/document.xml",
            '<?xml version="1.0"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            '<w:body><w:p><w:r><w:t>HELLO_DOCX</w:t></w:r></w:p></w:body></w:document>'))
    return zip_bytes(
        ("mimetype", "application/hwp+zip"),
        ("Contents/section0.xml",
         '<?xml version="1.0"?><hs:sec xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section"'
         ' xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph">'
         '<hp:p><hp:r><hp:t>HELLO_HWPX</hp:t></hp:r></hp:p></hs:sec>'))


PDF = "application/pdf"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
HWPX = "application/hwp+zip"


@pytest.mark.parametrize(("name","media","source","meta","expected"), [
    ("a.pdf", PDF, pdf_bytes, {"mode":"select","page":1,"page_count":1}, "HELLO_PDF"),
    ("a.xlsx", XLSX, xlsx_bytes, {"mode":"select","sheet":"내역","range":"A1:B1"}, "케이블"),
    ("a.docx", DOCX, lambda: office_bytes("docx"), {"mode":"extract"}, "HELLO_DOCX"),
    ("a.hwpx", HWPX, lambda: office_bytes("hwpx"), {"mode":"extract"}, "HELLO_HWPX"),
])
def test_binary_stdin_supports_existing_four_formats(name,media,source,meta,expected):
    result = run_source({"name":name,"media_type":media,**meta}, source())
    assert result["ok"] is True, result
    assert expected in result["text"]


def test_binary_selection_preserves_3b_formula_and_cursor_contract():
    result = run_source({"mode":"select","name":"a.xlsx","media_type":XLSX,
                         "sheet":"내역","range":"A1:B1"}, xlsx_bytes())
    assert result["cells"][1]["formula"] == "=1+2"
    assert result["cells"][1]["value"] == ""
    assert result["source_complete"] is True
    assert result["has_more"] is False


def test_xlsx_larger_than_old_16mib_prefix_is_read_whole():
    from zipfile import ZIP_STORED
    large = BytesIO(xlsx_bytes())
    with ZipFile(large, "a") as archive:
        archive.writestr("xl/media/unreferenced-data.bin", b"Z" * (17 * 1024 * 1024),
                         compress_type=ZIP_STORED)
    assert len(large.getvalue()) > 16 * 1024 * 1024
    parsed = run_source({"mode":"select","name":"a.xlsx","media_type":XLSX,
                         "sheet":"내역","range":"A1:B1"}, large.getvalue())
    assert parsed["ok"] is True, parsed
    assert parsed["cells"][0]["value"] == "케이블"
    assert parsed["source_complete"] is True


@pytest.mark.parametrize("meta,expected", [
    ({"mode":"unexpected","name":"a.pdf","media_type":PDF},"mode_invalid"),
    ({"mode":"select","name":"../a.pdf","media_type":PDF,"page":1,"page_count":1},"range_invalid"),
    ({"mode":"select","name":"a.pdf","media_type":PDF,"page":True,"page_count":1},"range_invalid"),
    ({"mode":"select","name":"a.pdf","media_type":PDF,"page":1,"page_count":11},"range_invalid"),
    ({"mode":"select","name":"a.xlsx","media_type":XLSX,"sheet":"내역","range":"A1:Z100"},"cell_limit_exceeded"),
    ({"mode":"extract","name":"a.png","media_type":"image/png"},"range_invalid"),
    ({"mode":"extract","name":"a.docx","media_type":DOCX,"base64":"aGk="},"range_invalid"),
])
def test_bad_mode_path_mixed_fields_and_ranges_are_refused(meta,expected):
    assert parse_binary(BytesIO(frame(meta,b"test"))) == {
        "ok":False, "error":expected,
    }


def test_invalid_selectors_refused_without_pdf_or_xlsx_dependencies(monkeypatch):
    # Simulate a PC where both optional document readers are unavailable.
    # Refusal codes must reflect the input, not the missing parser package.
    monkeypatch.setitem(sys.modules, "openpyxl", None)
    monkeypatch.setitem(sys.modules, "pypdf", None)
    xlsx = {"mode":"select","name":"a.xlsx","media_type":XLSX,"sheet":"내역"}
    pdf = {"mode":"select","name":"a.pdf","media_type":PDF,"page":1}
    for header, reason in (
        ({**xlsx,"range":"A1:Z100"}, "cell_limit_exceeded"),
        ({**xlsx,"range":"A0:A3"}, "range_invalid"),
        ({**xlsx,"range":"XFE1:XFE2"}, "range_invalid"),
        ({**xlsx,"range":"C10:A1"}, "range_invalid"),
        ({**pdf,"page_count":11}, "range_invalid"),
        ({"mode":"unexpected","name":"a.xlsx","media_type":XLSX}, "mode_invalid"),
    ):
        assert parse_binary(BytesIO(frame(header,b"not a document"))) == {
            "ok":False,"error":reason,
        }
    assert parse_binary(BytesIO(frame({**xlsx,"range":"A1:B1"},b"not a document"))) == {
        "ok":False,"error":"extractor_unavailable",
    }


def test_malformed_header_and_64mib_plus_one_source_are_refused():
    assert parse_binary(BytesIO(b"random")) == {"ok":False,"error":"range_invalid"}
    meta = {"mode":"select","name":"a.pdf","media_type":PDF,"page":1,"page_count":1}
    oversized = b"A" * (MAX_SELECTION_SOURCE_BYTES + 1)
    assert parse_binary(BytesIO(frame(meta, oversized))) == {
        "ok":False,"error":"source_limit_exceeded"}


def test_unknown_exe_cli_mode_is_not_an_execution_escape():
    # -I removes the checkout and PYTHONPATH: a refused mode must not need kagent.
    proc = subprocess.run([sys.executable,"-I",str(CONNECT / "document_parser_entry.py"),
                           "--unreviewed"],capture_output=True,timeout=6)
    assert proc.returncode == 0
    assert json.loads(proc.stdout) == {"ok":False,"error":"mode_invalid"}


def test_timeout_kills_worker_and_descendant(tmp_path):
    marker = tmp_path / "spawned-child-pid.txt"
    script = (
        "import subprocess,sys,time,pathlib;"
        "p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(90)']);"
        "pathlib.Path(sys.argv[1]).write_text(str(p.pid));"
        "time.sleep(90)"
    )
    start = time.monotonic()
    result = supervise(
        BytesIO(b""), worker_argv=[sys.executable,"-c",script,str(marker)],
        timeout_seconds=2.0,
    )
    assert json.loads(result) == {"ok":False,"error":"parser_timeout"}
    assert time.monotonic() - start < 8.0
    assert marker.exists(), "The grandchild must actually have been started"
    child_pid = int(marker.read_text())
    if os.name == "nt":
        # Windows: an exited process must not remain openable by PID.
        import ctypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [ctypes.c_uint,ctypes.c_int,ctypes.c_uint]
        kernel.OpenProcess.restype = ctypes.c_void_p
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        for _ in range(20):
            handle = kernel.OpenProcess(0x1000,False,child_pid)
            if not handle:
                break
            kernel.CloseHandle(handle)
            time.sleep(0.05)
        else:
            pytest.fail("Timed-out grandchild survived Windows job termination")
    else:
        # POSIX process group gets SIGKILL. A defunct reparented process
        # may remain until init reaps it, but cannot execute.
        try:
            status = Path(f"/proc/{child_pid}/stat").read_text().split()[2]
            assert status == "Z"
        except FileNotFoundError:
            pass


def test_oversized_child_stdout_refused_without_model_projection():
    script = "import sys;sys.stdout.write('X'*300000+'\\n')"
    result = supervise(BytesIO(b""),worker_argv=[sys.executable,"-c",script],
                       timeout_seconds=3.0)
    assert json.loads(result) == {"ok":False,"error":"response_bytes_limit"}


def test_packager_and_release_manifest_do_not_create_separate_parser_updates():
    builder = (CONNECT / "build-windows-document-parser.ps1").read_text()
    assembler = (CONNECT / "assemble-windows-pc-helper-release.ps1").read_text()
    assert "CONNECT_VERSION" in builder
    assert "SOURCE_DATE_EPOCH" in builder
    assert "pypdf==6" in (CONNECT / "requirements-pc-document-parser-build.txt").read_text()
    assert "padiem-user-helper.exe" in assembler and "padiem-document-parser.exe" in assembler
    assert "pc-helper-manifest.json" in assembler
    assert "downloads.padiem.net" not in assembler

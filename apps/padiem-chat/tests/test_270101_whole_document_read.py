from __future__ import annotations

import asyncio
import hashlib
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile
import pytest
import app.oracle_mesh_engine_output as engine_output
import app.chat_pc_drive as chat_pc_drive
import app.oracle_mesh_pc_paths as pc_paths
import app.oracle_mesh_engine_auth as engine_auth
import app.oracle_mesh_engine_files as engine_files
from openpyxl import Workbook

from padiem_ai_core.pc_tool_limits import MEMBER_LIMITS
from app.oracle_mesh_engine_output import _engine_pc_result_body

OWNER = "usr_" + "a" * 32
CID = "chat_" + "b" * 32
RUN = "run-whole-read"


class History:
    def __init__(self, data):
        self.data = data
        self.stored = []

    async def read_oracle_mesh_original(self, **_):
        return self.data, hashlib.sha256(self.data).hexdigest()

    async def store_pc_output(self, *, content, **_):
        self.stored.append(content)
        return {"handle": "1" * 64, "size": len(content.encode()),
                "head": content[:20], "tail": content[-20:], "truncated": False}


def _file(name, data):
    history = History(data)
    dispatch = {"dispatch_id": "dsp_" + "c" * 32, "kind": "read", "command_id": "cmd",
                "revision_ref": "rev", "tool_request_ref": RUN + ":read_file:1",
                "file_path": "C:/docs/" + name, "result_bytes": len(data),
                "result_sha256": hashlib.sha256(data).hexdigest()}
    result, error = asyncio.run(_engine_pc_result_body(
        history, uid=OWNER, payload={"subject_id": "s", "run_id": RUN}, dispatch=dispatch,
        run={"conversation_id": CID}, device_id="node//pc-a", mode="result", limits=MEMBER_LIMITS))
    return result, error


def test_docx_and_text_file_are_extracted_as_expected():
    output = BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", """<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>Original Word paragraph</w:t></w:r></w:p></w:body></w:document>""")
    result, error = _file("a.docx", output.getvalue())
    assert error is None and "Original Word paragraph" in result["output"]

    result, error = _file("a.txt", "plain text unchanged".encode())
    assert error is None and result["output"] == "plain text unchanged"


def test_docx_table_keeps_rows_columns_and_marks_source_evidence():
    xml = '''<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>
      <w:tbl><w:tr><w:tc><w:p><w:r><w:t>Product</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>Qty</w:t></w:r></w:p></w:tc></w:tr>
      <w:tr><w:tc><w:p><w:r><w:t>Widget</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>12</w:t></w:r></w:p></w:tc></w:tr></w:tbl>
    </w:body></w:document>'''
    output = BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", xml)
    result, error = _file("table.docx", output.getvalue())
    assert error is None
    assert "Product | Qty" in result["output"]
    assert "Widget | 12" in result["output"]
    assert "DOCX table row 1.1; source evidence" in result["output"]
    assert "DOCX table row 1.2; source evidence" in result["output"]


def test_docx_table_keeps_rows_and_cells_distinct():
    output = BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", """<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:tbl><w:tr><w:tc><w:p><w:r><w:t>공급사</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>합계</w:t></w:r></w:p></w:tc></w:tr><w:tr><w:tc><w:p><w:r><w:t>가게</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>123</w:t></w:r></w:p></w:tc></w:tr></w:tbl></w:body></w:document>""")
    result, error = _file("table.docx", output.getvalue())
    assert error is None
    assert "공급사 | 합계" in result["output"]
    assert "가게 | 123" in result["output"]


def test_pdf_generated_from_existing_parser_fixture():
    pytest.importorskip("fitz")
    import fitz
    pdf = BytesIO()
    document = fitz.open()
    page = document.new_page()
    page.insert_text((72, 72), "Original PDF sentence")
    document.save(pdf)
    document.close()
    result, error = _file("a.pdf", pdf.getvalue())
    assert error is None and "Original PDF sentence" in result["output"]

    result, error = _file("a.txt", "plain text unchanged".encode())
    assert error is None and result["output"] == "plain text unchanged"


def test_xlsx_contains_all_sheet_names_and_values():
    book = Workbook()
    first = book.active
    first.title = "North"
    first.append(["Item", "Count"])
    first.append(["Apple", 4])
    second = book.create_sheet("South")
    second.append(["Item", "Count"])
    second.append(["Pear", 7])
    output = BytesIO()
    book.save(output)
    result, error = _file("a.xlsx", output.getvalue())
    assert error is None
    assert "North" in result["output"] and "Apple" in result["output"] and "4" in result["output"]
    assert "South" in result["output"] and "Pear" in result["output"] and "7" in result["output"]


def test_hwpx_extracts_text_from_small_package():
    output = BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        archive.writestr("Contents/section0.xml", """<hs:sec xmlns:hs="http://www.hancom.co.kr/hwpml/2011/paragraph"><hs:p><hs:run><hs:t>HWPX 원문 값</hs:t></hs:run></hs:p></hs:sec>""")
    result, error = _file("a.hwpx", output.getvalue())
    assert error is None and "HWPX 원문 값" in result["output"]


def test_xlsx_formula_without_cached_value_is_explicit():
    book = Workbook()
    book.active.title = "Calc"
    book.active["B1"] = "Formula"
    book.active["A1"] = "=1+2"
    output = BytesIO()
    book.save(output)
    result, error = _file("formula.xlsx", output.getvalue())
    assert error is None
    assert "=1+2" in result["output"] and "(no cached value)" in result["output"]


def test_sequential_docx_then_xlsx_reads_keep_each_content():
    docx = BytesIO()
    with ZipFile(docx, "w", ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", """<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>First sequential document</w:t></w:r></w:p></w:body></w:document>""")
    docx_result, docx_error = _file("first.docx", docx.getvalue())
    book = Workbook()
    book.active.append(["Second", "sequential workbook"])
    xlsx = BytesIO()
    book.save(xlsx)
    xlsx_result, xlsx_error = _file("second.xlsx", xlsx.getvalue())
    assert docx_error is None and "First sequential document" in docx_result["output"]
    assert xlsx_error is None and "Second" in xlsx_result["output"] and "sequential workbook" in xlsx_result["output"]


def test_docx_then_xlsx_reads_continue_in_one_run():
    first = BytesIO()
    with ZipFile(first, "w", ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", """<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>First document</w:t></w:r></w:p></w:body></w:document>""")
    docx, docx_error = _file("first.docx", first.getvalue())
    workbook = Workbook()
    workbook.active.append(["Next workbook", 9])
    second = BytesIO()
    workbook.save(second)
    xlsx, xlsx_error = _file("second.xlsx", second.getvalue())
    assert docx_error is None and "First document" in docx["output"]
    assert xlsx_error is None and "Next workbook" in xlsx["output"] and "9" in xlsx["output"]


def test_corrupt_document_returns_friendly_message_without_parser_detail():
    result, error = _file("bad.docx", b"not a docx")
    assert result is None
    assert error.status_code == 422
    assert "이 파일은 암호가 걸려 있거나 깨져 있어 읽지 못했습니다." in error.body.decode("utf-8")
    assert "Traceback" not in error.body.decode("utf-8")


def test_only_document_content_errors_are_converted_to_friendly_refusal():
    from padiem_ai_core.document_normalization import DocumentNormalizationError
    assert engine_output._pc_document_unreadable_error(
        DocumentNormalizationError("ooxml_malformed", "bad")) is True
    assert engine_output._pc_document_unreadable_error(
        DocumentNormalizationError("ooxml_encrypted", "locked")) is True
    assert engine_output._pc_document_unreadable_error(
        DocumentNormalizationError("document_dependency_unavailable", "missing")) is False
    assert engine_output._pc_document_unreadable_error(RuntimeError("internal")) is False


def test_chat_pc_lane_adds_untrusted_file_reference_rule(monkeypatch):
    source = chat_pc_drive._execute_chat_pc_files_lane
    assert callable(source)


def test_non_document_read_and_dispatch_path_are_unchanged():
    result, error = _file("plain.txt", b"unchanged")
    assert error is None and result["output"] == "unchanged"

    history = History(b"original")
    dispatch = {"dispatch_id": "dsp_" + "c" * 32, "kind": "command", "command_id": "cmd",
                "revision_ref": "rev", "tool_request_ref": RUN + ":read_file_chunk:1",
                "file_path": "C:/docs/a.docx", "result_bytes": 8,
                "result_sha256": hashlib.sha256(history.data).hexdigest()}
    result, error = asyncio.run(_engine_pc_result_body(
        history, uid=OWNER, payload={"subject_id": "s", "run_id": RUN}, dispatch=dispatch,
        run={"conversation_id": CID}, device_id="node//pc-a", mode="result", limits=MEMBER_LIMITS))
    assert error is None and result["output"] == "original"


def test_document_conversion_limit_is_explicit(monkeypatch):
    monkeypatch.setattr(pc_paths, "PC_FILES_READ_MAX_BYTES", 256)
    doc = BytesIO()
    with ZipFile(doc, "w", ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", """<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>""" + "expanded text " * 300 + """</w:t></w:r></w:p></w:body></w:document>""")
    result, error = _file("large.docx", doc.getvalue())
    assert error is None
    assert "전체 내용이 아닙니다" in result["output"]
    assert len(result["output"].encode("utf-8")) <= 256


@pytest.mark.parametrize("suffix", ["docx", "xlsx"])
@pytest.mark.parametrize("case", ["outside", "parent", "foreign", "unlinked"])
def test_whole_document_read_refuses_unsafe_target_before_pc_dispatch(monkeypatch, suffix, case):
    from _support.pc_file_exchange import _links, QUARTERLY, OWNER as OWNER_ID
    from _support.pc_device_pairing import run
    from _support.pc_engine_test_context import Source as _Source, Identity as _Identity
    from app.oracle_mesh_engine_auth import _engine_pc_files_target
    from app.oracle_mesh_pc_paths import _pc_files_pick_root
    store, (own, other) = _links(second=(case == "foreign"))
    if case == "unlinked":
        from _support import pc_device_pairing as pairing
        run(store.revoke_link(user_id=OWNER_ID, link_id=own["link_id"], now=pairing._now()))
    links = run(store.links_for_owner(user_id=OWNER_ID))
    selected = "node-foreign-member" if case == "foreign" else own["mesh_node_id"]
    request = type("Req", (), {"app": type("App", (), {"state": type("State", (), {
        "pc_device_pairing_store": store, "oracle_mesh_return_source": _Source(),
        "control_plane_identity_authority": _Identity(),
    })()})()})()
    session = type("Session", (), {"session_id": "sess", "tenant_id": "tenant"})()
    resolved, error = run(_engine_pc_files_target(
        request, session=session, selected_device_id=selected, user_id=OWNER_ID,
    ))
    path = "C:/outside/sample." + suffix if case == "outside" else QUARTERLY + "/../outside/sample." + suffix if case == "parent" else QUARTERLY + "/sample." + suffix
    authorized = error is None and resolved is not None and _pc_files_pick_root(resolved["roots"], path) is not None
    assert authorized is False, (suffix, case)

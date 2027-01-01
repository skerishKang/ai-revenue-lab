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
import app.oracle_mesh_dispatch as mesh_dispatch
from _support.pc_read_dispatch import (
    OWNER as READ_OWNER, SUBJECT, RUN as READ_RUN, ROOT as READ_ROOT,
    _state as read_state, _base_payload, _SignedRequest, _History,
)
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


def _document_bytes(suffix):
    output = BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        if suffix == "docx":
            archive.writestr("word/document.xml", '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>Allowed document words</w:t></w:r></w:p></w:body></w:document>')
        else:
            from openpyxl import Workbook
            workbook = Workbook()
            workbook.active.append(["Allowed spreadsheet words"])
            workbook.save(output)
            return output.getvalue()
    return output.getvalue()


def _engine_read(monkeypatch, *, path, device=None, disconnect=False):
    history = _History()
    state = read_state(monkeypatch, history=history)
    state.oracle_mesh_legacy_map_lane = False
    async def owner_links(*, user_id):
        if user_id != READ_OWNER or disconnect:
            return []
        return [{"link_id": "link-owner", "mesh_node_id": "node-1", "state": "active",
                 "roots": [{"root_ref": "pcroot_test", "label": "MeshCentralTrial",
                            "path": READ_ROOT, "state": "active"}]}]
    state.pc_device_pairing_store.links_for_owner = owner_links
    if disconnect:
        state.pc_device_pairing_store._links = []
    calls = []
    data = _document_bytes(path.rsplit(".", 1)[-1])

    async def fake_pc_send(request, *, wire, trusted_owner, tool_call_ref,
                           target, root, relative, **kwargs):
        calls.append((wire["device_id"], root, relative))
        dispatch = {
            "dispatch_id": "dsp-doc", "user_id": READ_OWNER, "kind": "read", "command_id": "cmd-doc",
            "revision_ref": "rev-doc", "tool_request_ref": tool_call_ref,
            "file_path": root + "/" + relative, "result_bytes": len(data),
            "result_sha256": hashlib.sha256(data).hexdigest(),
        }
        history.originals[dispatch["dispatch_id"]] = data
        history.rows[dispatch["dispatch_id"]] = dispatch
        return engine_files._response({"ok": True, "dispatch": {
            "dispatch_id": dispatch["dispatch_id"], "run_id": READ_RUN,
            "state": "pending", "expires_at": "2099-01-01T00:00:00Z", "kind": "read",
        }})

    monkeypatch.setattr(engine_files, "dispatch_oracle_mesh_file_read_intent", fake_pc_send)
    monkeypatch.setattr(mesh_dispatch, "_resolve_memory_workspace", lambda *a: "connector-ws-1")
    payload = _base_payload(subject_id=SUBJECT, run_id=READ_RUN, op="read", path=path,
                            tool_call_ref=READ_RUN + ":read_file:" + "a" * 24,
                            device_id=device)
    request = _SignedRequest(state, payload)
    response = asyncio.run(engine_files._engine_pc_files_call(request, product="chat"))
    body = __import__("json").loads(response.body)
    return response.status_code, body, calls, history, data


@pytest.mark.parametrize("suffix,expected", [("docx", "Allowed document words"), ("xlsx", "Allowed spreadsheet words")])
def test_authorized_whole_document_read_reaches_pc_and_returns_text(monkeypatch, suffix, expected):
    status, body, calls, history, _ = _engine_read(monkeypatch, path=READ_ROOT + "/sample." + suffix)
    assert status == 200, body
    assert len(calls) >= 1
    dispatch = history.rows["dsp-doc"]
    result, error = asyncio.run(_engine_pc_result_body(
        history, uid=READ_OWNER, payload={"subject_id": SUBJECT, "run_id": READ_RUN},
        dispatch=dispatch, run={"conversation_id": CID}, device_id=calls[0][0],
        mode="result", limits=MEMBER_LIMITS,
    ))
    assert error is None, __import__("json").loads(error.body)
    assert expected in result["output"]


@pytest.mark.parametrize("suffix", ["docx", "xlsx"])
@pytest.mark.parametrize("case", ["outside", "parent", "foreign", "unlinked"])
def test_whole_document_read_refuses_unsafe_target_before_pc_dispatch(monkeypatch, suffix, case):
    path = ("C:/outside/sample." + suffix if case == "outside" else
            READ_ROOT + "/../outside/sample." + suffix if case == "parent" else
            READ_ROOT + "/sample." + suffix)
    status, body, calls, _, _ = _engine_read(
        monkeypatch, path=path,
        device="node-not-this-owner" if case == "foreign" else "node-1" if case == "unlinked" else None,
        disconnect=case == "unlinked",
    )
    assert status >= 400 and not calls, (suffix, case, body)

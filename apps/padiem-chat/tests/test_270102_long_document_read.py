"""긴 문서를 끝까지 읽는 길: 미리보기 안내, 이어 읽기, XLSX 행/시트, 스캔 PDF."""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from openpyxl import Workbook

from app.oracle_mesh_engine_output import _engine_pc_result_body
from app.pc_document_result import document_answer
from padiem_ai_core.output_store import OutputStore
from padiem_ai_core.pc_chunk_result import pc_chunk_projection
from padiem_ai_core.pc_tool_limits import MEMBER_LIMITS

OWNER = "usr_" + "a" * 32
CONVERSATION = "chat_" + "b" * 32
RUN = "run-long-doc"


class _History:
    def __init__(self, data: bytes, tmp_path):
        self.data = data
        self.outputs = OutputStore(tmp_path / "outputs")

    async def read_oracle_mesh_original(self, **_):
        return self.data, hashlib.sha256(self.data).hexdigest()

    async def store_pc_output(self, *, content, **_):
        return self.outputs.store(content, owner=OWNER, source="test")

    def read_output(self, handle: str, offset: int, length: int):
        return self.outputs.read_page(handle, owner=OWNER, offset=offset, length=length)


def _read_file(name: str, data: bytes, tmp_path):
    history = _History(data, tmp_path)
    dispatch = {
        "dispatch_id": "dsp_" + "c" * 32, "kind": "read", "command_id": "cmd",
        "revision_ref": "rev", "tool_request_ref": RUN + ":read_file:1",
        "file_path": "C:/docs/" + name, "result_bytes": len(data),
        "result_sha256": hashlib.sha256(data).hexdigest(),
    }
    result, error = asyncio.run(_engine_pc_result_body(
        history, uid=OWNER, payload={"subject_id": "s", "run_id": RUN}, dispatch=dispatch,
        run={"conversation_id": CONVERSATION}, device_id="node//pc-a", mode="result",
        limits=MEMBER_LIMITS))
    return result, error, history


def _docx(text: str) -> bytes:
    output = BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        archive.writestr(
            "word/document.xml",
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            "<w:body><w:p><w:r><w:t>" + text + "</w:t></w:r></w:p></w:body></w:document>",
        )
    return output.getvalue()


def _xlsx(sheets: dict[str, list[list[object]]]) -> bytes:
    book = Workbook()
    first = True
    for title, rows in sheets.items():
        sheet = book.active if first else book.create_sheet(title)
        if first:
            sheet.title = title
            first = False
        for row in rows:
            sheet.append(row)
    output = BytesIO()
    book.save(output)
    return output.getvalue()


def _document_range(data: bytes, name: str, select: dict):
    answer = document_answer(select, name, BytesIO(data), len(data))
    return json.loads(answer), answer


def _long_text(prefix: str, middle: str, suffix: str, total: int = 20_000) -> str:
    filler = total - len(prefix) - len(middle) - len(suffix)
    left = filler // 2
    return prefix + "가" * left + middle + "나" * (filler - left) + suffix


def test_1_long_docx_preview_has_all_numbers_and_next_read_reaches_middle(tmp_path):
    text = _long_text("BEGIN-270102|", "|MIDDLE-270102|", "|END-270102")
    assert len(text) == 20_000
    result, error, _ = _read_file("long.docx", _docx(text), tmp_path)
    assert error is None, getattr(error, "body", error)
    preview = result["output"].split("\n[읽기 안내]")[0]
    assert len(preview) == 4101
    assert "BEGIN-270102" in preview and "END-270102" in preview
    assert "전체 20,000자" in result["output"]
    offset = int(re.search(r"offset=(\d+)", result["output"]).group(1))
    assert offset == 1638
    page, raw = _document_range(
        _docx(text), "long.docx", {"mode": "extract", "offset": offset, "length": 65_536})
    projected = pc_chunk_projection(raw, offset=offset, length=65_536)
    seen = preview + projected["text"]
    assert "BEGIN-270102" in seen and "MIDDLE-270102" in seen and "END-270102" in seen
    assert page["ok"] is True and projected["next_offset"] == 20_000


def test_2_xlsx_rows_501_and_1200_are_readable_after_500_and_sheet_list(tmp_path):
    rows = [["번호", "값"]] + [[i, f"값-{i}"] for i in range(1, 1201)]
    data = _xlsx({"Data": rows})
    result, error, _ = _read_file("long.xlsx", data, tmp_path)
    assert error is None, getattr(error, "body", error)
    assert "[시트 목록]" in result["output"]
    assert "Data" in result["output"]
    assert "1200행" in result["output"]
    assert 'range="A502:B1201"' in result["output"]
    for cell_range, expected in (("A501:B501", "값-500"), ("A502:B502", "값-501"),
                                 ("A1201:B1201", "값-1200")):
        _page, raw = _document_range(
            data, "long.xlsx", {"mode": "select", "sheet": "Data", "range": cell_range})
        projected = pc_chunk_projection(
            raw, sheet="Data", cell_range=cell_range, limits=MEMBER_LIMITS)
        assert expected in projected["text"]


def test_3_three_sheets_show_names_and_rows_first_and_read_each(tmp_path):
    sheets = {
        "첫째": [["키", "값"], ["a", "첫값"]],
        "둘째": [["키", "값"], ["b", "둘값"]],
        "셋째": [["키", "값"], ["c", "셋값"]],
    }
    data = _xlsx(sheets)
    result, error, _ = _read_file("three.xlsx", data, tmp_path)
    assert error is None, getattr(error, "body", error)
    output = result["output"]
    assert output.startswith("[시트 목록]")
    sheet_index = output.index("[Sheet:")
    for title in ("첫째", "둘째", "셋째"):
        assert output.index(title) < sheet_index
    assert output.count("전체 1행(머리글 포함 2행)") == 3
    _page, raw = _document_range(
        data, "three.xlsx", {"mode": "select", "sheet": "둘째", "range": "A2:B2"})
    projected = pc_chunk_projection(
        raw, sheet="둘째", cell_range="A2:B2", limits=MEMBER_LIMITS)
    assert "둘값" in projected["text"]


@pytest.mark.parametrize("encoding", ["utf-8", "cp949"])
def test_4_long_txt_preview_note_and_stored_range_reach_middle(tmp_path, encoding):
    text = _long_text("BEGIN-TXT|", "|MIDDLE-TXT|", "|END-TXT|")
    data = text.encode(encoding)
    result, error, history = _read_file("long.txt", data, tmp_path)
    assert error is None, getattr(error, "body", error)
    note = result["output"].split("\n[읽기 안내]")[-1]
    assert "전체 20,000자" in note and "claw.pc.read_output" in note
    match = re.search(r'handle="([0-9a-f]{64})", offset=(\d+), length=(\d+)', note)
    assert match is not None
    page = history.read_output(match.group(1), int(match.group(2)), int(match.group(3)))
    seen = result["output"].split("\n[읽기 안내]")[0] + page["content"]
    assert "BEGIN-TXT" in seen and "MIDDLE-TXT" in seen and "END-TXT" in seen


def test_5_short_documents_keep_their_previous_output(tmp_path):
    docx, error, _ = _read_file("short.docx", _docx("짧은 문서"), tmp_path)
    assert error is None and docx["output"] == "짧은 문서"
    txt, error, _ = _read_file("short.txt", "짧은 글".encode("cp949"), tmp_path)
    assert error is None and txt["output"] == "짧은 글"
    xlsx, error, _ = _read_file(
        "short.xlsx", _xlsx({"계산": [["항목", "값"], ["사과", 4]]}), tmp_path)
    assert error is None
    assert "사과" in xlsx["output"] and "4" in xlsx["output"]
    assert "[시트 목록]" not in xlsx["output"]
    assert "[읽기 안내]" not in xlsx["output"]


def test_6_scan_pdf_uses_the_plain_scanned_paper_message(tmp_path):
    pytest.importorskip("fitz")
    import fitz
    pdf = BytesIO()
    document = fitz.open()
    document.new_page()
    document.save(pdf)
    document.close()
    result, error, _ = _read_file("scan.pdf", pdf.getvalue(), tmp_path)
    assert result is None and error.status_code == 422
    body = error.body.decode("utf-8")
    assert "이 PDF에는 읽을 수 있는 글자가 없습니다. 종이를 스캔한 파일로 보입니다." in body
    assert "암호" not in body and "깨져" not in body


def test_range_command_header_names_document_offset_and_xlsx_sheet_range(monkeypatch):
    from app.claw_pc_read_command import pc_read_chunk_command
    from padiem_ai_core import pc_file_op_wire as wire
    monkeypatch.setenv("MESH_QUEUE_PC_HELPER_FILES", "on")
    docx = pc_read_chunk_command(
        root="D:/문서", relative="long.docx", offset=1638, length=65_536)
    op = wire.decode_file_op(docx)
    assert op["op"] == "read_document"
    assert op["select"] == {"mode": "extract", "offset": 1638, "length": 65_536}
    xlsx = pc_read_chunk_command(
        root="D:/문서", relative="long.xlsx", sheet="Data", cell_range="A502:B502")
    op = wire.decode_file_op(xlsx)
    assert op["op"] == "read_document"
    assert op["select"] == {"mode": "select", "sheet": "Data", "range": "A502:B502"}

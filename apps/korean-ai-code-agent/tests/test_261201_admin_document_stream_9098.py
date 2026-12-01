"""#9098 PC document child: v2 verified-admin header pages, legacy stays member."""
from __future__ import annotations

import json
import struct
from io import BytesIO
import pytest
from kagent import pc_document_binary_wire as wire
from kagent.document_selection_child import MAX_PDF_PAGES, MAX_XLSX_CELLS


def _frame(header, source, *, v2=True):
    magic = wire.STREAM_MAGIC if v2 else wire.MAGIC
    payload = json.dumps(header, ensure_ascii=False).encode("utf-8")
    return BytesIO(magic + struct.pack("!I", len(payload)) + payload + source)


def test_admin_v2_pdf_reads_ten_at_a_time_and_cursor_to_eof():
    from tests.test_8953_pc_document_selection_3b import pdf_bytes
    source = pdf_bytes(*(f"P{n:02}" for n in range(1,24)))
    base = {
        "mode": "select", "size_bytes": len(source),
        "name": "doc.pdf", "media_type": "application/pdf",
        "page_count": 23, "unbounded": True,
    }
    all_pages = []
    cursor = 1
    for _ in range(3):
        reply = wire.parse_binary(_frame({**base,"page":cursor}, source))
        assert reply["ok"] is True, reply
        assert 1 <= reply["page_count"] <= MAX_PDF_PAGES
        all_pages.extend(x["page"] for x in reply["pages"])
        if reply["eof"]:
            assert reply["next_cursor"] is None
            break
        cursor = reply["next_cursor"]
    assert all_pages == list(range(1,24))


@pytest.mark.parametrize("unbounded", [None, False, "true", 1])
def test_child_rejects_large_pdf_without_exact_admin_marker(unbounded):
    from tests.test_8953_pc_document_selection_3b import pdf_bytes
    source = pdf_bytes("P1", "P2")
    header = {"mode":"select","size_bytes":len(source),"name":"doc.pdf",
              "media_type":"application/pdf","page":1,"page_count":23}
    if unbounded is not None:
        header["unbounded"] = unbounded
    result = wire.parse_binary(_frame(header,source))
    assert result == {"ok":False,"error":"range_invalid"}


def test_admin_xlsx_more_than_2000_cells_resumes_without_missing_rows():
    from openpyxl import Workbook
    book = Workbook()
    sheet = book.active
    sheet.title = "Data"
    for row in range(1, 1002):
        sheet.cell(row,1,f"R{row}")
        sheet.cell(row,2,f"S{row}")
    buf=BytesIO()
    book.save(buf)
    source=buf.getvalue()
    base={"mode":"select","size_bytes":len(source),"name":"doc.xlsx",
          "media_type":"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
          "sheet":"Data","unbounded":True}
    cursor="A1:B1001"
    cells=[]
    for _ in range(3):
        reply=wire.parse_binary(_frame({**base,"range":cursor},source))
        assert reply["ok"] is True,reply
        assert 1<=reply["cell_count"]<=MAX_XLSX_CELLS
        cells.extend(x["cell"] for x in reply["cells"])
        if reply["eof"]:
            assert reply["next_cursor"] is None
            break
        cursor=reply["next_cursor"]
    assert cells == [f"{c}{row}" for row in range(1,1002) for c in "AB"]
    assert wire.parse_binary(_frame({k:v for k,v in {**base,"range":"A1:B1001"}.items()
                                      if k!="unbounded"},source)) == {
        "ok":False,"error":"cell_limit_exceeded",
    }

"""#9124 17: 64 MiB PDF · 16 MiB Office 원본을 조각으로 끝까지 읽는다.

원본은 한 번에 실리지 않는다. PC 수신부는 선언된 크기만큼 stdin 을 임시 파일로
흘려 받고, 그 원본에서 쪽·셀·글자 구간을 차례로 돌려준다. 여기서는 그 조각들을
끝까지 이어 붙인 결과가 원본과 같은지(빠진 쪽·셀이 없는지)와, 조각의
``next_offset`` 이 끊기지 않는지를 고정한다. 64 MiB 는 기존 관리자 PDF 상한
시험과 같은 방식(본문 뒤 1 MiB 주석 패딩)으로 만들고, 16 MiB Office 는 압축되지
않는 패딩 부재로 만든다 — 두 수는 새로 만든 값이 아니라 기존 상수다.
"""
from __future__ import annotations

import hashlib
import json
import os
import struct
from io import BytesIO

import zipfile

from kagent import pc_document_binary_wire as wire

PDF_MEDIA = "application/pdf"
XLSX_MEDIA = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _frame(header: dict, source: bytes) -> BytesIO:
    payload = json.dumps(header).encode("utf-8")
    return BytesIO(wire.STREAM_MAGIC + struct.pack("!I", len(payload)) + payload + source)


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _pdf_with_comment_padding(*labels: str) -> bytes:
    """A readable PDF whose source is padded past 64 MiB.

    The padding is a run of PDF comments placed between the page objects and the
    xref table, and the xref offset is rewritten to match — the file stays a
    valid document, the page objects stay small, and the source is large.
    """
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    writer = PdfWriter()
    for label in labels:
        page = writer.add_blank_page(width=612, height=792)
        resources = DictionaryObject()
        font = DictionaryObject()
        font[NameObject("/Type")] = NameObject("/Font")
        font[NameObject("/Subtype")] = NameObject("/Type1")
        font[NameObject("/BaseFont")] = NameObject("/Helvetica")
        fonts = DictionaryObject()
        fonts[NameObject("/F1")] = writer._add_object(font)
        resources[NameObject("/Font")] = fonts
        page[NameObject("/Resources")] = resources
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 16 Tf 72 720 Td ({label}) Tj ET".encode("ascii"))
        page[NameObject("/Contents")] = writer._add_object(stream)
    out = BytesIO()
    writer.write(out)
    raw = out.getvalue()
    xref = raw.rindex(b"\nxref\n") + 1
    start = raw.rindex(b"startxref\n") + len(b"startxref\n")
    footer = raw.index(b"\n", start)
    padding = (b"%" + b"x" * 1022 + b"\n") * 1024
    blocks = 65
    return (raw[:xref] + padding * blocks + raw[xref:start]
            + str(xref + blocks * len(padding)).encode("ascii") + raw[footer:])


def _workbook_past_16mib(rows: int = 60, columns: int = 40) -> bytes:
    """A real worksheet inside a >16 MiB package, as Office files arrive today."""
    from openpyxl import Workbook

    book = Workbook()
    sheet = book.active
    sheet.title = "Data"
    for row in range(1, rows + 1):
        for column in range(1, columns + 1):
            sheet.cell(row, column, f"R{row}C{column}")
    original = BytesIO()
    book.save(original)
    packaged = BytesIO()
    block = os.urandom(1024 * 1024)
    with zipfile.ZipFile(BytesIO(original.getvalue())) as source, \
            zipfile.ZipFile(packaged, "w", zipfile.ZIP_STORED) as target:
        with target.open("xl/media/padding.bin", "w") as padding:
            for _ in range(17):
                padding.write(block)
        for member in source.infolist():
            target.writestr(member, source.read(member))
    return packaged.getvalue()


def test_admin_reads_a_64mib_pdf_to_the_last_page():
    labels = [f"P{n:02}" for n in range(1, 24)]
    source = _pdf_with_comment_padding(*labels)
    assert len(source) > 64 * 1024 * 1024
    header = {
        "mode": "select", "size_bytes": len(source), "name": "big.pdf",
        "media_type": PDF_MEDIA, "page_count": len(labels), "unbounded": True,
    }
    pages, chunks, cursor = [], [], 1
    while True:
        reply = wire.parse_binary(_frame({**header, "page": cursor}, source))
        assert reply["ok"] is True, reply
        chunks.append(reply["text"])
        pages.extend(reply["pages"])
        if reply["eof"]:
            assert reply["next_cursor"] is None
            break
        assert reply["next_cursor"] == pages[-1]["page"] + 1
        cursor = reply["next_cursor"]
    assert len(chunks) > 1
    assert [row["page"] for row in pages] == list(range(1, len(labels) + 1))
    assert [row["text"] for row in pages] == labels
    # 조각을 이어 붙인 전체 읽기 = 쪽을 한 번에 읽었을 때의 문서 전체 텍스트
    expected = "\n\n".join(f"[page {n}]\n{label}" for n, label in enumerate(labels, 1))
    assert _digest("\n\n".join(chunks)) == _digest(expected)


def test_admin_reads_a_16mib_workbook_cell_by_cell_to_the_last_row():
    source = _workbook_past_16mib()
    assert len(source) > 16 * 1024 * 1024
    header = {
        "mode": "select", "size_bytes": len(source), "name": "big.xlsx",
        "media_type": XLSX_MEDIA, "sheet": "Data", "unbounded": True,
    }
    cells, cursor, rounds = [], "A1:AN60", 0
    while True:
        reply = wire.parse_binary(_frame({**header, "range": cursor}, source))
        assert reply["ok"] is True, reply
        rounds += 1
        cells.extend(reply["cells"])
        if reply["eof"]:
            assert reply["next_cursor"] is None
            break
        cursor = reply["next_cursor"]
    assert rounds > 1
    from openpyxl.utils.cell import get_column_letter

    assert [(row["cell"], row["value"]) for row in cells] == [
        (f"{get_column_letter(column)}{row}", f"R{row}C{column}")
        for row in range(1, 61) for column in range(1, 41)
    ]


def test_office_text_chunks_cover_every_character_from_the_first_to_the_last():
    source = _workbook_past_16mib(rows=20, columns=10)
    header = {
        "mode": "extract", "size_bytes": len(source), "name": "big.xlsx",
        "media_type": XLSX_MEDIA,
    }
    whole = wire.parse_binary(_frame({**header, "offset": 0, "length": 1_000_000}, source))
    assert whole["ok"] is True and whole["eof"] is True and whole["partial"] is False
    pieces, offset = [], 0
    while True:
        reply = wire.parse_binary(_frame({**header, "offset": offset, "length": 512}, source))
        assert reply["ok"] is True, reply
        pieces.append(reply["text"])
        assert reply["next_offset"] > offset or reply["eof"]
        offset = reply["next_offset"]
        if reply["eof"]:
            break
    assert _digest("".join(pieces)) == _digest(whole["text"])

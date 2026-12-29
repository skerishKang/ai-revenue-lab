"""Focused regression for the #5568 PDF to Markdown conversion engine.

PDFs here are authored with the repository's own locked pypdf writer and a raw
content stream, the convention already used by
``apps/padiem-chat/tests/test_binary_document_attachments.py``; ReportLab is an
optional extra and stays out of this path. Each text run is placed at an exact
baseline and rotation, because that is the only way to prove the layout
reconstruction rather than describe it.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import struct
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

import pytest

pypdf = pytest.importorskip("pypdf")
from pypdf import PdfWriter
from pypdf.generic import (
    ArrayObject, DecodedStreamObject, DictionaryObject, NameObject, NumberObject
)

import padiem_ai_core.pdf_markdown as pdf_markdown
from padiem_ai_core.document_normalization import (
    MAX_PDF_PAGES as _CORE_MAX_PDF_PAGES,
    MAX_PDF_PAGE_TEXT_CHARS as _CORE_MAX_PDF_PAGE_TEXT_CHARS,
)
from padiem_ai_core.document_normalization import DocumentNormalizationError
from padiem_ai_core.pdf_markdown import (
    CONVERT_MODE_FAST,
    CONVERT_MODE_PRECISE,
    CONVERT_MODE_VERIFY,
    PRECISE_MODE_UNAVAILABLE,
    ConversionNotices,
    _digit_preservation,
    _layer_mismatches,
    convert_pdf_to_markdown,
)

PAGE_WIDTH = 595.0
PAGE_HEIGHT = 842.0
ENGINE_SOURCE = Path(pdf_markdown.__file__).read_text(encoding="utf-8")


@dataclass(frozen=True)
class TextOp:
    """One text-showing operator at an exact baseline."""

    text: str
    x: float
    y: float
    size: float = 11.0
    rotate: float = 0.0


def _literal(value: str) -> bytes:
    cleaned = value.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    return cleaned.encode("cp1252", errors="replace")


def _number(value: float) -> str:
    return f"{value + 0.0:.5f}"


def _stream(ops: list[TextOp]) -> bytes:
    chunks: list[bytes] = []
    for op in ops:
        radians = math.radians(op.rotate)
        cosine, sine = math.cos(radians), math.sin(radians)
        matrix = (
            op.size * cosine,
            op.size * sine,
            -op.size * sine,
            op.size * cosine,
            op.x,
            op.y,
        )
        chunks.append(
            b"BT\n"
            + (" ".join(_number(value) for value in matrix) + " Tm\n").encode("ascii")
            + b"/F1 1 Tf\n("
            + _literal(op.text)
            + b") Tj\nET\n"
        )
    return b"".join(chunks)


def build_pdf(pages: list[list[TextOp]], *, rotate_entry: int | None = None) -> bytes:
    writer = PdfWriter()
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    font_ref = writer._add_object(font)
    for ops in pages:
        page = writer.add_blank_page(width=PAGE_WIDTH, height=PAGE_HEIGHT)
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref})}
        )
        if ops:
            content = DecodedStreamObject()
            content.set_data(_stream(ops))
            page[NameObject("/Contents")] = writer._add_object(content)
        if rotate_entry is not None:
            page[NameObject("/Rotate")] = NumberObject(rotate_entry)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def blank_pdf(count: int = 1) -> bytes:
    writer = PdfWriter()
    for _ in range(count):
        writer.add_blank_page(width=PAGE_WIDTH, height=PAGE_HEIGHT)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def convert(pdf: bytes, *, mode: str = CONVERT_MODE_FAST):
    return convert_pdf_to_markdown(
        name="document.pdf", media_type="application/pdf", payload=pdf, mode=mode
    )


_PROSE = [
    TextOp("Contract Summary", 72, 780, size=20),
    TextOp("Scope", 72, 748, size=14),
    TextOp("The vendor delivers the platform in three", 72, 716),
    TextOp("phases with monthly acceptance reviews", 72, 702),
    TextOp("and a final handover report", 72, 688),
    TextOp("Payment is due within thirty days", 72, 640),
    TextOp("of each acceptance notice", 72, 626),
]

_TABLE_ROWS = [
    ("Item", "Qty", "Price"),
    ("Server", "2", "1200"),
    ("License", "10", "350"),
    ("Support", "3", "90"),
]


def _table_ops() -> list[TextOp]:
    ops: list[TextOp] = [TextOp("Pricing", 72, 800, size=14)]
    for index, cells in enumerate(_TABLE_ROWS):
        y = 760 - index * 18
        ops.append(TextOp(cells[0], 72, y))
        ops.append(TextOp(cells[1], 260, y))
        ops.append(TextOp(cells[2], 430, y))
    return ops


def prose_pdf() -> bytes:
    return build_pdf([_PROSE, []])


# ---------------------------------------------------------------------------
# Layout reconstruction
# ---------------------------------------------------------------------------


def test_headings_and_paragraph_carryover_come_from_the_layout() -> None:
    result = convert(build_pdf([_PROSE]))
    lines = [line for line in result.markdown.splitlines() if line.strip()]

    assert lines[0] == "<!-- padiem:page 1 -->"
    assert lines[1] == "# Contract Summary"
    assert lines[2] == "## Scope"
    # Three short lines under one heading are one wrapped sentence, so they are
    # one paragraph; the wide gap above "Payment" is the page's own break signal.
    assert lines[3] == (
        "The vendor delivers the platform in three phases with monthly "
        "acceptance reviews and a final handover report"
    )
    assert lines[4] == "Payment is due within thirty days of each acceptance notice"
    assert result.page_count == 1
    assert result.mode == CONVERT_MODE_FAST
    assert result.warnings == ()


def test_column_aligned_rows_become_a_github_markdown_table() -> None:
    result = convert(build_pdf([_table_ops()]))

    assert "## Pricing" in result.markdown
    assert "| Item | Qty | Price |" in result.markdown
    assert "| --- | --- | --- |" in result.markdown
    assert "| Server | 2 | 1200 |" in result.markdown
    assert "| Support | 3 | 90 |" in result.markdown


def test_reflowed_prose_chunks_are_not_promoted_to_a_table() -> None:
    # One sentence emitted as adjacent text-showing operators: the classic way a
    # naive column detector turns a paragraph into a table.
    words = ["alpha", "bravo", "charlie", "delta", "echo", "foxtrot"]
    ops: list[TextOp] = []
    for row in range(4):
        x = 72.0
        for word in words:
            ops.append(TextOp(f"{word} ", x, 740 - row * 14))
            x += (len(word) + 1) * 5.5
    result = convert(build_pdf([ops]))

    assert "|" not in result.markdown
    assert "alpha bravo charlie delta echo foxtrot" in result.markdown


def test_list_markers_become_markdown_lists() -> None:
    ops = [
        TextOp("Deliverables", 72, 780, size=14),
        TextOp("* Source documents", 72, 750),
        TextOp("* Handover report", 72, 736),
        TextOp("1. First phase", 72, 710),
        TextOp("2. Second phase", 72, 696),
    ]
    result = convert(build_pdf([ops]))

    assert "- Source documents" in result.markdown
    assert "- Handover report" in result.markdown
    assert "1. First phase" in result.markdown
    assert "2. Second phase" in result.markdown


def test_wide_line_spacing_keeps_each_of_six_lines_separate() -> None:
    lines = [
        "Item   Asset   Place   Amount",
        "1   Deposit   Bank   3,000,000",
        "2   Car   Home   5,000,000",
        "3   Deposit   Rental   50,000,000",
        "4   Insurance   Office   3,000,000",
        "5   Goods   Home   1,000,000",
    ]
    ops = [
        TextOp(text, 72, 760 - index * 30, size=11)
        for index, text in enumerate(lines)
    ]
    result = convert(build_pdf([ops]))

    emitted = [
        line for line in result.markdown.splitlines()
        if line.strip() and not line.startswith("<!--")
    ]
    assert emitted == lines
    assert "|" not in result.markdown


def test_double_spaced_lines_stay_separate() -> None:
    lines = ["First line", "Second line", "Third line"]
    ops = [
        TextOp(text, 72, 760 - index * 22, size=11)
        for index, text in enumerate(lines)
    ]
    result = convert(build_pdf([ops]))

    emitted = [
        line for line in result.markdown.splitlines()
        if line.strip() and not line.startswith("<!--")
    ]
    assert emitted == lines


def test_normal_leading_lines_still_join_as_a_paragraph() -> None:
    lines = ["First wrapped", "second wrapped", "third wrapped"]
    ops = [
        TextOp(text, 72, 760 - index * 18, size=11)
        for index, text in enumerate(lines)
    ]
    result = convert(build_pdf([ops]))

    assert "First wrapped second wrapped third wrapped" in result.markdown


def test_wide_line_spacing_reads_the_font_size_from_the_font_operator() -> None:
    lines = [
        "Item   Asset   Place   Amount",
        "1   Deposit   Bank   3,000,000",
        "2   Car   Home   5,000,000",
    ]
    writer = PdfWriter()
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    })
    font_ref = writer._add_object(font)
    page = writer.add_blank_page(width=PAGE_WIDTH, height=PAGE_HEIGHT)
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref}),
    })
    chunks = []
    for index, text in enumerate(lines):
        y = 760 - index * 30
        chunks.append(
            b"BT\n/F1 11 Tf\n"
            + f"1 0 0 1 72 {y} Tm\n".encode("ascii")
            + b"(" + _literal(text) + b") Tj\nET\n"
        )
    content = DecodedStreamObject()
    content.set_data(b"".join(chunks))
    page[NameObject("/Contents")] = writer._add_object(content)
    buffer = BytesIO()
    writer.write(buffer)

    result = convert(buffer.getvalue())
    emitted = [
        line for line in result.markdown.splitlines()
        if line.strip() and not line.startswith("<!--")
    ]
    assert emitted == lines

_AUTHORING_FONT_PATH = (
    Path(__file__).parent / "fixtures" / "pdf_authoring"
    / "PadiemNotoSansKRAuthoringTest-Regular.ttf"
)
_TTF_BYTES = _AUTHORING_FONT_PATH.read_bytes()
_TTF_CMAP: dict[int, int] = {}
_TTF_ADVANCES: dict[int, int] = {}
_TTF_UNITS = 0

def _ttf_offset(data: bytes, tag: bytes) -> int | None:
    count = struct.unpack_from(">H", data, 4)[0]
    for index in range(count):
        record = 12 + index * 16
        if data[record:record + 4] == tag:
            return struct.unpack_from(">I", data, record + 8)[0]
    return None

def _load_authoring_font() -> None:
    global _TTF_UNITS
    if _TTF_CMAP:
        return
    cmap_offset = _ttf_offset(_TTF_BYTES, b"cmap")
    assert cmap_offset is not None
    count = struct.unpack_from(">H", _TTF_BYTES, cmap_offset + 2)[0]
    subtable = None
    for index in range(count):
        record = cmap_offset + 4 + index * 8
        platform, encoding = struct.unpack_from(">HH", _TTF_BYTES, record)
        offset = cmap_offset + struct.unpack_from(">I", _TTF_BYTES, record + 4)[0]
        if struct.unpack_from(">H", _TTF_BYTES, offset)[0] == 4 and (
            platform == 0 or (platform == 3 and encoding in (0, 1))
        ):
            subtable = offset
            break
    assert subtable is not None
    segments = struct.unpack_from(">H", _TTF_BYTES, subtable + 6)[0] // 2
    ends = subtable + 14
    starts = ends + segments * 2 + 2
    deltas = starts + segments * 2
    ranges = deltas + segments * 2
    for index in range(segments):
        end = struct.unpack_from(">H", _TTF_BYTES, ends + index * 2)[0]
        start = struct.unpack_from(">H", _TTF_BYTES, starts + index * 2)[0]
        delta = struct.unpack_from(">h", _TTF_BYTES, deltas + index * 2)[0]
        delta_range = struct.unpack_from(">H", _TTF_BYTES, ranges + index * 2)[0]
        if start == 0xFFFF:
            continue
        for code in range(start, end + 1):
            if delta_range == 0:
                gid = (code + delta) & 0xFFFF
            else:
                address = ranges + index * 2 + delta_range + (code - start) * 2
                gid = struct.unpack_from(">H", _TTF_BYTES, address)[0]
                if gid:
                    gid = (gid + delta) & 0xFFFF
            if gid:
                _TTF_CMAP[code] = gid
    head = _ttf_offset(_TTF_BYTES, b"head")
    hhea = _ttf_offset(_TTF_BYTES, b"hhea")
    hmtx = _ttf_offset(_TTF_BYTES, b"hmtx")
    assert head is not None and hhea is not None and hmtx is not None
    _TTF_UNITS = struct.unpack_from(">H", _TTF_BYTES, head + 18)[0]
    metrics = struct.unpack_from(">H", _TTF_BYTES, hhea + 34)[0]
    for code, gid in _TTF_CMAP.items():
        index = min(gid, metrics - 1)
        _TTF_ADVANCES[code] = struct.unpack_from(
            ">H", _TTF_BYTES, hmtx + index * 4
        )[0]

def _wrap_authoring(text: str, width: float, size: float) -> list[str]:
    _load_authoring_font()
    lines: list[str] = []
    current = ""
    current_width = 0.0
    for char in text:
        advance = _TTF_ADVANCES[ord(char)] * size / _TTF_UNITS
        if current and current_width + advance > width:
            lines.append(current)
            current = char.lstrip()
            current_width = advance if current else 0.0
        else:
            current += char
            current_width += advance
    return lines + [current]

def _authoring_pdf(ops: list[tuple[str, float, float, float]]) -> bytes:
    _load_authoring_font()
    writer = PdfWriter()
    used: dict[int, int] = {}
    for text, *_ in ops:
        for char in text:
            gid = _TTF_CMAP.get(ord(char))
            if gid is None:
                raise AssertionError(f"glyph missing: {char!r}")
            used[gid] = ord(char)
    entries = [
        f"<{gid:04x}> <{chr(code).encode('utf-16-be').hex()}>"
        for gid, code in sorted(used.items())
    ]
    cmap_text = (
        "/CIDInit /ProcSet findresource begin\n12 dict begin\nbegincmap\n"
        "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def\n"
        "/CMapName /Adobe-Identity-UCS def\n/CMapType 2 def\n"
        "1 begincodespacerange\n<0000> <FFFF>\nendcodespacerange\n"
        f"{len(entries)} beginbfchar\n" + "\n".join(entries) + "\nendbfchar\n"
        "endcmap\nCMapName currentdict /CMap defineresource pop\nend\nend\n"
    )
    tounicode = DecodedStreamObject()
    tounicode.set_data(cmap_text.encode("ascii"))
    tounicode_ref = writer._add_object(tounicode)
    fontfile = DecodedStreamObject()
    fontfile.set_data(_TTF_BYTES)
    fontfile[NameObject("/Length1")] = NumberObject(len(_TTF_BYTES))
    fontfile_ref = writer._add_object(fontfile)
    descriptor = DictionaryObject({
        NameObject("/Type"): NameObject("/FontDescriptor"),
        NameObject("/FontName"): NameObject("/PadiemNotoSansKR"),
        NameObject("/Flags"): NumberObject(4),
        NameObject("/FontBBox"): ArrayObject([
            NumberObject(0), NumberObject(-200), NumberObject(1000), NumberObject(900)
        ]),
        NameObject("/ItalicAngle"): NumberObject(0),
        NameObject("/Ascent"): NumberObject(900),
        NameObject("/Descent"): NumberObject(-200),
        NameObject("/CapHeight"): NumberObject(700),
        NameObject("/StemV"): NumberObject(80),
        NameObject("/FontFile2"): fontfile_ref,
    })
    cid = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/CIDFontType2"),
        NameObject("/BaseFont"): NameObject("/PadiemNotoSansKR"),
        NameObject("/CIDSystemInfo"): DictionaryObject({
            NameObject("/Registry"): NameObject("/Adobe"),
            NameObject("/Ordering"): NameObject("/Identity"),
            NameObject("/Supplement"): NumberObject(0),
        }),
        NameObject("/FontDescriptor"): writer._add_object(descriptor),
        NameObject("/DW"): NumberObject(1000),
        NameObject("/CIDToGIDMap"): NameObject("/Identity"),
    })
    type0 = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type0"),
        NameObject("/BaseFont"): NameObject("/PadiemNotoSansKR"),
        NameObject("/Encoding"): NameObject("/Identity-H"),
        NameObject("/DescendantFonts"): ArrayObject([writer._add_object(cid)]),
        NameObject("/ToUnicode"): tounicode_ref,
    })
    page = writer.add_blank_page(width=PAGE_WIDTH, height=PAGE_HEIGHT)
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({
            NameObject("/F1"): writer._add_object(type0),
        }),
    })
    chunks = []
    for text, x, y, size in ops:
        gids = "".join(f"{_TTF_CMAP[ord(char)]:04x}" for char in text)
        chunks.append(
            f"BT /F1 {size} Tf 1 0 0 1 {x} {y} Tm <{gids}> Tj ET\n".encode("ascii")
        )
    content = DecodedStreamObject()
    content.set_data(b"".join(chunks))
    page[NameObject("/Contents")] = writer._add_object(content)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()

def _paragraph_page(
    paragraphs: list[str], *, ratio: float = 2.0, extra: float = 0.0,
    title: str = "문서 제목",
) -> bytes:
    ops = [(title, 240.0, 790.0, 16.0)]
    y = 760.0
    for index, paragraph in enumerate(paragraphs):
        for line in _wrap_authoring(paragraph, 440.0, 12.0):
            ops.append((line, 75.0, y, 12.0))
            y -= 12.0 * ratio
        if index + 1 < len(paragraphs):
            y -= extra
    return _authoring_pdf(ops)

def _nonblank(markdown: str) -> list[str]:
    return [
        line for line in markdown.splitlines()
        if line.strip() and not line.startswith("<!--")
    ]

def _joined_paragraph(text: str) -> str:
    return " ".join(" ".join(_wrap_authoring(text, 440.0, 12.0)).split())

_KO_FIRST = (
    "본문 문서 한글 내용 페이지 제목 한글 문서 본문 내용 페이지 제목 한글 문서 "
    "본문 내용 페이지 제목 한글 문서 본문 내용 페이지 제목 한글 문서 본문 내용"
)
_KO_SECOND = (
    "페이지 제목 본문 문서 한글 내용 한글 문서 본문 페이지 제목 문서 내용 한글 본문 "
    "문서 한글 내용 페이지 제목 한글 문서 본문 내용 페이지 제목 한글 문서 본문"
)
_EN_FIRST = (
    "The first paragraph wraps across several lines and keeps the sentence "
    "together while the line fills the box."
)
_EN_SECOND = (
    "The second paragraph starts after the first one and stays separate "
    "from the earlier wrapped lines in this page."
)
_MIX_FIRST = (
    "문서 Alpha beta 2026 페이지 제목 한글 내용 문서 본문 12000 Gamma delta "
    "문서 페이지 제목 한글 내용 본문"
)
_MIX_SECOND = (
    "페이지 Gamma delta 2026 본문 한글 문서 내용 Alpha beta 12000 페이지 제목 "
    "문서 본문 한글"
)

@pytest.mark.parametrize("ratio", [2.0, 2.2, 2.5])
def test_wide_spaced_paragraphs_join_wrapped_lines_and_split_paragraphs(
    ratio: float,
) -> None:
    result = convert(_paragraph_page([_KO_FIRST, _KO_SECOND], ratio=ratio))
    assert len(_wrap_authoring(_KO_FIRST, 440.0, 12.0)) > 1
    assert len(_wrap_authoring(_KO_SECOND, 440.0, 12.0)) > 1
    assert _nonblank(result.markdown) == [
        "문서 제목",
        _joined_paragraph(_KO_FIRST),
        _joined_paragraph(_KO_SECOND),
    ]

def test_wide_spaced_paragraph_extra_gap_keeps_the_same_paragraphs() -> None:
    result = convert(_paragraph_page([_KO_FIRST, _KO_SECOND], ratio=2.0, extra=24.0))
    assert _nonblank(result.markdown) == [
        "문서 제목",
        _joined_paragraph(_KO_FIRST),
        _joined_paragraph(_KO_SECOND),
    ]

@pytest.mark.parametrize(
    "first,second",
    [(_KO_FIRST, _KO_SECOND), (_EN_FIRST, _EN_SECOND), (_MIX_FIRST, _MIX_SECOND)],
)
def test_wide_spaced_paragraphs_join_for_korean_english_and_mixed(
    first: str, second: str,
) -> None:
    result = convert(_paragraph_page([first, second], ratio=2.0))
    assert len(_wrap_authoring(first, 440.0, 12.0)) > 1
    assert len(_wrap_authoring(second, 440.0, 12.0)) > 1
    assert _nonblank(result.markdown) == [
        "문서 제목", _joined_paragraph(first), _joined_paragraph(second)
    ]

def test_short_similar_wide_spaced_lines_split_against_page_width() -> None:
    lines = [
        "본문 문서 한글 내용",
        "문서 본문 한글 내용",
        "한글 문서 본문 내용",
        "페이지 제목 한글 문서",
        "본문 문서 페이지 제목",
        "문서 한글 페이지 제목",
    ]
    ops = [(line, 75.0, 760.0 - index * 30.0, 12.0) for index, line in enumerate(lines)]
    result = convert(_authoring_pdf(ops))
    assert _nonblank(result.markdown) == lines

def test_wide_spaced_numbered_item_joins_continuation_and_splits_items() -> None:
    item_one = (
        "1. 본문 문서 한글 내용 페이지 제목 한글 문서 본문 내용 페이지 제목 "
        "한글 문서 본문 내용 페이지 제목 한글 문서"
    )
    item_two = "2. 페이지 제목 한글 문서 내용"
    ops = []
    y = 760.0
    for item in (item_one, item_two):
        for line in _wrap_authoring(item, 440.0, 12.0):
            ops.append((line, 75.0, y, 12.0))
            y -= 24.0
    wrapped = _wrap_authoring(item_one, 440.0, 12.0)
    assert len(wrapped) == 2
    result = convert(_authoring_pdf(ops))
    assert len(_wrap_authoring(item_two, 440.0, 12.0)) == 1
    assert _nonblank(result.markdown) == [
        " ".join(line.strip() for line in wrapped), item_two
    ]

def test_wide_spaced_two_column_page_keeps_main_reading_order() -> None:
    left = _KO_FIRST + " " + _KO_SECOND + " " + _KO_FIRST
    right = _KO_SECOND + " " + _KO_FIRST + " " + _KO_SECOND
    left_lines = _wrap_authoring(left, 170.0, 12.0)
    right_lines = _wrap_authoring(right, 170.0, 12.0)
    assert len(left_lines) >= 12 and len(right_lines) >= 12
    ops = []
    for column_x, lines in ((54.0, left_lines), (316.0, right_lines)):
        y = 760.0
        for line in lines:
            ops.append((line, column_x, y, 12.0))
            y -= 24.0
    result = convert(_authoring_pdf(ops))
    assert "|" not in result.markdown
    expected = " ".join(
        " ".join(line.strip() for line in lines)
        for lines in (left_lines, right_lines)
    )
    assert _nonblank(result.markdown) == [" ".join(expected.split())]


# ---------------------------------------------------------------------------
# Page provenance
# ---------------------------------------------------------------------------


def test_page_anchors_and_line_ranges_address_the_same_page() -> None:
    result = convert(prose_pdf())
    lines = result.markdown.splitlines()

    assert len(result.pages) == 2
    first, second = result.pages
    assert (first.number, first.start_line) == (1, 1)
    assert lines[first.start_line - 1] == "<!-- padiem:page 1 -->"
    assert lines[first.end_line - 1] == "Payment is due within thirty days of each acceptance notice"
    assert lines[second.start_line - 1] == "<!-- padiem:page 2 -->"
    assert first.native_text_present is True
    assert first.character_count > 0
    assert second.native_text_present is False
    assert second.character_count == 0


def test_conversion_is_deterministic_for_the_same_input() -> None:
    pdf = build_pdf([_table_ops()])
    once = convert(pdf)
    twice = convert(pdf)

    assert once.markdown == twice.markdown
    assert hashlib.sha256(once.markdown.encode("utf-8")).digest() == hashlib.sha256(
        twice.markdown.encode("utf-8")
    ).digest()
    assert once.public_dict() == twice.public_dict()


def test_page_count_is_read_without_converting_a_page() -> None:
    """A caller can refuse on the count alone, before any conversion work.

    The count has to be the one the conversion would report, and a file whose
    count cannot be read has to fail the same way the conversion does, so the
    caller keeps one failure path for damaged and encrypted documents.
    """

    pdf = prose_pdf()
    assert pdf_markdown.read_pdf_page_count(
        name="prose.pdf", media_type="application/pdf", payload=pdf
    ) == convert(pdf).page_count
    with pytest.raises(DocumentNormalizationError):
        pdf_markdown.read_pdf_page_count(
            name="broken.pdf",
            media_type="application/pdf",
            payload=b"%PDF-1.4 not a document at all",
        )


# ---------------------------------------------------------------------------
# Honest refusal and failure states
# ---------------------------------------------------------------------------


def test_a_page_without_a_text_layer_is_marked_not_guessed() -> None:
    result = convert(prose_pdf())
    notice = ConversionNotices().unreadable_page

    assert f"> {notice}" in result.markdown
    assert result.warnings == ("unreadable_page:2",)
    assert result.pages[1].native_text_present is False
    after_anchor = result.markdown.split("<!-- padiem:page 2 -->")[1]
    assert "Contract Summary" not in after_anchor
    assert notice in after_anchor


def test_rotated_content_is_reported_without_trusting_the_rotate_entry() -> None:
    ops = [
        TextOp("Turned heading text", 120, 700, size=16, rotate=90),
        TextOp("Turned body line one", 120, 660, rotate=90),
        TextOp("Turned body line two", 120, 620, rotate=90),
    ]
    result = convert(build_pdf([ops], rotate_entry=0))

    assert result.pages[0].rotated_text is True
    assert "rotated_text_layer:1" in result.warnings


def test_upright_content_is_not_claimed_to_be_rotated() -> None:
    result = convert(build_pdf([_PROSE]))

    assert result.pages[0].rotated_text is False
    assert result.warnings == ()


def test_precise_mode_is_refused_with_a_bounded_reason() -> None:
    with pytest.raises(DocumentNormalizationError) as refused:
        convert(prose_pdf(), mode=CONVERT_MODE_PRECISE)

    assert refused.value.code == PRECISE_MODE_UNAVAILABLE
    assert "OCR" in refused.value.safe_message


def test_unsupported_input_fails_closed_with_a_specific_code() -> None:
    with pytest.raises(DocumentNormalizationError) as empty:
        convert(b"")
    assert empty.value.code == "invalid_binary_payload"

    with pytest.raises(DocumentNormalizationError) as wrong_bytes:
        convert(b"not a pdf at all")
    assert wrong_bytes.value.code == "pdf_magic_mismatch"

    encrypted = PdfWriter()
    encrypted.add_blank_page(width=PAGE_WIDTH, height=PAGE_HEIGHT)
    encrypted.encrypt("secret")
    buffer = BytesIO()
    encrypted.write(buffer)
    with pytest.raises(DocumentNormalizationError) as locked:
        convert(buffer.getvalue())
    assert locked.value.code == "pdf_encrypted"

    with pytest.raises(DocumentNormalizationError) as unknown_mode:
        convert_pdf_to_markdown(
            name="document.pdf",
            media_type="application/pdf",
            payload=prose_pdf(),
            mode="ultra",
        )
    assert unknown_mode.value.code == "invalid_convert_mode"

    with pytest.raises(DocumentNormalizationError) as not_pdf_media:
        convert_pdf_to_markdown(
            name="document.pdf", media_type="text/plain", payload=prose_pdf()
        )
    assert not_pdf_media.value.code == "unsupported_binary_media_type"

    with pytest.raises(DocumentNormalizationError) as mismatched:
        convert_pdf_to_markdown(
            name="document.txt", media_type="application/pdf", payload=prose_pdf()
        )
    assert mismatched.value.code == "media_extension_mismatch"


# ---------------------------------------------------------------------------
# Verification mode: agreement against the text layer, never accuracy
# ---------------------------------------------------------------------------


def test_verify_mode_reports_one_agreement_row_per_page() -> None:
    result = convert(prose_pdf(), mode=CONVERT_MODE_VERIFY)

    assert [row.page for row in result.agreement] == [1, 2]
    assert [row.rotated_text for row in result.agreement] == [False, False]
    assert result.agreement[0].character_coverage == 1.0
    assert result.agreement[0].digit_preservation is None
    assert result.agreement[0].reading_order == 1.0
    # The empty page says why its own numbers mean nothing.
    assert {(row.page, row.kind) for row in result.mismatches} == {
        (2, "no_source_layer")
    }


def test_fast_mode_carries_no_agreement_report() -> None:
    result = convert(prose_pdf())

    assert result.agreement == ()
    assert result.mismatches == ()


def test_digit_fragmentation_and_separator_ambiguity_are_flagged_on_their_page() -> None:
    ops = [
        TextOp("Invoice 1 234 for platform services", 72, 740),
        TextOp("Total 1.234 units shipped", 72, 716),
    ]
    result = convert(build_pdf([ops]), mode=CONVERT_MODE_VERIFY)
    kinds = {(row.page, row.kind) for row in result.mismatches}

    assert kinds == {
        (1, "digit_fragmentation"),
        (1, "separator_ambiguity"),
    }
    # Fragmented is not lost: the tokens survive verbatim into the result.
    assert result.agreement[0].digit_preservation == 1.0
    assert "Invoice 1 234 for platform services" in result.markdown


def test_a_table_row_of_two_digit_columns_is_not_called_a_split_number() -> None:
    # "Server 2 1200" reads as one broken number in the raw layer. It is two
    # cells, so the fragmentation detector must stay silent about it.
    result = convert(build_pdf([_table_ops()]), mode=CONVERT_MODE_VERIFY)

    assert result.mismatches == ()
    assert "| Server | 2 | 1200 |" in result.markdown


def test_agreement_drops_the_syntax_this_module_adds_and_keeps_the_text() -> None:
    ops = [
        TextOp("Summary", 72, 780, size=20),
        TextOp("Delivered on 2026-10-23 for 45 units", 72, 740),
    ]
    result = convert(build_pdf([ops]), mode=CONVERT_MODE_VERIFY)

    assert result.agreement[0].character_coverage == 1.0
    assert result.agreement[0].reading_order == 1.0
    assert result.agreement[0].digit_preservation == 1.0


def test_a_number_lost_between_layer_and_result_breaks_preservation() -> None:
    source = "Total 1200 units and 350 extras"

    assert _digit_preservation(source, source) == 1.0
    assert _digit_preservation(source, "Total units and extras") == 0.0
    assert _digit_preservation("no digits here", "none") is None


def test_syllable_spacing_loss_is_detected_on_the_page_that_carries_it() -> None:
    source = "계약 기간 12 개월 이며 대금 지급은 30 일 이내"
    glued = source.replace(" ", "")

    assert {row.kind for row in _layer_mismatches(1, glued, glued, False)} == set()
    flagged = _layer_mismatches(1, source, glued, False)
    assert "syllable_spacing_loss" in {row.kind for row in flagged}


def test_agreement_numbers_are_never_labelled_accuracy() -> None:
    public = convert(prose_pdf(), mode=CONVERT_MODE_VERIFY).public_dict()

    assert "accuracy" not in json.dumps(public)
    assert "never presented as accuracy" in ENGINE_SOURCE


# ---------------------------------------------------------------------------
# Reuse, never reinvent (owner: no invented token/page/file ceilings)
# ---------------------------------------------------------------------------


def test_conversion_reuses_core_bounds_and_invents_no_ceiling() -> None:
    assert re.findall(r"^MAX_[A-Z0-9_]+ = ", ENGINE_SOURCE, re.MULTILINE) == []
    assert pdf_markdown.MAX_PDF_PAGES is _CORE_MAX_PDF_PAGES
    assert (
        pdf_markdown.MAX_PDF_PAGE_TEXT_CHARS
        is _CORE_MAX_PDF_PAGE_TEXT_CHARS
    )
    # #5734 stage 2: the shared numbers remain shared, and neither one refuses
    # a document any more. Length past the old ceiling converts like any other.
    convert(blank_pdf(_CORE_MAX_PDF_PAGES + 1))


def test_conversion_opens_only_the_canonical_reader_and_calls_no_provider() -> None:
    code = re.sub(r'""".*?"""', "", ENGINE_SOURCE, flags=re.DOTALL)

    assert "PdfReader" not in code
    assert "pypdf" not in code
    assert "_open_pdf_reader(source" in code
    for forbidden in ("httpx", "requests", "openai", "subprocess", "multiprocessing", "pdfplumber", "pdfium"):
        assert forbidden not in code.lower()


@pytest.mark.skipif(
    not Path(__file__).resolve().parents[3].joinpath(
        "docs/commercial/business-35-ai-media-education-dx/customer-package/Business35_Master_Proposal_10p.pdf"
    ).exists(),
    reason="Customer package PDF is not in this checkout.",
)
def test_ppt_export_pdf_with_broken_xref_converts_all_ten_pages() -> None:
    source = Path(__file__).resolve().parents[3].joinpath(
        "docs/commercial/business-35-ai-media-education-dx/customer-package/Business35_Master_Proposal_10p.pdf"
    )
    with pytest.raises(DocumentNormalizationError) as excinfo:
        from padiem_ai_core.document_normalization import _open_pdf_reader

        _open_pdf_reader(source.read_bytes())
    assert getattr(excinfo.value, "code", None) == "pdf_invalid"
    result = convert(source.read_bytes())
    assert result.page_count == 10
    assert len(result.markdown) > 0


# --- #5568 field follow-up: two-column reading order -------------------------

TWO_COL_TITLE = "A Full Width Title"
TWO_COL_CAPTION = "A caption line that spans the whole page width"
LEFT_ROWS = [f"left row {i:02d} of the first column" for i in range(1, 11)]
RIGHT_ROWS = [f"right row {i:02d} of the second column" for i in range(1, 11)]


def two_column_pdf() -> bytes:
    """Left and right column rows share one baseline, like real two-column PDFs.

    Each column carries three paragraphs (a wider gap between them), so the
    fixture mirrors the whitespace a real column layout uses.
    """
    ops = [
        TextOp(TWO_COL_TITLE, 180, 800, size=14),
        TextOp(TWO_COL_CAPTION, 54, 760),
    ]
    for i, (left, right) in enumerate(zip(LEFT_ROWS, RIGHT_ROWS)):
        gap = 24 if i in (4, 8) else 12
        baseline = 700 - i * 12 - (24 if i > 7 else 12 if i > 3 else 0)
        ops.append(TextOp(left, 54, baseline))
        ops.append(TextOp(right, 316, baseline))
    return build_pdf([ops])


def test_two_column_rows_are_read_column_by_column() -> None:
    md = convert(two_column_pdf()).markdown
    for row in LEFT_ROWS + RIGHT_ROWS:
        assert row in md
    # The left column's rows all come before the right column's first row.
    assert max(md.index(row) for row in LEFT_ROWS) < min(
        md.index(row) for row in RIGHT_ROWS
    )
    # The full-width caption stays above the body it precedes.
    assert md.index(TWO_COL_CAPTION) < md.index(LEFT_ROWS[0])
    # Reading order is the invariant: every row appears exactly once, the
    # left column's rows before the right column's, and a line that continues
    # from the left column's end into the right column's start keeps that
    # order inside the line. No row ever jumps ahead of an earlier one.
    sequence: list[str] = []
    for line in md.splitlines():
        present = [row for row in LEFT_ROWS + RIGHT_ROWS if row in line]
        positions = [line.index(row) for row in present]
        assert positions == sorted(positions), line
        sequence.extend(present)
    assert sequence == LEFT_ROWS + RIGHT_ROWS, sequence
    # Shared-baseline column rows must never be re-emitted as a fake table.
    assert "|" not in md


#: The conversion output is pinned to one reader version: pypdf emits different
#: Markdown across reader versions for the same page, so a hash that moves is
#: first a question about the installed reader, not about the conversion.
#: #7424: the guard moved 6.19.0 -> 6.21.4 after the pinned hash verified
#: byte-identical under the new reader (the whole core suite passed).
#: 7.2.0 moved the guard again; the pinned hash verified byte-identical under it.
EXPECTED_PYPDF_VERSION = "7.2.0"


def _require_pinned_pypdf() -> None:
    installed = getattr(pypdf, "__version__", "unknown")
    assert installed == EXPECTED_PYPDF_VERSION, (
        f"설치된 pypdf 버전이 기대와 다릅니다: {installed} (기대 {EXPECTED_PYPDF_VERSION}). "
        "The output hash below is pinned to this one reader version; align the "
        "installed pypdf before reading the hash as a conversion change."
    )


#: #7955: the pin moved once, deliberately. The previous value recorded this
#: document's prose as 38..53 column tables of mostly empty cells. Reading a
#: column-aligned block as a grid now requires the rows to share their columns,
#: so those paragraphs are prose again and the real bullet lists are lists.
#: The value below is the observed output of that repair, not a new contract.
EXPECTED_ONE_COLUMN_SHA256 = (
    "729a456a68ac3666030b3a508fa691cbca0adcc37a84911f1c06d7710d451f66"
)


def test_one_column_customer_pdf_output_is_invariant() -> None:
    """The two-column plan must leave one-column documents byte-identical."""
    _require_pinned_pypdf()
    source = Path(__file__).resolve().parents[3].joinpath(
        "docs/commercial/business-35-ai-media-education-dx/customer-package/Business35_Master_Proposal_10p.pdf"
    )
    if not source.exists():
        pytest.skip("Customer package PDF is not in this checkout.")
    result = convert(source.read_bytes())
    assert result.page_count == 10
    assert (
        hashlib.sha256(result.markdown.encode("utf-8")).hexdigest()
        == EXPECTED_ONE_COLUMN_SHA256
    )
    # 9쪽 가격 표(24칸) 2줄은 실제 표인지 아직 미확정. 가짜 표가 되살아나면(되돌린 코드 76줄) 이 단언이 잡는다.
    mostly_empty_rows = 0
    for line in result.markdown.split("\n"):
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        if cells and sum(1 for cell in cells if not cell) * 2 > len(cells):
            mostly_empty_rows += 1
    assert mostly_empty_rows <= 2, mostly_empty_rows

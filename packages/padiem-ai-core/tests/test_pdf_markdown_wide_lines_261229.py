"""Wide line-spacing PDF to Markdown regressions."""

from __future__ import annotations

import struct
from io import BytesIO
from pathlib import Path

import pytest

pypdf = pytest.importorskip("pypdf")
from pypdf import PdfWriter
from pypdf.generic import (
    ArrayObject, DecodedStreamObject, DictionaryObject, NameObject, NumberObject
)

from padiem_ai_core.pdf_markdown import convert_pdf_to_markdown

PAGE_WIDTH = 595.0
PAGE_HEIGHT = 842.0

def convert(pdf: bytes):
    return convert_pdf_to_markdown(
        name="document.pdf", media_type="application/pdf", payload=pdf
    )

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

def _text_width(text: str, size: float) -> float:
    _load_authoring_font()
    return sum(_TTF_ADVANCES[ord(char)] for char in text) * size / _TTF_UNITS

def _wrap_authoring(
    text: str, width: float, size: float, *, word: bool = False,
    first_indent: float = 0.0,
) -> list[str]:
    tokens = text.split(" ") if word else list(text)
    lines: list[str] = []
    current = ""
    for token in tokens:
        if word:
            candidate = f"{current} {token}" if current else token
        else:
            candidate = current + token
        limit = width - (first_indent if not lines else 0.0)
        if current and _text_width(candidate, size) > limit:
            lines.append(current)
            current = token if word else token.lstrip()
        else:
            current = candidate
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
    left: float = 75.0, right: float = 80.0, first_indent: float = 0.0,
    word: bool = False, title: str = "문서 제목",
) -> bytes:
    width = PAGE_WIDTH - left - right
    ops = [(title, 240.0, 790.0, 16.0)]
    y = 760.0
    for index, paragraph in enumerate(paragraphs):
        lines = _wrap_authoring(
            paragraph, width, 12.0, word=word, first_indent=first_indent
        )
        for line_index, line in enumerate(lines):
            x = left + (first_indent if line_index == 0 else 0.0)
            ops.append((line, x, y, 12.0))
            y -= 12.0 * ratio
        if index + 1 < len(paragraphs):
            y -= extra
    return _authoring_pdf(ops)

def _nonblank(markdown: str) -> list[str]:
    return [
        line for line in markdown.splitlines()
        if line.strip() and not line.startswith("<!--")
    ]

def _joined_paragraph(
    text: str, *, word: bool = False, left: float = 75.0, right: float = 80.0,
    first_indent: float = 0.0,
) -> str:
    lines = _wrap_authoring(
        text, PAGE_WIDTH - left - right, 12.0, word=word,
        first_indent=first_indent,
    )
    return " ".join(" ".join(lines).split())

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
        (text, 72.0, 760.0 - index * 30.0, 11.0)
        for index, text in enumerate(lines)
    ]
    result = convert(_authoring_pdf(ops))
    assert _nonblank(result.markdown) == lines
    assert "|" not in result.markdown

def test_double_spaced_lines_stay_separate() -> None:
    lines = ["First line", "Second line", "Third line"]
    ops = [
        (text, 72.0, 760.0 - index * 22.0, 11.0)
        for index, text in enumerate(lines)
    ]
    result = convert(_authoring_pdf(ops))
    assert _nonblank(result.markdown) == lines

def test_normal_leading_lines_still_join_as_a_paragraph() -> None:
    lines = ["First wrapped", "second wrapped", "third wrapped"]
    ops = [
        (text, 72.0, 760.0 - index * 18.0, 11.0)
        for index, text in enumerate(lines)
    ]
    result = convert(_authoring_pdf(ops))
    assert "First wrapped second wrapped third wrapped" in result.markdown

def test_wide_line_spacing_reads_the_font_size_from_the_font_operator() -> None:
    lines = [
        "Item   Asset   Place   Amount",
        "1   Deposit   Bank   3,000,000",
        "2   Car   Home   5,000,000",
    ]
    ops = [
        (text, 72.0, 760.0 - index * 30.0, 11.0)
        for index, text in enumerate(lines)
    ]
    result = convert(_authoring_pdf(ops))
    assert _nonblank(result.markdown) == lines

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

@pytest.mark.parametrize(
    "first,second",
    [(_KO_FIRST, _KO_SECOND), (_EN_FIRST, _EN_SECOND), (_MIX_FIRST, _MIX_SECOND)],
)
def test_word_wrapped_wide_paragraphs_join_and_split(
    first: str, second: str,
) -> None:
    result = convert(_paragraph_page([first, second], ratio=2.0, word=True))
    assert len(_wrap_authoring(first, 440.0, 12.0, word=True)) > 1
    assert len(_wrap_authoring(second, 440.0, 12.0, word=True)) > 1
    assert _nonblank(result.markdown) == [
        "문서 제목",
        _joined_paragraph(first, word=True),
        _joined_paragraph(second, word=True),
    ]

@pytest.mark.parametrize("ratio", [2.0, 2.2, 2.5])
def test_wide_right_margin_wide_paragraphs_join_and_split(ratio: float) -> None:
    result = convert(
        _paragraph_page(
            [_KO_FIRST, _KO_SECOND], ratio=ratio, left=60.0, right=120.0
        )
    )
    assert _nonblank(result.markdown) == [
        "문서 제목",
        _joined_paragraph(_KO_FIRST, left=60.0, right=120.0),
        _joined_paragraph(_KO_SECOND, left=60.0, right=120.0),
    ]

def test_first_line_indent_wide_paragraphs_join_and_split() -> None:
    result = convert(
        _paragraph_page(
            [_KO_FIRST, _KO_SECOND], ratio=2.0, first_indent=24.0, word=True
        )
    )
    assert _nonblank(result.markdown) == [
        "문서 제목",
        _joined_paragraph(_KO_FIRST, word=True, first_indent=24.0),
        _joined_paragraph(_KO_SECOND, word=True, first_indent=24.0),
    ]

def test_short_wide_spaced_items_stay_separate() -> None:
    lines = [
        "이름: 본문 문서",
        "내용: 한글 페이지",
        "제목: 문서 한글",
        "본문: 페이지 내용",
        "문서: 한글 제목",
    ]
    ops = [
        (line, 75.0, 760.0 - index * 26.4, 12.0)
        for index, line in enumerate(lines)
    ]
    result = convert(_authoring_pdf(ops))
    assert _nonblank(result.markdown) == lines

def test_wide_spaced_long_items_end_separately() -> None:
    lines = [
        "본문 문서 한글 내용 페이지 제목 한글 문서 본문",
        "페이지 제목 본문 문서 한글 내용 한글 문서 본문 페이지",
        "제목 한글 문서 본문 내용 페이지 제목 한글 문서",
    ]
    ops = [
        (line, 75.0, 760.0 - index * 26.4, 12.0)
        for index, line in enumerate(lines)
    ]
    result = convert(_authoring_pdf(ops))
    assert _nonblank(result.markdown) == lines

def test_short_fragment_before_columnar_row_keeps_previous_join() -> None:
    ops = [
        ("second", 60.0, 760.0, 9.0),
        ("beta", 60.0, 730.0, 9.0),
        ("3", 181.0, 730.0, 9.0),
        ("90", 302.0, 730.0, 9.0),
        ("three", 422.0, 730.0, 9.0),
    ]
    result = convert(_authoring_pdf(ops))
    assert _nonblank(result.markdown) == ["second beta 3 90 three"]

def test_columnar_line_after_list_does_not_join_list_item() -> None:
    ops = [
        ("- first", 60, 760, 9),
        ("beta", 60, 730, 9),
        ("3", 181, 730, 9),
        ("90", 302, 730, 9),
        ("three", 422, 730, 9),
    ]
    result = convert(_authoring_pdf(ops))
    assert _nonblank(result.markdown) == ["- first", "beta 3 90 three"]

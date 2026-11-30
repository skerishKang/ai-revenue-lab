"""Stream an approved document to the fixed, verified PC parser EXE.

The caller already checked the owner-approved root and every ReparsePoint. Only
the fixed SYSTEM-installed parser is invoked; Python is never a fallback. The
PADIEM-PC-DOC/2 frame carries raw source bytes on stdin and keeps the existing
PDF/XLSX selectors and DOCX/HWPX UTF-16 cursor contract.
"""
from __future__ import annotations

import re

from .claw_pc_parser_exe import pc_parser_lines

PC_DOCUMENT_RESPONSE_MAX_BYTES = 256 * 1024  # tier-limit-keep: 3 one parser reply frame
PC_PDF_MAX_PAGES = 10
PC_XLSX_MAX_CELLS = 2000
_RANGE = re.compile(r"([A-Z]{1,3})([1-9][0-9]{0,6}):([A-Z]{1,3})([1-9][0-9]{0,6})\Z")


def valid_xlsx_range(cell_range: str) -> bool:
    if not isinstance(cell_range, str):
        return False
    match = _RANGE.fullmatch(cell_range)
    if match is None:
        return False
    a, first, b, last = match.groups()

    def col_index(value: str) -> int:
        index = 0
        for char in value:
            index = index * 26 + ord(char) - 64
        return index

    x, y = col_index(a), col_index(b)
    r, s = int(first), int(last)
    return (1 <= x <= y <= 16384 and 1 <= r <= s <= 1048576
            and (y - x + 1) * (s - r + 1) <= PC_XLSX_MAX_CELLS)


def pc_document_lines(*, name: str, page: int | None = None,
                      page_count: int | None = None,
                      sheet: str | None = None, cell_range: str | None = None,
                      source_max_bytes: int | None) -> list[str]:
    pdf = page is not None or page_count is not None
    xlsx = sheet is not None or cell_range is not None
    if pdf == xlsx:
        raise ValueError("select one exact PDF or XLSX range")
    if pdf:
        if (not name.lower().endswith(".pdf") or type(page) is not int
                or not 1 <= page <= (1 << 40) or type(page_count) is not int
                or not 1 <= page_count <= PC_PDF_MAX_PAGES):
            raise ValueError("invalid PDF page range")
        header = {"mode": "select", "name": name, "media_type": "application/pdf",
                  "page": page, "page_count": page_count}
    else:
        if (not name.lower().endswith(".xlsx") or not isinstance(sheet, str)
                or not 0 < len(sheet) <= 128 or any(ord(c) < 32 for c in sheet)
                or not valid_xlsx_range(cell_range)):
            raise ValueError("invalid XLSX sheet or rectangle")
        header = {
            "mode": "select", "name": name,
            "media_type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "sheet": sheet, "range": cell_range,
        }
    return [
        *pc_parser_lines(header, source_max_bytes=source_max_bytes),
        "$parserReply[0]",
    ]


def pc_office_text_lines(*, name: str, media_type: str,
                         source_max_bytes: int | None) -> list[str]:
    header = {"mode": "extract", "name": name, "media_type": media_type}
    return [
        *pc_parser_lines(header, source_max_bytes=source_max_bytes),
        "$parserReply[0]",
    ]

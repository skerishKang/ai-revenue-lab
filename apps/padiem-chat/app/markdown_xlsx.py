"""Turn markdown tables from an answer into one .xlsx workbook of bytes.

This module has no screen or route dependency: the PC write path uses it today
and a future "download this answer's table as Excel" button can call the same
function. Each markdown table becomes one sheet, in the order it appears.
Values are written exactly as received: no totals are added, numeric-only cells
become numbers, and text that starts with a formula character stays text.
"""
from __future__ import annotations

import re
from io import BytesIO


class MarkdownTableError(ValueError):
    """A markdown table refusal with a closed code and a readable reason."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


_DELIMITER_CELL = re.compile(r"^:?-{3,}:?$")
_SHORT_DELIMITER_CELL = re.compile(r"^:?-+:?$")
_NUMBER_CELL = re.compile(r"^-?(?:(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)$")
_FORMULA_PREFIXES = ("=", "+", "-", "@")


def _split_row(line: str) -> list[str] | None:
    """Split one pipe table row, keeping a backslash-pipe and other backslashes."""
    text = line.strip()
    if "|" not in text:
        return None
    if text.startswith("|"):
        text = text[1:]
    if text.endswith("|") and not text.endswith("\\|"):
        text = text[:-1]  # tier-limit-keep: 2 table text parsing, not a usage limit
    cells: list[str] = []
    current: list[str] = []
    index = 0
    while index < len(text):
        char = text[index]
        if char == "\\" and index + 1 < len(text) and text[index + 1] == "|":  # tier-limit-keep: 2 table text parsing, not a usage limit
            current.append("|")
            index += 2
        elif char == "|":
            cells.append("".join(current).strip())
            current = []
            index += 1
        else:
            current.append(char)
            index += 1
    cells.append("".join(current).strip())
    return cells


def _is_delimiter_row(cells: list[str]) -> bool:
    return bool(cells) and all(_DELIMITER_CELL.fullmatch(cell) for cell in cells)


def _looks_like_delimiter_row(cells: list[str]) -> bool:
    return bool(cells) and all(_SHORT_DELIMITER_CELL.fullmatch(cell) for cell in cells)


def _parse_tables(text: str) -> list[tuple[list[str], list[list[str]]]]:
    if not isinstance(text, str):
        raise MarkdownTableError("no_table", "마크다운 표가 없습니다.")
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    tables: list[tuple[list[str], list[list[str]]]] = []
    index = 0
    while index < len(lines):
        header = _split_row(lines[index])
        if header is not None and index + 1 < len(lines):  # tier-limit-keep: 2 table text parsing, not a usage limit
            delimiter = _split_row(lines[index + 1])
            if delimiter is not None and _is_delimiter_row(delimiter):
                if len(delimiter) != len(header) or not header:
                    raise MarkdownTableError(
                        "table_shape_invalid",
                        "표의 머리글과 구분선 칸 수가 같지 않습니다.",
                    )
                rows: list[list[str]] = []
                cursor = index + 2
                while cursor < len(lines) and lines[cursor].strip():
                    row = _split_row(lines[cursor])
                    if row is None:
                        break
                    if len(row) != len(header):
                        raise MarkdownTableError(
                            "table_shape_invalid",
                            "표의 행마다 칸 수가 머리글과 같지 않습니다.",
                        )
                    rows.append(row)
                    cursor += 1
                tables.append((header, rows))
                index = cursor
                continue
            if delimiter is not None and _looks_like_delimiter_row(delimiter):
                raise MarkdownTableError(
                    "table_shape_invalid",
                    "표 구분선이 올바르지 않습니다.",
                )
        index += 1
    if not tables:
        raise MarkdownTableError("no_table", "마크다운 표가 없습니다.")
    return tables


def _cell_value(text: str) -> object:
    """One cell to its stored value, preserving text that only looks numeric."""
    value = text.strip()
    if not value:
        return None
    if _NUMBER_CELL.fullmatch(value):
        digits = value.lstrip("-").split(".", 1)[0].replace(",", "")
        if not (len(digits) > 1 and digits.startswith("0")):  # tier-limit-keep: 2 table text parsing, not a usage limit
            plain = value.replace(",", "")
            return float(plain) if "." in plain else int(plain)
    return value


def _write_cell(sheet, row: int, column: int, text: str) -> None:
    cell = sheet.cell(row=row, column=column)
    value = _cell_value(text)
    cell.value = value
    if isinstance(value, str) and (
        value.startswith(_FORMULA_PREFIXES) or cell.data_type == "f"
    ):
        # Never leave a leading formula character stored as a formula.
        cell.data_type = "s"


def markdown_tables_to_xlsx(text: str) -> bytes:
    """Convert every markdown table in *text* into one sheet of .xlsx bytes.

    Raises ``MarkdownTableError`` when there is no table or a table's shape is
    broken. A single table becomes sheet ``표1``; further tables become
    ``표2``, ``표3``, and so on.
    """
    tables = _parse_tables(text)
    from openpyxl import Workbook

    workbook = Workbook()
    default_sheet = workbook.active
    try:
        for number, (header, rows) in enumerate(tables, start=1):
            sheet = default_sheet if number == 1 else workbook.create_sheet()
            sheet.title = f"표{number}"
            for row_number, row in enumerate([header, *rows], start=1):
                for column_number, cell_text in enumerate(row, start=1):
                    _write_cell(sheet, row_number, column_number, cell_text)
        output = BytesIO()
        workbook.save(output)
        return output.getvalue()
    finally:
        workbook.close()


__all__ = ["MarkdownTableError", "markdown_tables_to_xlsx"]

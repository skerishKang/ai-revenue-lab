"""Validate the metadata-only answer without accepting cell values."""

import re

from .tool_runtime import ToolHandlerError


def project_xlsx_sheet_list(parsed: dict, output: str) -> dict:
    entries = parsed.get("sheets")
    size = parsed.get("size_bytes")
    if (
        set(parsed) != {"ok", "unit", "size_bytes", "sheets"}
        or parsed.get("unit") != "sheets"
        or type(size) is not int or size < 1
        or not isinstance(entries, list) or not entries
        or len(output.encode("utf-8")) > 256 * 1024  # tier-limit-keep: 3 same physical document envelope
    ):
        raise ToolHandlerError("pc_chunk_output_invalid", "Invalid XLSX sheet list")
    names = set()
    for row in entries:
        if (
            not isinstance(row, dict) or set(row) != {"name", "range"}
            or not isinstance(row["name"], str) or not row["name"]
            or any(ord(ch) < 32 for ch in row["name"])
            or row["name"].casefold() in names
            or not isinstance(row["range"], str)
            or (row["range"] != "알 수 없음" and not re.fullmatch(
                r"[A-Z]{1,3}[1-9][0-9]{0,6}(?::[A-Z]{1,3}[1-9][0-9]{0,6})?", row["range"]
            ))
        ):
            raise ToolHandlerError("pc_chunk_output_invalid", "Invalid XLSX sheet metadata")
        names.add(row["name"].casefold())
    text = "\n".join(f'{row["name"]}: {row["range"]}' for row in entries)
    text += "\nsheet 와 range 를 함께 주면 셀을 읽습니다"
    return {
        **parsed, "text": text, "eof": True, "partial": False,
        "truncated": False, "truncation_reason": None, "has_more": False,
        "next_cursor": None, "source_complete": True,
    }
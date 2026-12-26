"""Validate a range result against the selectors of the original PC read."""
from __future__ import annotations

import json
import re
from codecs import BOM_UTF16_LE
from typing import Any

from .pc_action_verification import PC_READ_CHANGED_ANSWER, PC_READ_DENIED_ANSWER
from .pc_document_selectors import (
    PDF_MAX_PAGE_COUNT, XLSX_MAX_CELLS, valid_pdf_selection, valid_xlsx_selection,
)
from .pc_tool_limits import MEMBER_LIMITS, PcToolLimits
from .tool_runtime import ToolHandlerError


# Fixed explanations only: never relay PC stderr, paths or arbitrary text.
_DOCUMENT_ERROR_ANSWERS = {
    "pc_chunk_legacy_python_missing": "설치형 문서 파서가 준비되지 않았고 대체 실행용 Python도 PC에서 찾지 못했습니다.",
    "pc_chunk_legacy_kagent_missing": "설치형 문서 파서가 준비되지 않았고 PC의 대체 Python에 kagent 모듈이 없습니다.",
    "pc_chunk_legacy_core_missing": "PC의 대체 Python에 padiem_ai_core 모듈이 없습니다.",
    "pc_chunk_legacy_parser_module_missing": "PC의 대체 Python에 kagent.pc_document_binary_wire 모듈이 없습니다.",
    "pc_chunk_legacy_pdf_dependency_missing": "PC의 대체 Python에 PDF 읽기용 pypdf 모듈이 없습니다.",
    "pc_chunk_legacy_xlsx_dependency_missing": "PC의 대체 Python에 XLSX 읽기용 openpyxl 모듈이 없습니다.",
    "pc_chunk_legacy_python_probe_failed": "PC의 대체 Python에서 문서 파서 구성요소를 확인하지 못했습니다.",
    "pc_chunk_legacy_parser_execution_failed": "PC의 대체 Python 문서 파서 실행에 실패했습니다.",
    "pc_chunk_legacy_parser_response_invalid": "PC의 대체 Python 문서 파서가 올바른 읽기 결과를 반환하지 않았습니다.",
    "pc_chunk_access_denied": PC_READ_DENIED_ANSWER,
    "pc_chunk_source_changed": PC_READ_CHANGED_ANSWER,
    "pc_chunk_extractor_unavailable": "문서 파서 또는 필요한 문서 읽기 구성요소가 준비되지 않았습니다.",
    "pc_chunk_parser_unavailable": "PC에 설치형 문서 파서 또는 필요한 설치 기록이 없습니다.",
    "pc_chunk_parser_manifest_invalid": "PC의 문서 파서 설치 기록이 올바르지 않습니다.",
    "pc_chunk_parser_hash_mismatch": "설치된 문서 파서 또는 도우미의 해시가 설치 기록과 일치하지 않습니다.",
    "pc_chunk_parser_version_mismatch": "설치된 문서 파서 또는 도우미의 버전이 설치 기록과 일치하지 않습니다.",
    "pc_chunk_parser_execution_failed": "PC의 설치형 문서 파서를 실행하지 못했습니다.",
    "pc_chunk_parser_timeout": "PC의 설치형 문서 파서가 응답 시간을 초과했습니다.",
}


def pc_document_read_error_answer(code: str) -> str | None:
    return _DOCUMENT_ERROR_ANSWERS.get(code)


#: A byte range answer names the source encoding only when it is UTF-16; a
#: UTF-8 range carries no field. Anything else is not a range this lane read.
_UTF16_ENCODINGS = frozenset({"utf-16-le", "utf-16-be"})
_RANGE_ENCODINGS = frozenset({"utf-8"}) | _UTF16_ENCODINGS


def valid_chunk_selectors(
    selectors: object, *, limits: PcToolLimits = MEMBER_LIMITS,
) -> bool:
    if not isinstance(selectors, dict):
        return False
    if selectors == {"xlsx_list": True} and selectors["xlsx_list"] is True:
        return True
    if set(selectors) == {"page", "page_count"}:
        return valid_pdf_selection(
            selectors["page"], selectors["page_count"], max_page_count=limits.read_pdf_max_pages)
    if set(selectors) == {"sheet", "range"}:
        return valid_xlsx_selection(
            selectors["sheet"], selectors["range"], max_cells=limits.read_xlsx_max_cells)
    if set(selectors) == {"start_line", "line_count"}:
        first, count = selectors["start_line"], selectors["line_count"]
        return type(first) is int and 1 <= first <= (1 << 40) and type(count) is int and 1 <= count <= 1000
    if set(selectors) == {"offset", "length"}:
        offset, length = selectors["offset"], selectors["length"]
        return type(offset) is int and 0 <= offset <= (1 << 40) and type(length) is int and 1 <= length <= 1_000_000
    return False


def pc_chunk_projection(
    output: str, *, offset: int | None = None, length: int | None = None,
    start_line: int | None = None, line_count: int | None = None,
    page: int | None = None, page_count: int | None = None,
    sheet: str | None = None, cell_range: str | None = None,
    limits: PcToolLimits = MEMBER_LIMITS,
    xlsx_list: bool = False,
) -> dict[str, Any]:
    """Bound one range answer to the rows a model may see.

    Byte ranges count the source encoding. UTF-8 can finish a character
    just past the requested end. UTF-16 cuts before a split surrogate pair.
    Extracted document text uses UTF-16 code units for its cursor.
    """
    try:
        parsed = json.loads(output)
    except (TypeError, ValueError) as exc:
        raise ToolHandlerError(
            "pc_chunk_output_invalid", "PC range answer is not valid JSON",
        ) from exc
    if not isinstance(parsed, dict) or parsed.get("ok") is not True:
        if isinstance(parsed, dict) and parsed.get("ok") is False and parsed.get("error") == "pc_share_unavailable":
            # #8037: the share bound closed the range read — the one closed
            # code, never the pc_chunk_<error> spelling of an ordinary refusal.
            raise ToolHandlerError(
                "pc_share_unavailable", "The network share could not be reached",
            )
        code = parsed.get("error") if isinstance(parsed, dict) else None
        bounded = code if isinstance(code, str) and re.fullmatch(
            r"[a-z0-9_]{1,40}", code,
        ) else "read_failed"
        error_code = (
            bounded if bounded in {"encrypted", "ocr_required", "source_limit_exceeded"}
            else "pc_chunk_" + bounded
        )
        raise ToolHandlerError(
            error_code, pc_document_read_error_answer(error_code) or "PC range read failed",
        )
    if xlsx_list is True:
        from .pc_xlsx_sheet_list import project_xlsx_sheet_list
        if any(v is not None for v in (offset, length, start_line, line_count, page, page_count, sheet, cell_range)):
            raise ToolHandlerError("pc_chunk_output_invalid", "Mixed XLSX metadata selectors")
        return project_xlsx_sheet_list(parsed, output)
    unit = parsed.get("unit")
    size = parsed.get("size_bytes")
    if page is not None or page_count is not None or sheet is not None or cell_range is not None:
        is_pdf = page is not None or page_count is not None
        if is_pdf:
            if (not valid_pdf_selection(page, page_count, max_page_count=limits.read_pdf_max_pages)
                    or unit != "pages"):
                raise ToolHandlerError("pc_chunk_output_invalid", "Wrong PDF selection")
            entries, total = parsed.get("pages"), parsed.get("total_pages")
            if (type(total) is not int or total < page or not isinstance(entries, list)
                    # A page remains physically bounded even when the admin
                    # requested a larger total. The next page carries a cursor.
                    or not 1 <= len(entries) <= min(page_count, PDF_MAX_PAGE_COUNT)  # tier-limit-keep: 4 only one 10-page reply; next_cursor
                    or parsed.get("page") != page or parsed.get("page_count") != len(entries)
                    or any(not isinstance(row, dict)
                           or set(row) not in ({"page", "text"},
                                               {"page", "text", "text_missing"})
                           or type(row.get("page")) is not int or row["page"] != page + i
                           or row["page"] > total or not isinstance(row.get("text"), str)
                           or (set(row) == {"page", "text"} and not row["text"].strip())
                           or (set(row) == {"page", "text", "text_missing"}
                               and (row["text"] != "" or row["text_missing"] is not True))
                           for i, row in enumerate(entries))
                    or (len(entries) == min(total - page + 1, page_count)
                        and not any(row["text"].strip() for row in entries))):
                raise ToolHandlerError("pc_chunk_output_invalid", "Untrusted PDF page metadata")
            last = page + len(entries) - 1
            has_more = last < total
            reason = ("response_bytes_limit" if last < min(total, page + min(page_count, PDF_MAX_PAGE_COUNT) - 1)  # tier-limit-keep: 4 per-reply cutoff
                      else "page_count_limit") if has_more else None
            expected_text = "\n\n".join(
                "[page %d]\n%s" % (item["page"], item["text"]) for item in entries)
            expected = {"unit": "pages", "page": page, "page_count": len(entries),
                        "total_pages": total, "pages": entries}
        else:
            if (not valid_xlsx_selection(sheet, cell_range, max_cells=limits.read_xlsx_max_cells)
                    or unit != "cells"):
                raise ToolHandlerError("pc_chunk_output_invalid", "Wrong XLSX selection")
            entries = parsed.get("cells")
            if not isinstance(entries, list) or parsed.get("sheet") != sheet or parsed.get("range") != cell_range:
                raise ToolHandlerError("pc_chunk_output_invalid", "Untrusted XLSX selection metadata")
            from padiem_ai_core.pc_document_selectors import _RANGE
            m = _RANGE.fullmatch(cell_range)
            a, first, b, last_row = m.groups()
            def col_index(txt):
                v = 0
                for char in txt:
                    v = v * 26 + ord(char) - 64
                return v
            width = col_index(b) - col_index(a) + 1
            total_rows = int(last_row) - int(first) + 1
            if (len(entries) < width or len(entries) > XLSX_MAX_CELLS
                    or len(entries) % width != 0
                    or parsed.get("cell_count") != len(entries)):
                raise ToolHandlerError("pc_chunk_output_invalid", "Invalid XLSX row boundary")
            def get_column_letter(column: int) -> str:
                answer = ""
                while column:
                    column, digit = divmod(column - 1, 26)
                    answer = chr(65 + digit) + answer
                return answer
            lines = []
            for i, row in enumerate(entries):
                name = "%s%d" % (get_column_letter(col_index(a) + i % width),
                                 int(first) + i // width)
                if (not isinstance(row, dict)
                        or set(row) not in ({"cell", "value"}, {"cell", "value", "formula"})
                        or row.get("cell") != name or not isinstance(row.get("value"), str)
                        or ("formula" in row and (not isinstance(row["formula"], str)
                                                  or not row["formula"].startswith("=")))):
                    raise ToolHandlerError("pc_chunk_output_invalid", "Invalid XLSX cell record")
                line = "[%s!%s] " % (sheet, name)
                line += (row["formula"] + " => " + (row["value"] or "(no cached value)")
                         if "formula" in row else row["value"])
                lines.append(line)
            expected_text = "\n".join(lines)
            consumed = len(entries) // width
            has_more = consumed < total_rows
            reason = "response_bytes_limit" if has_more else None
            next_row = int(first) + consumed
            expected = {"unit": "cells", "sheet": sheet, "range": cell_range,
                        "cell_count": len(entries), "cells": entries}
        text = parsed.get("text")
        actual_cursor = parsed.get("next_cursor")
        if is_pdf:
            expected_cursor = last + 1 if has_more else None
        else:
            expected_cursor = ("%s%d:%s%s" % (a, next_row, b, last_row)
                               if has_more else None)
        if (type(size) is not int or size < 1
                or not isinstance(text, str) or text != expected_text
                or any(ord(ch) < 32 and ch not in "\n\t" for ch in text)
                or type(parsed.get("has_more")) is not bool or parsed["has_more"] != has_more
                or type(parsed.get("truncated")) is not bool or parsed["truncated"] != has_more
                or parsed.get("truncation_reason") != reason
                or parsed.get("next_cursor") != expected_cursor
                or parsed.get("eof") is not (not has_more)
                or parsed.get("partial") is not False
                or parsed.get("source_complete") is not True
                or len(output.encode("utf-8")) > 256 * 1024):
            raise ToolHandlerError("pc_chunk_output_invalid", "Malformed bounded document selection")
        return {"ok": True, "size_bytes": size, **expected, "text": text,
                "eof": not has_more, "partial": False, "truncated": has_more,
                "truncation_reason": reason, "has_more": has_more,
                "next_cursor": expected_cursor, "source_complete": True}
    if start_line is not None or line_count is not None:
        cursor = parsed.get("next_cursor")
        more = parsed.get("has_more")
        truncated = parsed.get("truncated")
        source_complete = parsed.get("source_complete")
        reason = parsed.get("truncation_reason")
        text = parsed.get("text")
        count = parsed.get("line_count")
        if (type(start_line) is not int or type(line_count) is not int
                or not 1 <= start_line <= (1 << 40) or not 1 <= line_count <= 1000
                or unit != "lines" or type(size) is not int or size < 0
                or type(parsed.get("start_line")) is not int
                or parsed["start_line"] != start_line
                or type(count) is not int or not 0 <= count <= line_count
                or not isinstance(text, str) or any(ord(c) < 32 and c not in "\n\t" for c in text)
                or type(more) is not bool or type(truncated) is not bool
                or type(source_complete) is not bool or source_complete is not True
                or truncated != more or parsed.get("eof") is not (not more)
                or parsed.get("partial") is not False
                or (more and (type(cursor) is not int or cursor != start_line + count
                              or count == 0))
                or (not more and cursor is not None)
                or reason not in (None, "line_count_limit", "response_bytes_limit")
                or (more and reason is None) or (not more and reason is not None)
                or (count > 0 and len(text.split("\n")) != count
                    and not (count == 1 and text == ""))
                or len(output.encode("utf-8")) > 256 * 1024):
            raise ToolHandlerError("pc_chunk_output_invalid", "Invalid bounded line page")
        return {"ok": True, "unit": "lines", "size_bytes": size,
                "start_line": start_line, "line_count": count, "text": text,
                "eof": not more, "partial": False,
                "truncated": truncated, "truncation_reason": reason,
                "has_more": more, "next_cursor": cursor, "source_complete": True}
    start = parsed.get("offset")
    next_offset = parsed.get("next_offset")
    eof = parsed.get("eof")
    text = parsed.get("text")
    partial = parsed.get("partial")
    text_chars = parsed.get("text_chars")
    encoding = parsed.get("encoding")
    # A byte range is the file's own bytes, so a carriage return (the first half of a Windows line end) is text
    # there; any other control character still means the answer is not text. Other units keep the old rule.
    text_controls = "\n\r\t" if unit == "bytes" else "\n\t"
    if (
        unit not in ("bytes", "chars")
        or type(size) is not int or size < 0
        or type(start) is not int or start != offset
        or type(next_offset) is not int or next_offset < offset
        or not isinstance(eof, bool)
        or (not eof and next_offset == start)
        or not isinstance(text, str)
        or any(ord(ch) < 32 and ch not in text_controls for ch in text)
        or (partial is not None and not isinstance(partial, bool))
        or (text_chars is not None and (type(text_chars) is not int or text_chars < 0))
        or (encoding is not None
            and (not isinstance(encoding, str) or encoding not in _RANGE_ENCODINGS))
    ):
        raise ToolHandlerError(
            "pc_chunk_output_invalid", "PC range answer shape is invalid",
        )
    if (unit == "bytes" and next_offset > size) or (unit == "chars" and len(text) > length):
        raise ToolHandlerError(
            "pc_chunk_output_invalid", "PC range answer shape is invalid",
        )
    consumed = next_offset - start
    try:
        if unit == "bytes":
            delivered = len(text.encode(encoding or "utf-8"))
        else:
            delivered = len(text.encode("utf-16-le")) // 2
    except UnicodeEncodeError as exc:
        raise ToolHandlerError(
            "pc_chunk_output_invalid", "PC range answer carries an unpaired surrogate",
        ) from exc
    if unit == "bytes":
        if encoding in _UTF16_ENCODINGS:
            # The reader detects UTF-16 by its BOM. It skips the BOM at file
            # start and reports only the text bytes in length_bytes.
            code_unit_bytes = len(BOM_UTF16_LE)
            payload_start = max(start, code_unit_bytes)
            contiguous = start % code_unit_bytes == 0 and next_offset == payload_start + delivered
            exceeds_request = delivered > length
            expected_declared = delivered
        else:
            # UTF-8 may finish one sequence past the end of the request, or
            # skip leading continuation bytes (or a BOM) at the start.
            exceeds_request = len(text.encode("utf-8")) > length + 3
            contiguous = delivered <= consumed <= delivered + 3
            expected_declared = consumed
        declared = parsed.get("length_bytes", expected_declared)
        if exceeds_request or type(declared) is not int or declared != expected_declared:
            raise ToolHandlerError(
                "pc_chunk_output_invalid", "PC range answer shape is invalid",
            )
    else:
        contiguous = consumed == delivered
    if not contiguous:
        raise ToolHandlerError(
            "pc_chunk_output_invalid", "PC range answer skips or repeats its own range",
        )
    source_end = size if unit == "bytes" else text_chars
    if eof and source_end is not None and next_offset != source_end:
        raise ToolHandlerError(
            "pc_chunk_output_invalid", "PC range answer ends before the source",
        )
    projection = {
        "ok": True, "unit": unit, "size_bytes": size,
        "offset": start, "next_offset": next_offset, "eof": eof, "text": text,
    }
    if encoding is not None:
        projection["encoding"] = encoding
    if partial is not None:
        projection["partial"] = partial
    if text_chars is not None:
        projection["text_chars"] = text_chars
    # #8953 3a: retain the byte/character legacy cursor, and also expose one
    # closed, consistent continuation contract across all bounded reads.
    projection.update({
        "truncated": not eof,
        "truncation_reason": ("source_prefix_limit" if partial else "range_limit")
                             if not eof else None,
        "has_more": not eof,
        "next_cursor": next_offset if not eof else None,
        "source_complete": partial is not True,
    })
    return projection

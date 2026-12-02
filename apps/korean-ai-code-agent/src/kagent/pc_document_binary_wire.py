"""Path-free binary stdin for the PC document parser.

Wire: fixed magic, 4-byte network-order JSON header length (<=4096), strict
header, followed by raw source bytes until EOF. No Base64 or host file paths.
The legacy supervisor uses v1. V2 spools exactly the declared size to disk.
"""
from __future__ import annotations

from io import BytesIO
import json
import re
import struct
import sys
from tempfile import TemporaryFile

from padiem_ai_core.document_normalization import (
    DocumentNormalizationError, extract_binary_document,
)
from .document_selection_child import (
    MAX_SELECTION_SOURCE_BYTES, MAX_SELECTION_REPORT_BYTES, select_document, select_document_stream,
)

MAGIC = b"PADIEM-PC-DOC/1\n"
STREAM_MAGIC = b"PADIEM-PC-DOC/2\n"
STREAM_BLOCK_BYTES = 1024 * 1024  # tier-limit-keep: 4 one temporary-file spool chunk, not a whole-source limit
MAX_EXTRACT_LENGTH = 1_000_000  # tier-limit-keep: 3 one extract chunk on the PC child wire; the caller continues with the offset
MAX_EXTRACT_REPORT_BYTES = 6 * MAX_EXTRACT_LENGTH + 4096  # tier-limit-keep: 3 the report envelope of one extract chunk
MAX_HEADER_BYTES = 4096
MAX_WIRE_BYTES = len(MAGIC) + 4 + MAX_HEADER_BYTES + MAX_SELECTION_SOURCE_BYTES
_MEDIA = {
    ".pdf": "application/pdf",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".hwpx": "application/hwp+zip",
}
_CODE = re.compile(r"[a-z][a-z0-9_]{0,39}\Z")


def refuse(reason: str) -> dict:
    return {"ok": False, "error": reason if _CODE.fullmatch(reason) else "parse_failed"}


def wire_bytes(result: dict) -> bytes:
    try:
        out = json.dumps(result, ensure_ascii=False, separators=(",", ":"),
                         allow_nan=False).encode("utf-8")
    except (ValueError, TypeError, UnicodeError):
        out = b'{"ok":false,"error":"parse_failed"}'
    limit = MAX_EXTRACT_REPORT_BYTES if result.get("unit") == "chars" else MAX_SELECTION_REPORT_BYTES
    if len(out) > limit:
        return b'{"ok":false,"error":"response_bytes_limit"}'
    return out


def _exact(stream, count: int) -> bytes | None:
    parts = bytearray()
    while len(parts) < count:
        part = stream.read(count - len(parts))
        if not part:
            return None
        parts.extend(part)
    return bytes(parts)


def _header(stream) -> tuple[dict | None, str | None]:
    magic = _exact(stream, len(MAGIC))
    if magic not in (MAGIC, STREAM_MAGIC):
        return None, "range_invalid"
    prefix = _exact(stream, 4)
    if prefix is None:
        return None, "range_invalid"
    length = struct.unpack("!I", prefix)[0]
    if not 0 < length <= MAX_HEADER_BYTES:
        return None, "range_invalid"
    body = _exact(stream, length)
    if body is None:
        return None, "range_invalid"
    try:
        header = json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeError):
        return None, "range_invalid"
    if not isinstance(header, dict):
        return None, "range_invalid"
    mode = header.get("mode")
    if mode not in ("select", "extract", "search"):
        return None, "mode_invalid"
    common = {"mode", "name", "media_type"}
    if magic == STREAM_MAGIC:
        common |= {"size_bytes"}
        size = header.get("size_bytes")
        if type(size) is not int or not 1 <= size <= (1 << 63) - 1:
            return None, "invalid_document"
    extract = common | {"offset", "length"} if magic == STREAM_MAGIC else common
    search = common | {"query"} if magic == STREAM_MAGIC else set()
    pdf = common | {"page", "page_count"}
    xlsx = common | {"sheet", "range"}
    if magic == STREAM_MAGIC and mode == "select" and header.get("unbounded") is True:
        # Only Chat may generate this flag after checking the owner grade.
        # Legacy/v1 and a missing/false flag still obey member selectors.
        pdf |= {"unbounded"}
        xlsx |= {"unbounded"}
    if not ((mode == "extract" and set(header) == extract)
            or (mode == "select" and set(header) in (pdf, xlsx))
            or (mode == "search" and set(header) == search)):
        return None, "range_invalid"
    name, media = header["name"], header["media_type"]
    if (not isinstance(name, str) or not 0 < len(name) <= 255
            or any(ord(ch) < 32 or ch in "/\\" for ch in name)
            or not isinstance(media, str)):
        return None, "range_invalid"
    if not any(name.lower().endswith(ext) and media == expected
               for ext, expected in _MEDIA.items()):
        return None, "range_invalid"
    if mode == "select" and not (name.lower().endswith(".pdf")
                                or name.lower().endswith(".xlsx")):
        return None, "range_invalid"
    if mode == "extract" and magic == STREAM_MAGIC:
        offset, length = header["offset"], header["length"]
        if (type(offset) is not int or not 0 <= offset <= (1 << 40)  # tier-limit-keep: 4 seek-address guard, not a Windows limit
                or type(length) is not int or not 1 <= length <= MAX_EXTRACT_LENGTH):
            return None, "range_invalid"
    if mode == "search":
        query = header["query"]
        if (not isinstance(query, str) or not query
                or any(ord(ch) < 32 for ch in query)):
            return None, "range_invalid"
    return header, None


def _source(stream) -> tuple[bytes | None, str | None]:
    source = BytesIO()
    total = 0
    while True:
        chunk = stream.read(min(1024 * 1024, MAX_SELECTION_SOURCE_BYTES + 1 - total))
        if not chunk:
            break
        total += len(chunk)
        if total > MAX_SELECTION_SOURCE_BYTES:
            return None, "source_limit_exceeded"
        source.write(chunk)
    if not total:
        return None, "invalid_document"
    return source.getvalue(), None


def parse_binary(stream) -> dict:
    header, error = _header(stream)
    if error:
        return refuse(error)
    assert header is not None
    if "size_bytes" in header:
        return _parse_stream(stream, header)
    raw, error = _source(stream)
    if error:
        return refuse(error)
    assert header is not None and raw is not None
    mode = header["mode"]
    if mode == "select":
        selection = {key: value for key, value in header.items() if key != "mode"}
        return select_document(selection, payload=raw)
    try:
        document = extract_binary_document(
            name=header["name"], media_type=header["media_type"], payload=raw,
        )
        if not isinstance(document.text, str):
            return refuse("parse_failed")
        return {"ok": True, "text": document.text}
    except DocumentNormalizationError as exc:
        return refuse(exc.code)
    except (MemoryError, RecursionError):
        return refuse("source_limit_exceeded")
    except BaseException:
        return refuse("parse_failed")


def _office_page(text: str, *, size: int, offset: int, length: int) -> dict:
    # The original Office cursors count UTF-16 code units, as PowerShell does.
    # Keep that unit and never break a surrogate pair at a page boundary.
    index = start = stop = 0
    end = offset + length
    for pos, char in enumerate(text):
        if index == offset:
            start = pos
        char_end = index + (2 if ord(char) > 0xffff else 1)
        if index < offset < char_end:
            return {"ok": False, "error": "offset_not_character_boundary", "size_bytes": size}
        if index < end:
            stop = pos + 1
        index = char_end
    if offset > index:
        return {"ok": False, "error": "offset_out_of_range", "size_bytes": size, "text_chars": index}
    if offset == index:
        start = stop = len(text)
    answer = text[start:stop]
    used = len(answer.encode("utf-16-le")) // 2
    next_offset = offset + used
    return {
        "ok": True, "unit": "chars", "size_bytes": size, "text_chars": index,
        "offset": offset, "length_chars": used, "next_offset": next_offset,
        "eof": next_offset == index, "partial": False, "text": answer,
    }


def _search_text(text: str, query: str) -> dict:
    match = re.search(re.escape(query), text, re.IGNORECASE)
    if match is None:
        return {"ok": True, "snippet": None}
    start = max(0, match.start() - 40)
    return {"ok": True, "snippet": text[start:start + 200].strip()}  # tier-limit-keep: 3 existing snippet frame


def _parse_stream(stream, header: dict) -> dict:
    size = header["size_bytes"]
    with TemporaryFile("w+b") as source:
        remaining = size
        while remaining:
            block = stream.read(min(remaining, STREAM_BLOCK_BYTES))
            if not block:
                return refuse("source_changed")
            source.write(block)
            remaining -= len(block)
        if stream.read(1):
            return refuse("source_changed")
        source.seek(0)
        if header["mode"] == "select":
            selector = {k: v for k, v in header.items()
                        if k not in ("mode", "size_bytes", "unbounded")}
            return select_document_stream(
                selector, source, allow_large_selection=header.get("unbounded") is True)
        try:
            document = extract_binary_document(
                name=header["name"], media_type=header["media_type"],
                payload=source, ooxml_member_max_bytes=None,
            )
        except DocumentNormalizationError as exc:
            code = ("extractor_unavailable" if header["mode"] == "search"
                    and exc.code == "document_dependency_unavailable" else exc.code)
            result = refuse(code)
            return result if header["mode"] == "search" else {**result, "size_bytes": size}
        except (MemoryError, RecursionError):
            return refuse("source_limit_exceeded")
        if header["mode"] == "search":
            return _search_text(document.text, header["query"])
        return _office_page(document.text, size=size, offset=header["offset"], length=header["length"])


def worker_main() -> int:
    try:
        result = parse_binary(sys.stdin.buffer)
        sys.stdout.buffer.write(wire_bytes(result) + b"\n")
        sys.stdout.buffer.flush()
    except BaseException:
        try:
            sys.stdout.buffer.write(wire_bytes(refuse("parse_failed")) + b"\n")
        except (OSError, ValueError):
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(worker_main())

"""#8953 3c: path-free binary stdin contract for the bundled PC document parser.

Wire: fixed magic, 4-byte network-order JSON header length (<=4096), strict
header, followed by raw source bytes until EOF. No Base64 or host file paths.
This is a worker only: the console supervisor owns its process-tree deadline.
"""
from __future__ import annotations

from io import BytesIO
import json
import re
import struct
import sys

from padiem_ai_core.document_normalization import (
    DocumentNormalizationError, extract_binary_document,
)
from .document_selection_child import (
    MAX_SELECTION_SOURCE_BYTES, MAX_SELECTION_REPORT_BYTES, select_document,
)

MAGIC = b"PADIEM-PC-DOC/1\n"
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
    if len(out) > MAX_SELECTION_REPORT_BYTES:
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
    if _exact(stream, len(MAGIC)) != MAGIC:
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
    if mode not in ("select", "extract"):
        return None, "mode_invalid"
    common = {"mode", "name", "media_type"}
    pdf = common | {"page", "page_count"}
    xlsx = common | {"sheet", "range"}
    if not ((mode == "extract" and set(header) == common)
            or (mode == "select" and set(header) in (pdf, xlsx))):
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

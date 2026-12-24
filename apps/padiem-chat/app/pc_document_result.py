"""The answer of a document read whose file the PC helper fetched (#9124 files, PDF, Excel, Word, HWPX).

The PowerShell command of such a read streams the file to a parser on the PC and prints its answer.
When a helper takes the read it only fetches the file, and the executor hands those bytes to the
result route under a media type of their own. Here they become the answer the command would have
printed: the same wire header, the same module (``kagent.pc_document_binary_wire``), run in the child
process this server already reads documents in. Everything after this point - the digest that is
pinned, the original that is stored, what the engine is told - is about that answer, so nobody sees
which way the file came.

Which part is read comes from the row's own command header, never from what the executor sent. Bytes
that are not exactly what they are said to be, or that come for any other row, are left as they came,
and the ordinary checks refuse them.
"""
from __future__ import annotations

import hashlib
import io
import json
import logging
from typing import Any, BinaryIO

from padiem_ai_core.pc_file_op_wire import DOCUMENT_SOURCE_MEDIA, OP_READ_DOCUMENT, decode_file_op

from .document_read_threads import read_document_off_loop
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger("padiem.pc_document_result")
_BLOB_FIELDS = ("content_blob_sha256", "content_blob_bytes", "content_blob_media_type")
_NO_RANGE = "알 수 없음"
#: An Excel file with a password, or one from before 2007, is this container instead of a ZIP.
_OLE_MAGIC = bytes.fromhex("d0cf11e0a1b11ae1")


class _Framed:
    """The parser's own input: its header, then the file's bytes."""

    def __init__(self, head: bytes, source: BinaryIO) -> None:
        self._parts = [io.BytesIO(head), source]

    def read(self, size: int) -> bytes:
        while self._parts:
            block = self._parts[0].read(size)
            if block:
                return block
            self._parts.pop(0)
        return b""


def _sheet_range(sheet: Any) -> str:
    """The cells a sheet says it uses, never counted from the cells. One cell is ``A1``, as Excel writes it."""
    try:
        first, _, last = sheet.calculate_dimension().partition(":")
    except (AttributeError, ValueError):  # a chart sheet, or one that says nothing
        return _NO_RANGE
    return first if last in ("", first) else first + ":" + last


def _sheets(source: BinaryIO, size: int) -> dict[str, Any]:
    """The sheet names of one workbook and the range each says it uses."""
    from openpyxl import load_workbook
    from padiem_ai_core.document_normalization import (
        _OOXML_MEMBER_BUDGET, DocumentNormalizationError, _sanitized_ooxml_file, validate_ooxml_archive,
    )

    if source.read(len(_OLE_MAGIC)) == _OLE_MAGIC:
        return {"ok": False, "error": "xlsx_encrypted_or_legacy"}
    source.seek(0)
    budget = _OOXML_MEMBER_BUDGET.set(None)
    try:
        validate_ooxml_archive(source)
        with _sanitized_ooxml_file(source) as safe:
            book = load_workbook(safe, read_only=True, keep_links=False)
            try:
                rows = [{"name": name, "range": _sheet_range(book[name])} for name in book.sheetnames]
            finally:
                book.close()
    except DocumentNormalizationError as exc:
        return {"ok": False, "error": "encrypted" if exc.code == "ooxml_encrypted" else "xlsx_invalid_archive"}
    except Exception as exc:
        log_swallowed_failure(_LOG, event="pc_document_result", stage="sheets", exc=exc)
        return {"ok": False, "error": "xlsx_invalid_workbook"}
    finally:
        _OOXML_MEMBER_BUDGET.reset(budget)
    return {"ok": True, "unit": "sheets", "size_bytes": size, "sheets": rows}


def document_answer(select: dict[str, Any], name: str, source: BinaryIO, size: int) -> str:
    """The one line the PC's own parser would print for this part of this file (runs in the child)."""
    from kagent.pc_document_binary_wire import STREAM_MAGIC, _MEDIA, parse_binary, wire_bytes

    if select["mode"] == "sheets":
        answer = _sheets(source, size)
    else:
        media = next(kind for extension, kind in _MEDIA.items() if name.lower().endswith(extension))
        header = json.dumps({**select, "name": name, "media_type": media, "size_bytes": size},
                            ensure_ascii=False).encode("utf-8")
        answer = parse_binary(_Framed(
            STREAM_MAGIC + len(header).to_bytes(4, "big") + header, source))
    return wire_bytes(answer).decode("utf-8")


async def read_document_source(
    dispatch: dict[str, Any], wire: dict[str, Any], raw: bytes | None,
) -> tuple[dict[str, Any], bytes | None]:
    """The result as the PC command would have sent it, when it is a document's own bytes."""
    if raw is None or wire.get("content_blob_media_type") != DOCUMENT_SOURCE_MEDIA:
        return wire, raw
    operation = decode_file_op(dispatch.get("command_text")) if dispatch.get("kind") == "command" else None
    if (operation is None or operation["op"] != OP_READ_DOCUMENT or wire["content_utf8"] != ""
            or wire["termination"] != "exited" or wire["exit_code"] != 0
            or type(wire["content_bytes"]) is not int or type(wire["content_blob_bytes"]) is not int
            or not wire["content_bytes"] == wire["content_blob_bytes"] == len(raw)
            or not wire["content_sha256"] == wire["content_blob_sha256"] == hashlib.sha256(raw).hexdigest()):
        return wire, raw
    try:
        answer = await read_document_off_loop(
            document_answer, operation["select"], operation["relative"].rsplit("/", 1)[-1],
            io.BytesIO(raw), len(raw))
    except Exception as exc:
        # The child was lost over this file (memory, a crash in the parser): said, never retried blindly.
        log_swallowed_failure(_LOG, event="pc_document_result", stage="read", exc=exc)
        answer = '{"ok":false,"error":"parse_failed"}'
    text = answer.encode("utf-8")
    kept = {key: value for key, value in wire.items() if key not in _BLOB_FIELDS}
    return {**kept, "content_utf8": answer, "content_bytes": len(text),
            "content_sha256": hashlib.sha256(text).hexdigest()}, None


__all__ = ["document_answer", "read_document_source"]

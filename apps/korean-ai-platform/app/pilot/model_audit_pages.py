"""Page backward through the append-only audit file."""
from __future__ import annotations

import itertools
import json
import os
import re
from pathlib import Path

from padiem_ai_core.tier_limits import MEMBER_LIMITS


_CHUNK_BYTES = 64 * 1024  # tier-limit-keep: 4 Read the file in bounded chunks.
_CURSOR = re.compile(r"[0-9a-f]{1,32}\.[0-9a-f]{1,32}\.[0-9a-f]{1,16}")


class InvalidAuditCursor(ValueError):
    pass


def _lines_backwards(stream, end):
    if end == 0:
        return
    stream.seek(end - 1)
    if stream.read(1) == b"\n":
        end -= 1
    carry = b""
    while end:
        start = max(0, end - _CHUNK_BYTES)
        stream.seek(start)
        chunk = stream.read(end - start)
        if len(chunk) != end - start:
            raise InvalidAuditCursor()
        data = chunk + carry
        parts = data.split(b"\n")
        position = start + len(data)
        for line in reversed(parts[1:]):
            position -= len(line)
            yield position, line
            position -= 1
        carry = parts[0]
        end = start
    yield 0, carry


def _page_end(stream, identity, size, before):
    if before is None:
        return size
    if _CURSOR.fullmatch(before) is None:
        raise InvalidAuditCursor()
    prefix, _, value = before.rpartition(".")
    offset = int(value, 16)
    if prefix != identity or not 0 < offset <= size:
        raise InvalidAuditCursor()
    stream.seek(offset - 1)
    if stream.read(1) != b"\n":
        raise InvalidAuditCursor()
    return offset


def read_audit_page(path: Path, before: str | None):
    # The page size lives in the central tier table, not in a local bound.
    page_rows = MEMBER_LIMITS.model_audit_page_rows
    try:
        with path.open("rb") as stream:
            info = os.fstat(stream.fileno())
            identity = f"{info.st_dev:x}.{info.st_ino:x}"
            end = _page_end(stream, identity, info.st_size, before)
            lines = list(itertools.islice(_lines_backwards(stream, end), page_rows + 1))
    except OSError as exc:
        if before is not None:
            raise InvalidAuditCursor() from exc
        return [], None
    rows = []
    for _, line in lines[:page_rows]:
        try:
            row = json.loads(line.decode("utf-8", errors="ignore"))
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    cursor = f"{identity}.{lines[page_rows - 1][0]:x}" if len(lines) > page_rows else None
    return rows, cursor

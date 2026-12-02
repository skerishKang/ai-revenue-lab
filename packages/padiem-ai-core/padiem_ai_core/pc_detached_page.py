"""Byte-cursor pages of a running detached PC job (#9124 item 11, part 2).

The PC keeps a running job's output in its job folder as ``partial.bin``
(part 1, #9238). A page request names a byte offset and a length; the PC answers
with one frame line::

    PADIEM_DETACHED_PART:<offset>:<committed>:<base64 of the bytes>

``committed`` is the byte count the PC has flushed when it answered. This module
is the single place that checks such a frame and cuts its bytes into whole UTF-8
characters, so the executor and the server apply the same rules. It never
touches the PC and never stores anything.
"""

from __future__ import annotations

import base64
import binascii
import re

PART_PREFIX = b"PADIEM_DETACHED_PART:"
#: The command text a page dispatch carries, because the queue's command gate needs one.
#: It is a PowerShell comment, so a page that ever reached an executor which does not know
#: pages would run nothing. A page-aware executor never sends it to the PC.
PAGE_COMMAND_TEXT = "# padiem page request: nothing runs"
#: One page is one transport exchange. The longest page a caller may ask for.
PAGE_MAX_BYTES = 65_536  # tier-limit-keep: 4 one console reply carries one page; the reply size is physical
_DECIMAL = re.compile(rb"0|[1-9][0-9]{0,18}")
_CONTINUATION_MASK = 0xC0
#: A UTF-8 character is at most four bytes (RFC 3629), so a split one leaves at most
#: three continuation bytes in front of the caller's offset.
_UTF8_MAX_BYTES = 4  # tier-limit-keep: 3 UTF-8 character width is a protocol constant, not a product limit
_UTF8_MAX_CONTINUATION = _UTF8_MAX_BYTES - 1  # tier-limit-keep: 3 continuation bytes in front of a split character
_CONTINUATION = 0x80


class DetachedPageError(ValueError):
    """A page frame is missing, misplaced, corrupt, or not UTF-8 text."""


def valid_page_request(offset: object, length: object) -> bool:
    """A page asks for a non-negative offset and 1..PAGE_MAX_BYTES bytes."""
    return (type(offset) is int and offset >= 0
            and type(length) is int and 1 <= length <= PAGE_MAX_BYTES)


def parse_detached_output_page(raw: bytes, expected_offset: int) -> tuple[bytes, int]:
    """Return (page bytes, committed bytes) for the frame that answers ``expected_offset``.

    A frame that starts at another offset, reports fewer committed bytes than it
    carries, is not Base64, or is larger than one page is refused. Nothing is
    returned for a refused frame, so a caller cannot store a broken piece.
    """
    frame = next((row for row in raw.splitlines() if row.startswith(PART_PREFIX)), None)
    if frame is None:
        raise DetachedPageError("detached output page missing")
    parts = frame[len(PART_PREFIX):].split(b":", 2)
    if len(parts) != 3:
        raise DetachedPageError("detached output page malformed")
    at_text, committed_text, encoded = parts
    if not _DECIMAL.fullmatch(at_text) or not _DECIMAL.fullmatch(committed_text):
        raise DetachedPageError("detached output page malformed")
    try:
        data = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise DetachedPageError("detached output page corrupt") from exc
    at, committed = int(at_text), int(committed_text)
    if (at != expected_offset or len(data) > PAGE_MAX_BYTES
            or committed < at + len(data)):
        raise DetachedPageError("detached output page offset mismatch")
    return data, committed


def utf8_window(data: bytes) -> tuple[int, int]:
    """Return (skip, keep): ``data[skip:keep]`` holds whole UTF-8 characters.

    ``skip`` drops continuation bytes at the front: the caller started inside a
    character that began before its offset. ``keep`` drops an unfinished
    character at the back, which the next page completes.
    """
    skip = 0
    while skip < min(_UTF8_MAX_CONTINUATION, len(data)) and data[skip] & _CONTINUATION_MASK == _CONTINUATION:
        skip += 1
    keep = len(data)
    for back in range(1, min(_UTF8_MAX_BYTES, len(data) - skip) + 1):
        index = len(data) - back
        byte = data[index]
        if byte & _CONTINUATION_MASK == _CONTINUATION:
            continue
        if byte & 0xE0 == 0xC0:
            need = 2
        elif byte & 0xF0 == 0xE0:
            need = 3
        elif byte & 0xF8 == 0xF0:
            need = 4
        else:
            need = 1
        if need > back:
            keep = index
        break
    return skip, max(keep, skip)


def page_text(data: bytes, offset: int) -> tuple[str, int, int]:
    """Cut one page into text. Return (text, first offset, next offset).

    The first offset is where the returned text starts (``offset`` plus any
    skipped front bytes) and the next offset is where the following page must
    start. Invalid UTF-8 is refused, never replaced.
    """
    skip, keep = utf8_window(data)
    try:
        text = data[skip:keep].decode("utf-8")
    except UnicodeDecodeError as exc:
        raise DetachedPageError("detached output page is not UTF-8") from exc
    return text, offset + skip, offset + keep


__all__ = [
    "DetachedPageError", "PAGE_COMMAND_TEXT", "PAGE_MAX_BYTES", "PART_PREFIX", "page_text",
    "parse_detached_output_page", "utf8_window", "valid_page_request",
]

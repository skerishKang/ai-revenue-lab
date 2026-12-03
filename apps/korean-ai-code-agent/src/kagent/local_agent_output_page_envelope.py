"""A running helper job's page, in the coordinates of its finished output (#9124 item 11 part 2).

A job run through the PC helper leaves the helper's whole JSON reply (``stdout_b64`` ...) in its job
folder, while the output the server keeps afterwards is that reply unwrapped. A page cut from the folder file
therefore had the envelope's offsets, and reading on after the job ended did not continue. Here the page is
cut from the unwrapped bytes, by the same parser the finished job's outcome goes through, so offset,
next_offset and committed_bytes mean the same before and after the job ends. Output that is not an envelope
is answered exactly as before.

The reply is never read through. Its output is the ``stdout_b64`` value, and Base64 puts output byte n in
character n // 3 * 4 of that value, so the page script finds the value on the PC and hands over only the
characters of the asked range, with the reply around the value. One page is one exchange at any size.
"""

from __future__ import annotations

import base64
import json

from padiem_ai_core.pc_detached_page import PAGE_MAX_BYTES, PART_PREFIX

from .local_agent_user_helper_outcome import parse_user_helper_outcome

#: The line the page script prints instead of a page when the job folder holds a helper reply that fits in
#: one exchange: ``PADIEM_DETACHED_ENVELOPE:<size of the file>:<Base64 of the file>``.
ENVELOPE_PREFIX = b"PADIEM_DETACHED_ENVELOPE:"
#: The line for a larger reply, fields split by colons: the value's characters written so far, 1 when its
#: closing quote is written, Base64 of the reply before the value, the value's last whole four characters,
#: the value's characters for the asked range, and Base64 of the reply from the closing quote on (left
#: empty while the value is open, or when that rest is longer than one exchange).
RANGE_PREFIX = b"PADIEM_DETACHED_ENVELOPE_RANGE:"
STDOUT_KEY = b'"stdout_b64":"'
_GAP = b"PADIEM_DETACHED_PART_GAP"


def value_chars(offset: int, length: int) -> tuple[int, int]:
    """The ``stdout_b64`` characters [first, upto) that encode output bytes [offset, offset + length)."""
    return offset // 3 * 4, -(-(offset + length) // 3) * 4


def envelope_range_line(raw: bytes, offset: int, length: int) -> bytes | None:
    """The range line the page script prints for a reply written up to ``raw``, or None without a value.

    The page script does the same on the PC; this is what the executor uses for a short reply that is
    still being written, so both sizes answer by the same rules.
    """
    key = raw.find(STDOUT_KEY, 0, PAGE_MAX_BYTES)
    if key < 0:
        return None
    value = key + len(STDOUT_KEY)
    end = raw.find(b'"', value)
    chars = (end if end >= 0 else len(raw)) - value
    first, upto = value_chars(offset, length)
    full = value + chars - chars % 4
    rest = raw[end:] if end >= 0 and len(raw) - end <= PAGE_MAX_BYTES else b""
    return b":".join((
        RANGE_PREFIX + b"%d" % chars, b"%d" % (end >= 0), base64.b64encode(raw[:value]),
        raw[full - 4:full] if full - value >= 4 else b"",
        raw[value + first:value + min(upto, chars)], base64.b64encode(rest),
    ))


def _frame(offset: int, committed: int, data: bytes) -> bytes:
    return PART_PREFIX + b"%d:%d:" % (offset, committed) + base64.b64encode(data) + b"\n"


def _nothing_yet(offset: int) -> tuple[str, int, bytes]:
    return ("exited", 0, _frame(offset, offset, b""))


def _unwrapped(raw: bytes) -> bytes | None:
    """The output bytes of a complete helper reply, or None while the reply is not complete."""
    try:
        reply = json.loads(raw.decode("utf-8").strip())
    except ValueError:
        return None
    if not isinstance(reply, dict) or "status" not in reply:
        return None
    return parse_user_helper_outcome(raw).body


def _status(head: bytes):
    """The reply's status from the part before the value; the helper writes it before stdout_b64."""
    try:
        reply = json.loads(head + b'"}')
    except ValueError:
        return None
    return reply.get("status") if isinstance(reply, dict) else None


def _range_fields(row: bytes):
    """(head, chars, closed, last, window, rest) of a range line, or None for one that is not."""
    parts = row[len(RANGE_PREFIX):].rstrip(b"\r").split(b":")
    if len(parts) != 6 or not parts[0].isdigit() or parts[1] not in (b"0", b"1"):
        return None
    try:
        head, rest = (base64.b64decode(parts[index], validate=True) for index in (2, 5))
    except ValueError:
        return None
    return head, int(parts[0]), parts[1] == b"1", parts[3], parts[4], rest if parts[5] else None


def _stdout_part(offset: int, length: int, chars: int, closed: bool, last: bytes, window: bytes):
    """(output bytes the value holds so far, this page's share of them), or None for a broken piece.

    Only whole groups of four characters are decoded, so a value still being written answers what is
    already final. A closed value of another length is not Base64, which the finished parse reads as no bytes.
    """
    full = 0 if closed and chars % 4 else chars - chars % 4
    if len(last) != (4 if full else 0):
        return None
    first, upto = value_chars(offset, length)
    want = max(0, min(upto, full) - first)
    if len(window) < want:
        return None
    try:
        piece = base64.b64decode(window[:want], validate=True)
    except ValueError:
        return None
    start = offset - first // 4 * 3
    stop = start + length
    return full // 4 * 3 - last.count(b"="), piece[start:stop]


def _range_page(offset: int, length: int, fields) -> tuple[str, int, bytes]:
    """One page cut from the asked characters of the value and the reply around it."""
    head, chars, closed, last, window, rest = fields
    # The rest of a complete reply says what follows the value (stderr), or what a refusal gives instead.
    after = _unwrapped(head + rest) if closed and rest is not None else None
    written, data = 0, b""
    if _status(head) in ("ok", "cancelled"):
        part = _stdout_part(offset, length, chars, closed, last, window)
        if part is None:
            return _nothing_yet(offset)
        written, data = part
    committed = written + len(after or b"")
    if offset > committed:
        return ("exited", 0, _GAP) if after is not None else _nothing_yet(offset)
    if after is not None:
        lower = max(0, offset - written)
        upper = max(0, offset + length - written)
        data += after[lower:upper]
    return ("exited", 0, _frame(offset, committed, data))


def _envelope_row(body: bytes):
    return next((line for line in body.splitlines()
                 if line.startswith(ENVELOPE_PREFIX) or line.startswith(RANGE_PREFIX)), None)


def _whole_fields(row: bytes, offset: int, length: int):
    """The output of a whole reply, or the range fields of one still being written, or None."""
    parts = row[len(ENVELOPE_PREFIX):].split(b":", 1)
    try:
        size, raw = int(parts[0]), base64.b64decode(parts[1], validate=True)
    except (ValueError, IndexError):
        return None
    output = _unwrapped(raw) if len(raw) >= size else None
    if output is not None:
        return output
    line = envelope_range_line(raw, offset, length)
    return _range_fields(line) if line is not None else None


def read_job_page(ask, page: dict) -> tuple[str, int | None, bytes]:
    """Answer one page request; ``ask(offset, length)`` is one page exchange on the PC console.

    Returns what the exchange helper returns: (termination, exit code, reply body). The reply of the page
    script is passed on unchanged when the folder holds plain output. A helper reply is answered from the
    same exchange: whole when it fits in one, else from the asked range of its value.
    """
    offset, length = page["offset"], page["length"]
    first = ask(offset, length)
    if first[0] != "exited":
        return first
    row = _envelope_row(first[2])
    if row is None:
        return first
    if row.startswith(RANGE_PREFIX):
        found = _range_fields(row)
    else:
        found = _whole_fields(row, offset, length)
    if isinstance(found, bytes):
        if offset > len(found):
            return ("exited", 0, _GAP)
        stop = offset + length
        return ("exited", 0, _frame(offset, len(found), found[offset:stop]))
    if found is None:
        # No value written yet, or a line that is not one: no output bytes yet.
        return _nothing_yet(offset)
    return _range_page(offset, length, found)

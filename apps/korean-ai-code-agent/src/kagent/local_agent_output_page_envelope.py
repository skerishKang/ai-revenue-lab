"""A running helper job's page, in the coordinates of its finished output (#9124 item 11 part 2).

A job run through the PC helper leaves the helper's whole JSON reply (``stdout_b64`` ...) in its job
folder, while the output the server keeps afterwards is that reply unwrapped. A page cut from the folder file
therefore had the envelope's offsets, and reading on after the job ended did not continue. Here the page is
cut from the unwrapped bytes, by the same parser the finished job's outcome goes through, so offset,
next_offset and committed_bytes mean the same before and after the job ends. Output that is not an envelope
is answered exactly as before.
"""

from __future__ import annotations

import base64
import json

from padiem_ai_core.pc_detached_page import (
    PAGE_MAX_BYTES, PART_PREFIX, DetachedPageError, parse_detached_output_page,
)

from .local_agent_user_helper_outcome import parse_user_helper_outcome

#: The line the page script prints instead of a page when the job folder holds the helper's reply:
#: ``PADIEM_DETACHED_ENVELOPE:<size of the file>:<Base64 of the start of the file>``.
ENVELOPE_PREFIX = b"PADIEM_DETACHED_ENVELOPE:"
#: The whole reply is read through before it can be unwrapped. A reply this large is not read through
#: at all: the page answers "nothing yet", and the finished job's output is read from the server instead.
_MAX_ENVELOPE_EXCHANGES = 16  # tier-limit-keep: 4 bounds the exchanges one page request may spend on one reply


def _frame(offset: int, committed: int, data: bytes) -> bytes:
    return PART_PREFIX + b"%d:%d:" % (offset, committed) + base64.b64encode(data) + b"\n"


def _unwrapped(raw: bytes) -> bytes | None:
    """The output bytes of a complete helper reply, or None while the reply is not complete."""
    try:
        reply = json.loads(raw.decode("utf-8").strip())
    except ValueError:
        return None
    if not isinstance(reply, dict) or "status" not in reply:
        return None
    return parse_user_helper_outcome(raw).body


def _read_through(ask, first: bytes, committed: int) -> bytes | None:
    """The reply's bytes from the start, or None when it is too large to read through."""
    held = first
    for _ in range(_MAX_ENVELOPE_EXCHANGES):
        if len(held) >= committed:
            return held
        termination, _code, body = ask(len(held), PAGE_MAX_BYTES, probe=False)
        if termination != "exited":
            return None
        try:
            more, committed = parse_detached_output_page(body, len(held))
        except DetachedPageError:
            return None
        if not more:
            return None
        held += more
    return held if len(held) >= committed else None


def _envelope_start(body: bytes):
    """(file size, bytes of the start of the file) from the script's envelope line, or None."""
    row = next((line for line in body.splitlines() if line.startswith(ENVELOPE_PREFIX)), None)
    if row is None:
        return None
    parts = row[len(ENVELOPE_PREFIX):].split(b":", 1)
    try:
        return int(parts[0]), base64.b64decode(parts[1], validate=True)
    except (ValueError, IndexError):
        return 0, b""


def read_job_page(ask, page: dict) -> tuple[str, int | None, bytes]:
    """Answer one page request; ``ask(offset, length, probe=True)`` is one page exchange on the PC console.

    Returns what the exchange helper returns: (termination, exit code, reply body). One exchange
    when the folder holds plain output; the reply of the page script is then passed on unchanged.
    """
    offset, length = page["offset"], page["length"]
    first = ask(offset, length)
    if first[0] != "exited":
        return first
    start = _envelope_start(first[2])
    if start is None:
        return first
    size, head = start
    held = _read_through(ask, head, size)
    output = _unwrapped(held) if held else None
    if output is None:
        # The reply is still being written (or too large to read through): no output bytes yet.
        return ("exited", 0, _frame(offset, offset, b""))
    if offset > len(output):
        return ("exited", 0, b"PADIEM_DETACHED_PART_GAP")
    return ("exited", 0, _frame(offset, len(output), output[offset:offset + length]))

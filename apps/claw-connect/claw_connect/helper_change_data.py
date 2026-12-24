"""#9124 files levels 7 and 8 - the bytes of a large write or edit, asked for before anything starts.

The job names the size and the SHA-256 of what is to be written and carries none of it. This module
asks the door that gave the job for the bytes, in order, keeps them in memory only, and hands them on
when they are exactly the ones the job names. Until then nothing on this PC has been touched: no
folder made, no backup taken, no file beside the target. So a line that breaks in the middle leaves
the PC as it was, and the job ends as one that did not happen.
"""
from __future__ import annotations

import base64
import binascii
import io
from typing import Any, Callable, Mapping

from .helper_file_ops import FileOpRefused
from .helper_file_wire import checked_file_data, payload_sizes

#: One ask for bytes: (word, (content, whole size) or None, seconds to wait or None).
Ask = Callable[[int], tuple[str, Any, Any]]


def piece_of(payload: Any, offset: int) -> tuple[bytes, int] | None:
    """The bytes one answer carries for exactly the place that was asked, or None."""
    piece = payload.get("piece") if isinstance(payload, dict) else None
    if (not isinstance(piece, dict) or set(piece) != {"offset", "size", "content"}
            or piece["offset"] != offset or type(piece["size"]) is not int):
        return None
    try:
        content = base64.b64decode(piece["content"], validate=True)
    except (TypeError, ValueError, binascii.Error):
        return None
    return (content, piece["size"]) if content else None


def ask_for_all(*, ask: Ask, pause: Callable[[Any], bool], total: int | None = None) -> bytes:
    """Every byte of one job, in order. ``pause`` waits before the same ask again; True ends the job.

    ``total`` is the size the job names; without one it is the size the first answer says.
    """
    pieces: list[bytes] = []
    held = 0
    while total is None or held < total:
        word, piece, wait = ask(held)
        if word in ("unreachable", "throttled"):
            if pause(wait):
                raise FileOpRefused("file_op_stopped")
            continue
        if word != "piece" or piece is None or piece[1] != (piece[1] if total is None else total):
            raise FileOpRefused("file_data_unavailable")
        total = piece[1]
        pieces.append(piece[0])
        held += len(piece[0])
        if pause(0):
            raise FileOpRefused("file_op_stopped")
    if held != total:
        raise FileOpRefused("file_data_mismatch")
    return b"".join(pieces)


def gather(op: Mapping[str, Any], *, ask: Ask, pause: Callable[[Any], bool]) -> dict[str, bytes]:
    """All the bytes this change names, payload by payload."""
    sizes = payload_sizes(op)
    whole, data = io.BytesIO(ask_for_all(ask=ask, pause=pause, total=sum(sizes.values()))), {}
    for name, size in sizes.items():
        data[name] = whole.read(size)
    told = {name: base64.b64encode(raw).decode("ascii") for name, raw in data.items()}
    if checked_file_data(dict(op), told) is None:
        raise FileOpRefused("file_data_mismatch")
    return data


__all__ = ["ask_for_all", "gather", "piece_of"]

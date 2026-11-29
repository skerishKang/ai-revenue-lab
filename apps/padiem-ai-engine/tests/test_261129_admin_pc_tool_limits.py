"""2026-11-29: the Engine's image projection obeys the same one table.

An administrator's read carries ``read_unbounded`` from Chat, so the Engine
projects the picture with the admin row: the original bytes, no downscale and
no re-encode. A member, and any missing flag, keeps the 300 KB / 2000 px
delivery exactly as before.
"""
from __future__ import annotations

import base64
import struct
import zlib

from app.claw_pc_query_step_driver import (
    PC_IMAGE_ENVELOPE_PREFIX,
    _pc_image_projection,
)
from padiem_ai_core.pc_tool_limits import ADMIN_LIMITS, MEMBER_LIMITS


def _chunk(tag: bytes, data: bytes) -> bytes:
    return (struct.pack(">I", len(data)) + tag + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))


def _noisy_png(width: int, height: int) -> bytes:
    import random

    rnd = random.Random(20261129)
    rows = []
    for _ in range(height):
        row = bytearray(b"\x00")
        for _ in range(width):
            row += bytes((rnd.randrange(256), rnd.randrange(256), rnd.randrange(256)))
        rows.append(bytes(row))
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr)
            + _chunk(b"IDAT", zlib.compress(b"".join(rows))) + _chunk(b"IEND", b""))


def _envelope(raw: bytes) -> str:
    return PC_IMAGE_ENVELOPE_PREFIX + "image/png:" + base64.b64encode(raw).decode("ascii")


def test_the_admin_image_is_untouched():
    raw = _noisy_png(700, 700)
    note, block = _pc_image_projection(_envelope(raw), limits=ADMIN_LIMITS)
    assert block is not None and block["type"] == "image"
    assert block["mimeType"] == "image/png"
    assert base64.b64decode(block["data"]) == raw
    assert block["resized"] is False
    assert "원본 그대로" in note


def test_the_member_image_keeps_todays_delivery():
    raw = _noisy_png(700, 700)
    _, block = _pc_image_projection(_envelope(raw), limits=MEMBER_LIMITS)
    assert block is not None
    delivered = base64.b64decode(block["data"])
    assert delivered != raw
    assert len(delivered) <= MEMBER_LIMITS.image_byte_cap


def test_the_default_is_the_member_row():
    raw = _noisy_png(700, 700)
    assert _pc_image_projection(_envelope(raw)) == _pc_image_projection(
        _envelope(raw), limits=MEMBER_LIMITS)

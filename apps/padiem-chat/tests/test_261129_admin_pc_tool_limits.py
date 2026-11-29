"""2026-11-29 owner decision: the connector's own bounds live in one table.

An administrator (verified global model admin) has no read or image bound of
ours; every other grade, and every unreadable/unknown principal, keeps the
member row unchanged. These tests pin the Chat side: the grade resolver never
widens on an unknown caller, and the image projection hands the original bytes
through untouched for the admin row while the member row keeps its 300 KB /
2000 px delivery.
"""
from __future__ import annotations

import base64
import struct
import zlib

import pytest

from app.oracle_mesh_read_return_routes import (
    PC_IMAGE_ENVELOPE_PREFIX,
    _pc_image_projection,
)
from padiem_ai_core.pc_tool_limits import (
    ADMIN_LIMITS,
    MEMBER_LIMITS,
    PcToolLimits,
    limits_for_admin,
)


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


def test_the_table_holds_the_two_rows_the_owner_decided():
    assert MEMBER_LIMITS == PcToolLimits(20_000_000, 300_000, 2_000, 6_000_000, 60, 600, True)
    assert ADMIN_LIMITS == PcToolLimits(None, None, None, None, None, None, False)
    assert MEMBER_LIMITS.reads_unbounded is False
    assert ADMIN_LIMITS.reads_unbounded is True
    assert ADMIN_LIMITS.images_unbounded is True
    assert ADMIN_LIMITS.downloads_unbounded is True
    assert MEMBER_LIMITS.search_page_seconds == 60
    assert MEMBER_LIMITS.search_session_seconds == 600
    assert ADMIN_LIMITS.search_page_seconds is None
    assert ADMIN_LIMITS.search_session_seconds is None
    assert limits_for_admin(True) is ADMIN_LIMITS
    assert limits_for_admin(False) is MEMBER_LIMITS


def test_an_unproven_admin_flag_is_the_member_row():
    # Only a proven ``True`` reaches the admin row.
    assert limits_for_admin(1) is MEMBER_LIMITS
    assert limits_for_admin("true") is MEMBER_LIMITS
    assert limits_for_admin(None) is MEMBER_LIMITS


def test_the_admin_image_is_the_original_bytes_with_no_reencode():
    raw = _noisy_png(700, 700)
    assert len(raw) > MEMBER_LIMITS.image_byte_cap
    note, block = _pc_image_projection(_envelope(raw), limits=ADMIN_LIMITS)
    assert block is not None and block["type"] == "image"
    assert block["mimeType"] == "image/png"
    assert base64.b64decode(block["data"]) == raw
    assert block["resized"] is False
    assert block["original_bytes"] == len(raw) == block["result_bytes"]
    assert "원본 그대로" in note


def test_the_member_row_keeps_the_300kb_delivery():
    raw = _noisy_png(700, 700)
    _, block = _pc_image_projection(_envelope(raw), limits=MEMBER_LIMITS)
    assert block is not None
    delivered = base64.b64decode(block["data"])
    assert delivered != raw
    assert len(delivered) <= MEMBER_LIMITS.image_byte_cap


def test_no_limits_argument_keeps_todays_member_behavior():
    raw = _noisy_png(700, 700)
    _, member = _pc_image_projection(_envelope(raw))
    _, explicit = _pc_image_projection(_envelope(raw), limits=MEMBER_LIMITS)
    assert member == explicit


@pytest.fixture(autouse=True)
def _clear_connector_grade_cache():
    import app.member_grade_access as grade

    grade._PC_TOOL_LIMITS_CACHE.clear()
    yield
    grade._PC_TOOL_LIMITS_CACHE.clear()


@pytest.mark.asyncio
async def test_the_grade_resolver_reads_the_existing_authority(monkeypatch):
    import app.member_grade_access as grade

    async def admin(request, user_id):
        return True

    monkeypatch.setattr(grade, "is_model_admin", admin)
    assert await grade.verified_pc_tool_limits(object(), "owner-1") is ADMIN_LIMITS

    async def member(request, user_id):
        return False

    monkeypatch.setattr(grade, "is_model_admin", member)
    assert await grade.verified_pc_tool_limits(object(), "owner-2") is MEMBER_LIMITS

    async def broken(request, user_id):
        raise RuntimeError("authority unavailable")

    monkeypatch.setattr(grade, "is_model_admin", broken)
    assert await grade.verified_pc_tool_limits(object(), "owner-3") is MEMBER_LIMITS

    # An unknown principal is never the admin row, and never touches the store.
    assert await grade.verified_pc_tool_limits(object(), None) is MEMBER_LIMITS


@pytest.mark.asyncio
async def test_one_account_is_judged_once_within_the_minute(monkeypatch):
    import app.member_grade_access as grade

    calls = []

    async def admin(request, user_id):
        calls.append(user_id)
        return True

    monkeypatch.setattr(grade, "is_model_admin", admin)
    now = [1000.0]
    monkeypatch.setattr(grade.time, "monotonic", lambda: now[0])

    first = await grade.verified_pc_tool_limits(object(), "owner-1")
    second = await grade.verified_pc_tool_limits(object(), "owner-1")
    now[0] += grade.PC_TOOL_LIMITS_CACHE_SECONDS - 0.5
    third = await grade.verified_pc_tool_limits(object(), "owner-1")

    assert first is ADMIN_LIMITS and second is ADMIN_LIMITS and third is ADMIN_LIMITS
    assert calls == ["owner-1"]


@pytest.mark.asyncio
async def test_the_judgment_is_asked_again_after_the_minute(monkeypatch):
    import app.member_grade_access as grade

    calls = []

    async def member(request, user_id):
        calls.append(user_id)
        return False

    monkeypatch.setattr(grade, "is_model_admin", member)
    now = [2000.0]
    monkeypatch.setattr(grade.time, "monotonic", lambda: now[0])

    assert await grade.verified_pc_tool_limits(object(), "owner-1") is MEMBER_LIMITS
    now[0] += grade.PC_TOOL_LIMITS_CACHE_SECONDS
    assert await grade.verified_pc_tool_limits(object(), "owner-1") is MEMBER_LIMITS
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_a_failed_lookup_is_not_remembered(monkeypatch):
    import app.member_grade_access as grade

    calls = []

    async def broken(request, user_id):
        calls.append(user_id)
        raise RuntimeError("authority unavailable")

    monkeypatch.setattr(grade, "is_model_admin", broken)
    assert await grade.verified_pc_tool_limits(object(), "owner-1") is MEMBER_LIMITS
    assert await grade.verified_pc_tool_limits(object(), "owner-1") is MEMBER_LIMITS
    assert len(calls) == 2

    async def admin(request, user_id):
        calls.append(user_id)
        return True

    monkeypatch.setattr(grade, "is_model_admin", admin)
    assert await grade.verified_pc_tool_limits(object(), "owner-1") is ADMIN_LIMITS
    assert len(calls) == 3


@pytest.mark.asyncio
async def test_an_unknown_principal_is_never_remembered(monkeypatch):
    import app.member_grade_access as grade

    calls = []

    async def admin(request, user_id):
        calls.append(user_id)
        return True

    monkeypatch.setattr(grade, "is_model_admin", admin)
    assert await grade.verified_pc_tool_limits(object(), None) is MEMBER_LIMITS
    assert await grade.verified_pc_tool_limits(object(), "") is MEMBER_LIMITS
    assert calls == []
    assert grade._PC_TOOL_LIMITS_CACHE == {}

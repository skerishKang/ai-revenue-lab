"""#9098: source-size limit belongs only to the verified member grade.

The 65,536-byte document pipe write is a transfer buffer, not a source cap.
The server supplies the grade and an unreadable/forged grade stays a member.
"""
from __future__ import annotations

import asyncio

import pytest

from app import member_grade_access as grade
from app.claw_pc_read_command import PC_READ_OFFSET_MAX, pc_read_chunk_command, pc_read_offset
from padiem_ai_core.pc_tool_limits import ADMIN_LIMITS, MEMBER_LIMITS, limits_for_admin


@pytest.mark.parametrize("authority", [True, False, None, "admin", "raises"])
def test_document_source_bound_is_server_verified_not_client_provided(monkeypatch, authority):
    grade._PC_TOOL_LIMITS_CACHE.clear()

    async def is_model_admin(request, user_id):
        assert user_id == "source-9098" and request is not None
        if authority == "raises":
            raise RuntimeError("authority offline")
        return authority

    monkeypatch.setattr(grade, "is_model_admin", is_model_admin)
    limits = asyncio.run(grade.verified_pc_tool_limits(object(), "source-9098"))
    assert limits is (ADMIN_LIMITS if authority is True else MEMBER_LIMITS)
    cmd = pc_read_chunk_command(
        root="E:/approved", relative="book.docx", offset=0, length=65536,
        source_max_bytes=limits.read_max_bytes,
    )
    assert "$source.CopyTo($pipe,65536)" in cmd
    assert "PADIEM-PC-DOC/2" in cmd
    if authority is True:
        assert limits.read_max_bytes is None
        assert "source_limit_exceeded" not in cmd
    else:
        assert limits.read_max_bytes == 20_000_000
        assert "if($size -gt [int64]20000000){" in cmd
        assert "source_limit_exceeded" in cmd


def test_source_limit_table_does_not_promote_unverified_admin_labels():
    assert limits_for_admin(True) is ADMIN_LIMITS
    for label in (False, None, "admin", "", 1, {"is_admin": True}):
        assert limits_for_admin(label) is MEMBER_LIMITS


def test_reviewed_seek_address_guard_stays_unchanged():
    # This is a connector seek-address defensive envelope, not an OS file-size statement.
    assert PC_READ_OFFSET_MAX == 1 << 40
    assert pc_read_offset(PC_READ_OFFSET_MAX) == PC_READ_OFFSET_MAX
    assert pc_read_offset(PC_READ_OFFSET_MAX + 1) is None
    assert pc_read_offset(True) is None

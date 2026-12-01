"""#9098: the advertised pc_read description states member and admin bounds.

The tool summary used to hardcode the member page/cell cap as the tool-wide
rule ("page_count(최대 10) ... 2,000셀"), which reads as a limit even for a
verified admin. The summary is now grade-neutral; the parameter schema keeps
the grade's own `maximum` (member 10, verified admin none).
"""
from __future__ import annotations

from padiem_ai_core.pc_tool_limits import ADMIN_LIMITS as ADMIN, MEMBER_LIMITS as MEMBER

from app.mcp_gateway_transport import _static_tool_definitions


def _pc_read(limits):
    return {tool["name"]: tool for tool in _static_tool_definitions(file_limits=limits)}["pc_read"]


def test_pc_read_description_is_grade_neutral():
    member_description = _pc_read(MEMBER)["description"]
    assert "회원은 선택당 10쪽·2,000셀" in member_description
    assert "관리자는 제한 없이" in member_description
    # The absolute member cap is no longer stated as the tool-wide rule.
    assert "page_count(최대 10)" not in member_description
    # The summary text does not depend on the caller's grade.
    assert _pc_read(ADMIN)["description"] == member_description


def test_pc_read_page_count_maximum_follows_grade():
    member_count = _pc_read(MEMBER)["inputSchema"]["properties"]["page_count"]
    admin_count = _pc_read(ADMIN)["inputSchema"]["properties"]["page_count"]
    assert member_count.get("maximum") == 10
    assert "maximum" not in admin_count

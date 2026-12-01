"""#45: page (50 rows) remains a transport unit, session totals are grade-owned."""
from __future__ import annotations

import pytest

from app.claw_pc_search_pager import pc_search_page_command
from padiem_ai_core.pc_tool_limits import ADMIN_LIMITS, MEMBER_LIMITS, limits_for_admin


def _build(limits):
    return pc_search_page_command(
        root="E:/approved", query="needle", mode="content",
        owner_id="owner", device_id="device", page_size=50,
        page_scan_cap=limits.search_page_scan_cap,
        total_scan_cap=limits.search_total_scan_cap,
        max_results=limits.search_max_results,
        max_content_file_bytes=limits.search_max_content_file_bytes,
        page_time_ms=None if limits.search_page_seconds is None
                     else limits.search_page_seconds * 1000,
        session_time_ms=None if limits.search_session_seconds is None
                        else limits.search_session_seconds * 1000,
    )


def test_admin_paging_keeps_streaming_page_without_session_total_ceiling():
    script = _build(ADMIN_LIMITS)
    for key in ("PageScanCap", "TotalScanCap", "MaxResults",
                "MaxContentBytes", "PageTimeMs", "SessionTimeMs"):
        assert "$" + key + "=$null" in script
    assert "$PageSize=50" in script
    assert "if($null -ne $MaxResults" in script
    assert "if($null -ne $MaxContentBytes" in script
    assert "if($null -ne $TotalScanCap" in script


def test_member_and_unknown_grade_keep_original_search_bounds():
    for limits in (MEMBER_LIMITS, limits_for_admin(None), limits_for_admin(False)):
        script = _build(limits)
        for key, value in (
            ("PageScanCap", 4_000), ("TotalScanCap", 50_000),
            ("MaxResults", 2_000), ("MaxContentBytes", 64 * 1024 * 1024),
            ("PageTimeMs", 60_000), ("SessionTimeMs", 600_000),
        ):
            assert "$" + key + "=" + str(value) in script


def test_non_admin_cannot_increase_original_per_session_caps():
    base = dict(root="E:/approved", query="needle", mode="name",
                owner_id="owner", device_id="device")
    for name, bad in (
        ("page_scan_cap", 5001), ("total_scan_cap", 100001),
        ("max_results", 2001), ("max_content_file_bytes", 67108865),
    ):
        with pytest.raises(ValueError, match="invalid search limits"):
            pc_search_page_command(**base, **{name: bad})

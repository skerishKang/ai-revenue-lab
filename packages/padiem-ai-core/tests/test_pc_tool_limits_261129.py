"""The one connector limit table (owner decision 2026-11-29)."""
from __future__ import annotations

from padiem_ai_core.pc_tool_limits import (
    ADMIN_LIMITS,
    DOWNLOAD_MAX_BYTES_MEMBER,
    IMAGE_BYTE_CAP_MEMBER,
    IMAGE_LONG_EDGE_MEMBER,
    MEMBER_LIMITS,
    READ_MAX_BYTES_MEMBER,
    SEARCH_PAGE_SECONDS_MEMBER,
    SEARCH_SESSION_SECONDS_MEMBER,
    PcToolLimits,
    limits_for_admin,
)


def test_the_member_row_is_todays_value():
    assert (READ_MAX_BYTES_MEMBER, IMAGE_BYTE_CAP_MEMBER, IMAGE_LONG_EDGE_MEMBER) == (
        20_000_000, 300_000, 2_000,
    )
    assert DOWNLOAD_MAX_BYTES_MEMBER == 6_000_000
    assert (SEARCH_PAGE_SECONDS_MEMBER, SEARCH_SESSION_SECONDS_MEMBER) == (60, 600)
    assert MEMBER_LIMITS == PcToolLimits(20_000_000, 300_000, 2_000, 6_000_000, 60, 600, True)
    assert (MEMBER_LIMITS.shell_input_max_chars, MEMBER_LIMITS.shell_input_wait_ms) == (4000, 10000)
    assert MEMBER_LIMITS.jobs_recent_max_results == 20


def test_the_admin_row_has_no_bound_of_ours():
    assert ADMIN_LIMITS == PcToolLimits(None, None, None, None, None, None, False, None, None, None, None, None)
    assert ADMIN_LIMITS.reads_unbounded
    assert ADMIN_LIMITS.images_unbounded
    assert ADMIN_LIMITS.downloads_unbounded
    assert ADMIN_LIMITS.search_page_seconds is None
    assert ADMIN_LIMITS.search_session_seconds is None
    assert ADMIN_LIMITS.shell_input_max_chars is ADMIN_LIMITS.shell_input_wait_ms is None
    assert ADMIN_LIMITS.jobs_recent_max_results is None


def test_only_a_proven_true_reads_the_admin_row():
    assert limits_for_admin(True) is ADMIN_LIMITS
    for value in (False, None, 1, "yes"):
        assert limits_for_admin(value) is MEMBER_LIMITS

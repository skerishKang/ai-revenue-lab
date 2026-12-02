"""#9098 last three: a verified administrator is not refused by a member allowance.

Each of the three sites keeps the member number exactly where it was and reads
the caller's grade row instead: the administrator row carries None, which these
paths read as "no bound of ours". An unknown or unreadable grade keeps the
member row (the default of every seam below).
"""
from __future__ import annotations

import pytest

from padiem_ai_core.pc_tool_limits import ADMIN_LIMITS as ADMIN_PC_TOOL_LIMITS
from padiem_ai_core.pc_tool_limits import MEMBER_LIMITS as MEMBER_PC_TOOL_LIMITS
from padiem_ai_core.tier_limits import ADMIN_LIMITS, MEMBER_LIMITS, for_pc_limits

# The app seams are imported inside each test so each site's test fails on its
# own seam (the grade parameter it did not have) rather than on one import.


# -- 1. scan conversion: pages per day -------------------------------------

def test_scan_daily_pages_live_in_the_tier_table():
    from app.document_convert_scan import DEFAULT_SCAN_DAILY_PAGES

    assert MEMBER_LIMITS.scan_daily_pages == 20
    assert ADMIN_LIMITS.scan_daily_pages is None
    assert for_pc_limits(ADMIN_PC_TOOL_LIMITS).scan_daily_pages is None
    assert for_pc_limits(MEMBER_PC_TOOL_LIMITS).scan_daily_pages == 20
    assert DEFAULT_SCAN_DAILY_PAGES == MEMBER_LIMITS.scan_daily_pages


def test_scan_member_allowance_keeps_the_deployment_dial(monkeypatch):
    from app.document_convert_scan import (
        HARD_SCAN_DAILY_PAGES,
        SCAN_DAILY_PAGES_ENV,
        scan_daily_limit_for_grade,
        scan_daily_page_limit,
    )

    monkeypatch.delenv(SCAN_DAILY_PAGES_ENV, raising=False)
    assert scan_daily_limit_for_grade(MEMBER_LIMITS.scan_daily_pages) == 20
    assert scan_daily_page_limit({SCAN_DAILY_PAGES_ENV: "5"}) == 5
    assert scan_daily_page_limit({SCAN_DAILY_PAGES_ENV: "0"}) == 1
    assert scan_daily_page_limit({SCAN_DAILY_PAGES_ENV: "nope"}) == 20
    assert scan_daily_page_limit(
        {SCAN_DAILY_PAGES_ENV: str(HARD_SCAN_DAILY_PAGES + 1)}
    ) == HARD_SCAN_DAILY_PAGES


def test_scan_admin_is_not_stopped_by_the_day(monkeypatch):
    from app.document_convert_scan import (
        SCAN_DAILY_PAGES_ENV,
        daily_scan_pages_exceeded,
        scan_daily_limit_for_grade,
    )

    monkeypatch.delenv(SCAN_DAILY_PAGES_ENV, raising=False)
    assert scan_daily_limit_for_grade(ADMIN_LIMITS.scan_daily_pages) is None
    # 600 scan pages in one document: over the member allowance, under no
    # administrator bound.
    assert daily_scan_pages_exceeded(0, 600, None) is False
    assert daily_scan_pages_exceeded(0, 600, 20) is True
    # The member boundary itself does not move.
    assert daily_scan_pages_exceeded(19, 1, 20) is False
    assert daily_scan_pages_exceeded(20, 1, 20) is True


# -- 2. office chooser: selected file size ---------------------------------

def _office_candidate(size: int) -> dict:
    return {"filename": "정리.xlsx", "kind": "xlsx", "size_bytes": size,
            "candidate_ref": "a" * 64}


def test_office_candidate_size_is_the_grade_row():
    from app.claw_office_chooser_routes import _candidate

    assert MEMBER_LIMITS.office_chooser_file_bytes == 10 * 1024 * 1024
    assert ADMIN_LIMITS.office_chooser_file_bytes is None
    at_member_bound = _office_candidate(10 * 1024 * 1024)
    over_member_bound = _office_candidate(10 * 1024 * 1024 + 1)
    assert _candidate(at_member_bound) is not None
    assert _candidate(over_member_bound) is None
    assert _candidate(over_member_bound, limits=MEMBER_LIMITS) is None
    # The verified administrator keeps the candidate the member row drops.
    assert _candidate(over_member_bound, limits=ADMIN_LIMITS) is not None
    assert _candidate(at_member_bound, limits=ADMIN_LIMITS) is not None


# -- 3. case-folder PDF review: pages in one review ------------------------

def test_case_folder_review_pages_follow_the_grade():
    from app.drive_case_folder_engine import review_page_count_allowed

    assert MEMBER_LIMITS.case_folder_review_pages == 80
    assert ADMIN_LIMITS.case_folder_review_pages is None
    assert review_page_count_allowed(80, MEMBER_LIMITS.case_folder_review_pages) is True
    assert review_page_count_allowed(81, MEMBER_LIMITS.case_folder_review_pages) is False
    # An administrator's 120-page review is not cut by the member number.
    assert review_page_count_allowed(120, ADMIN_LIMITS.case_folder_review_pages) is True
    # A page-less response is malformed for every grade.
    assert review_page_count_allowed(0, ADMIN_LIMITS.case_folder_review_pages) is False
    assert review_page_count_allowed(0, MEMBER_LIMITS.case_folder_review_pages) is False


def test_unknown_grade_defaults_keep_the_member_rows():
    """The seams' defaults are the member row, never the administrator one."""
    import inspect

    from app.claw_office_chooser_routes import _candidate
    from app.document_convert_scan import scan_daily_page_limit
    from app.drive_case_folder_engine import CloudflareDriveCaseFolderEngineClient

    # No grade and no environment dial: the scan default is the member number.
    assert scan_daily_page_limit({}) == MEMBER_LIMITS.scan_daily_pages == 20
    # A call with no grade row drops a file the member row drops.
    over_member_bound = _office_candidate(10 * 1024 * 1024 + 1)
    assert _candidate(over_member_bound) is None
    # The engine client's review scope defaults to the member page count.
    default = inspect.signature(
        CloudflareDriveCaseFolderEngineClient.review_pdf_extraction
    ).parameters["max_pages"].default
    assert default == MEMBER_LIMITS.case_folder_review_pages == 80
    # An unknown verified row projects to the member row, never the admin one.
    assert for_pc_limits(MEMBER_PC_TOOL_LIMITS) is MEMBER_LIMITS
    assert for_pc_limits(MEMBER_PC_TOOL_LIMITS).case_folder_review_pages == 80

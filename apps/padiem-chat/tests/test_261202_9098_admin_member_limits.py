"""#9098: the nine remaining member ceilings read the caller's grade row.

Every value the grade table names keeps its member number for a member, and a
verified administrator row (``None``) means "no bound of ours" — never a
refusal and never a widened command. A failed or unreadable grade is the member
row; the grade seam decides that, not this file.
"""
from __future__ import annotations

import pytest

from padiem_ai_core.pc_tool_limits import ADMIN_LIMITS, MEMBER_LIMITS

from app import mcp_gateway_session as session
from app.claw_pc_search_command import pc_search_command
from app.claw_pc_search_office import fixed_office_search_lines
from app.oracle_mesh_pc_read import _pc_files_command

ROOT = "C:/Users/limone/Documents/견적"
ROOTS = [{"label": "문서", "path": ROOT}]


def test_pc_list_depth_follows_the_grade() -> None:
    command = dict(op="list", root=ROOT, relative="")
    assert _pc_files_command(**command, depth=MEMBER_LIMITS.list_max_depth,
                             limits=MEMBER_LIMITS)
    for depth in (4, 10):
        with pytest.raises(ValueError):
            _pc_files_command(**command, depth=depth, limits=MEMBER_LIMITS)
        assert _pc_files_command(**command, depth=depth, limits=ADMIN_LIMITS)
    with pytest.raises(ValueError):
        _pc_files_command(**command, depth=0, limits=ADMIN_LIMITS)


def test_deep_pc_list_row_cap_is_the_grade_row() -> None:
    walk = dict(op="list", root=ROOT, relative="docs", depth=2)
    member = _pc_files_command(**walk, limits=MEMBER_LIMITS)
    admin = _pc_files_command(**walk, limits=ADMIN_LIMITS)
    assert "$cap=" + str(MEMBER_LIMITS.list_max_rows) + ";" in member
    # The administrator row carries no count of ours, so the answer is not cut.
    assert "$cap=[int64]::MaxValue;" in admin
    assert "$cap=" + str(MEMBER_LIMITS.list_max_rows) + ";" not in admin


def test_one_shot_search_reads_the_grade_row_and_needs_a_page_bound() -> None:
    member = pc_search_command(roots=ROOTS, query="견적", mode="content")
    assert "$limit=" + str(MEMBER_LIMITS.legacy_search_max_results) in member
    assert "$scan=" + str(MEMBER_LIMITS.legacy_search_scan_cap) in member
    assert ("$prefix=[int64]" + str(MEMBER_LIMITS.legacy_search_office_prefix_bytes)
            in member)
    for limit in (0, MEMBER_LIMITS.legacy_search_max_results + 1, True, 1.5):
        with pytest.raises(ValueError):
            pc_search_command(roots=ROOTS, query="견적", mode="name", limit=limit)
    # The one-shot lane *is* the bounded lane. A grade whose row has no page
    # bound (a verified administrator) is served by the cursor walk, so this
    # builder refuses instead of inventing a number for that grade.
    for mode in ("name", "content"):
        with pytest.raises(ValueError):
            pc_search_command(roots=ROOTS, query="견적", mode=mode, limits=ADMIN_LIMITS)


def test_recursive_name_walk_reads_the_grade_row() -> None:
    walk = dict(op="list", root=ROOT, relative="", recursive=True, filter_term="예산")
    member = _pc_files_command(**walk, limits=MEMBER_LIMITS)
    admin = _pc_files_command(**walk, limits=ADMIN_LIMITS)
    assert "$cap=" + str(MEMBER_LIMITS.legacy_search_max_results) + ";" in member
    assert "$scan=" + str(MEMBER_LIMITS.legacy_search_scan_cap) + ";" in member
    assert "$cap=[int64]::MaxValue;" in admin
    assert "$scan=[int64]::MaxValue;" in admin


def test_office_source_ceiling_follows_the_grade() -> None:
    member = "".join(fixed_office_search_lines())
    admin = "".join(fixed_office_search_lines(ADMIN_LIMITS.search_max_content_file_bytes))
    assert ("-gt " + str(MEMBER_LIMITS.search_max_content_file_bytes)) in member
    assert "source_limit_exceeded" in member
    assert str(MEMBER_LIMITS.search_max_content_file_bytes) not in admin
    assert "source_limit_exceeded" not in admin
    # The document itself still goes to the parser; only our cut is gone.
    assert "Invoke-PadiemDocumentParser" in admin


def test_session_start_wait_is_not_cut_for_an_admin() -> None:
    start = {"interactive": True, "command": "dir", "wait_ms": 20_000}
    assert session.validate_pc_session_start_arguments(start, limits=ADMIN_LIMITS) is True
    assert session.validate_pc_session_start_arguments(start, limits=MEMBER_LIMITS) is False
    # The member's own ten seconds is still the boundary, and an ungraded
    # caller is the member row.
    at_ceiling = {"interactive": True, "command": "dir",
                  "wait_ms": MEMBER_LIMITS.shell_input_wait_ms}
    assert session.validate_pc_session_start_arguments(
        at_ceiling, limits=MEMBER_LIMITS) is True
    assert session.validate_pc_session_start_arguments(at_ceiling) is True
    assert session.validate_pc_session_start_arguments(start) is False


def test_session_schemas_keep_the_grade_ceiling() -> None:
    assert "maximum" not in session.session_start_properties(ADMIN_LIMITS)["wait_ms"]
    assert session.session_start_properties(MEMBER_LIMITS)["wait_ms"]["maximum"] == 10_000
    assert "maximum" not in session.session_input_properties(ADMIN_LIMITS)["wait_ms"]
    assert session.session_input_properties(MEMBER_LIMITS)["wait_ms"]["maximum"] == 10_000

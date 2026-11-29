"""#41 — pc_read가 offset·length 범위 인자를 받는다.

범위 없이 읽는 호출은 예전 그대로(허용 키는 path 하나뿐인 것처럼) 지나가고,
범위를 이름 붙이면 두 값이 함께 검사되어 dispatch payload로 넘어간다. 값의
상한은 #9053의 등급표를 따르며 관리자에게는 우리 쪽 상한이 없다.
"""
from __future__ import annotations

import pytest

from padiem_ai_core.pc_tool_limits import ADMIN_LIMITS, MEMBER_LIMITS

from app.claw_pc_query_step_driver import ToolHandlerError, _validate_pc_step_arguments


def test_a_plain_read_stays_exactly_what_it_was():
    assert _validate_pc_step_arguments("read", {"path": "docs/a.txt"}) == ("docs/a.txt", {})


def test_a_text_range_travels_as_offset_and_length():
    path, extra = _validate_pc_step_arguments(
        "read", {"path": "docs/a.txt", "offset": 0, "length": 1000})
    assert path == "docs/a.txt"
    assert extra == {"offset": 0, "length": 1000}


def test_the_range_reaches_the_dispatch_payload():
    _path, extra = _validate_pc_step_arguments(
        "read", {"path": "a.txt", "offset": 40, "length": 60})
    payload = {"op": "read", "path": "a.txt", **extra}
    assert payload == {"op": "read", "path": "a.txt", "offset": 40, "length": 60}


@pytest.mark.parametrize("arguments", [
    {"path": "docs/a.txt", "offset": -1, "length": 10},
    {"path": "docs/a.txt", "offset": 0, "length": 0},
    {"path": "docs/a.txt", "offset": "0", "length": 10},
    {"path": "docs/a.txt", "offset": 0, "length": "10"},
    {"path": "docs/a.txt", "offset": True, "length": 10},
    {"path": "docs/a.txt", "offset": 0, "length": 10.0},
    {"path": "docs/a.txt", "offset": 0, "length": 10, "start_line": 1},
    {"path": "docs/a.txt", "offset": 0, "length": 10, "length2": 1},
    {"path": "docs/a.txt", "offset": 0},
    {"path": "docs/a.txt", "length": 10},
])
def test_bad_ranges_are_refused_before_any_dispatch(arguments):
    with pytest.raises(ToolHandlerError) as caught:
        _validate_pc_step_arguments("read", arguments)
    assert caught.value.code == "pc_file_arguments_invalid"


def test_a_member_keeps_todays_read_bound():
    limit = MEMBER_LIMITS.read_max_bytes
    assert isinstance(limit, int) and limit > 0
    _validate_pc_step_arguments("read", {"path": "a.txt", "offset": 0, "length": limit})
    with pytest.raises(ToolHandlerError) as caught:
        _validate_pc_step_arguments("read", {"path": "a.txt", "offset": 0, "length": limit + 1})
    assert caught.value.code == "pc_file_arguments_invalid"


def test_an_administrator_has_no_read_bound_of_ours():
    assert ADMIN_LIMITS.read_max_bytes is None
    _path, extra = _validate_pc_step_arguments(
        "read", {"path": "a.txt", "offset": 0, "length": 500_000_000}, limits=ADMIN_LIMITS)
    assert extra["length"] == 500_000_000


def test_the_other_operations_keep_their_closed_argument_sets():
    with pytest.raises(ToolHandlerError):
        _validate_pc_step_arguments("delete", {"path": "a.txt", "offset": 0, "length": 10})
    with pytest.raises(ToolHandlerError):
        _validate_pc_step_arguments("mkdir", {"path": "a", "offset": 0})

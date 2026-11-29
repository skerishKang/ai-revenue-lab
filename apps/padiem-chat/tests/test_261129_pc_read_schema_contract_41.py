"""#41: public pc_read schema, transport admission and engine-wire selectors agree."""
from __future__ import annotations

import pytest

from app.mcp_gateway_transport import _TOOLS as public_tools, validate_tool_arguments
from app.mcp_gateway_execution import (
    _TOOLS as execution_tools, _pc_read_chunk_wire_arguments,
)
from padiem_ai_core.pc_tool_limits import ADMIN_LIMITS, MEMBER_LIMITS


READ_SHAPES = [
    {"path": "a.txt"},
    {"path": "a.txt", "offset": 0, "length": 120},
    {"path": "a.txt", "start_line": 1, "line_count": 14},
    {"path": "a.pdf", "page": 1, "page_count": 3},
    {"path": "a.xlsx", "sheet": "Data", "range": "A1:D30"},
    {"job_id": "dsp_" + "a" * 32},
]


def test_read_schema_properties_match_execution_argument_registry():
    public = set(public_tools["pc_read"]["inputSchema"]["properties"])
    assert public == execution_tools["pc_read"][2] | {"device"}


@pytest.mark.parametrize("arguments", READ_SHAPES)
def test_every_advertised_read_shape_passes_the_mcp_boundary(arguments):
    assert validate_tool_arguments("pc_read", arguments, read_limits=MEMBER_LIMITS)
    if "path" in arguments and len(arguments) > 1:
        assert _pc_read_chunk_wire_arguments(arguments) == arguments


@pytest.mark.parametrize("arguments", [
    {"path": "a.txt", "offset": 0},
    {"path": "a.txt", "line_count": 2},
    {"path": "a.pdf", "page": 1, "page_count": 2, "offset": 0, "length": 5},
    {"path": "a.xlsx", "sheet": "Data", "range": "A1:D30", "page": 1},
    {"path": "a.txt", "job_id": "dsp_" + "a" * 32},
    {"path": "a.txt", "start_line": 1, "line_count": True},
])
def test_mixed_and_incomplete_selectors_do_not_enter_the_engine(arguments):
    assert not validate_tool_arguments("pc_read", arguments)


@pytest.mark.parametrize("field,bound,arguments", [
    ("length", MEMBER_LIMITS.read_chunk_max_bytes,
     {"path": "a.txt", "offset": 0, "length": 1_000_001}),
    ("line_count", MEMBER_LIMITS.read_line_max_count,
     {"path": "a.txt", "start_line": 1, "line_count": 1001}),
    ("page_count", MEMBER_LIMITS.read_pdf_max_pages,
     {"path": "a.pdf", "page": 1, "page_count": 11}),
    ("range", MEMBER_LIMITS.read_xlsx_max_cells,
     {"path": "a.xlsx", "sheet": "Data", "range": "A1:Z100"}),
])
def test_member_bounds_remain_and_admin_bounds_are_none(field, bound, arguments):
    assert isinstance(bound, int)
    assert not validate_tool_arguments("pc_read", arguments, read_limits=MEMBER_LIMITS)
    assert validate_tool_arguments("pc_read", arguments, read_limits=ADMIN_LIMITS)


def test_schema_only_advertises_member_limits_as_descriptive_not_admin_caps():
    schema = public_tools["pc_read"]["inputSchema"]["properties"]
    for name in ("length", "line_count", "page_count"):
        assert "maximum" not in schema[name]
    assert ADMIN_LIMITS.read_output_max_bytes is None
    assert MEMBER_LIMITS.read_output_max_bytes == 256 * 1024

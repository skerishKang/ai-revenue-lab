"""#103/#104 — connector schema and file-info path regression (2026-12-03).

Two small connector faults from live use:
- pc_jobs_recent advertised device, limit and cursor as all required, so a
  schema-abiding caller could never ask for the first page. The cursor is a
  continuation argument; bad cursors are still refused by validation.
- pc_file_info answers through one listing of the file path. That listing
  binds a row to ``listed folder + row name``, so the file name was appended
  twice and the returned path pointed nowhere.

Both faults are checked at the Chat MCP boundary. No PC, network or service
is contacted.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app import mcp_gateway_execution as execution
from app.mcp_gateway_shell import (
    PC_JOBS_RECENT_PROPERTIES,
    normalize_pc_jobs_recent_arguments,
    validate_pc_jobs_recent_arguments,
)
from app.pc_jobs_cursor import encode_recent_jobs_cursor
from app.mcp_gateway_transport import (
    _TOOLS as MCP_TOOLS,
    validate_tool_arguments,
)


TOOL = "pc_jobs_recent"
DEVICE = "dev_" + "c" * 32
UID = "usr_" + "a" * 32
PRINCIPAL = {"owner_id": UID, "device_id": DEVICE, "token_id": "mcp_token_fixture"}


# ---------------------------------------------------------------- #103


def test_cursor_is_not_a_required_schema_argument():
    schema = MCP_TOOLS[TOOL]["inputSchema"]
    assert "cursor" in schema["properties"]
    assert "cursor" not in schema["required"]
    assert set(schema["properties"]) == set(PC_JOBS_RECENT_PROPERTIES)


def test_first_page_without_a_cursor_is_accepted_and_normalized():
    schema = MCP_TOOLS[TOOL]["inputSchema"]
    arguments = {"device": DEVICE}
    assert set(schema["required"]) <= set(arguments)
    assert validate_tool_arguments(
        TOOL, arguments, user_mode_enabled=True, session_enabled=True)
    assert validate_pc_jobs_recent_arguments(arguments)
    assert normalize_pc_jobs_recent_arguments(arguments) == {"limit": 10}
    assert "cursor" not in normalize_pc_jobs_recent_arguments(arguments)


def test_an_empty_null_or_short_cursor_is_still_refused():
    for cursor in ("", None, "0"):
        assert not validate_pc_jobs_recent_arguments({"cursor": cursor})
        assert not validate_tool_arguments(
            TOOL, {"cursor": cursor}, user_mode_enabled=True, session_enabled=True)
    assert not validate_pc_jobs_recent_arguments({"cursor": "A" * 54})


def test_a_well_formed_cursor_is_still_accepted():
    cursor = encode_recent_jobs_cursor(5, {"user_id": UID, "device_id": DEVICE,
                                          "token_id": "mcp_token_fixture"})
    assert validate_pc_jobs_recent_arguments({"cursor": cursor})
    assert normalize_pc_jobs_recent_arguments({"cursor": cursor}) == {
        "limit": 10, "cursor": cursor,
    }


# ---------------------------------------------------------------- #104


def test_file_info_row_path_names_the_file_once():
    path = "G:/padiem/chatclaw/261202-11/connector-check/big.txt"
    doubled = path + "/big.txt"
    result = {
        "status": "completed",
        "output": {
            "ok": True,
            "path": path,
            "items": [{"name": "big.txt", "path": doubled,
                       "type": "file", "size": 8_640_000}],
        },
    }
    fixed = execution._pc_file_info_paths(result)
    assert fixed["output"]["items"][0]["path"] == path
    assert original_has_doubled_path(result)


def original_has_doubled_path(result: dict) -> bool:
    """The Engine's uncorrected answer really carried the doubled name."""
    return result["output"]["items"][0]["path"].endswith("/big.txt/big.txt")


def test_file_info_row_path_keeps_windows_spelling():
    path = r"E:\work\보고서.txt"
    result = {
        "status": "completed",
        "output": {
            "items": [{"name": "보고서.txt",
                       "path": r"E:\work\보고서.txt\보고서.txt", "size": 12}],
        },
    }
    fixed = execution._pc_file_info_paths(result)
    assert fixed["output"]["items"][0]["path"] == path


def test_file_info_result_without_items_is_untouched():
    result = {"status": "completed", "output": {"ok": True, "entry_count": 0}}
    assert execution._pc_file_info_paths(result) == result


def test_other_file_info_rows_are_not_rewritten():
    result = {
        "status": "completed",
        "output": {"items": [
            {"name": "a.txt", "path": "dir/a.txt"},
            {"name": "a.txt", "path": "dir/a.txt/a.txt/a.txt"},
            {"name": "b.txt", "path": "dir/b.txt"},
        ]},
    }
    fixed = execution._pc_file_info_paths(result)
    assert [row["path"] for row in fixed["output"]["items"]] == [
        "dir/a.txt", "dir/a.txt/a.txt", "dir/b.txt",
    ]



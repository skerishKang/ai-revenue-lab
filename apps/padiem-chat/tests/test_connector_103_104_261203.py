"""#103/#104 — connector schema and file-info path regression.

- pc_jobs_recent advertised cursor as required, so a schema-abiding caller
  could not ask for the first page at all.
- pc_file_info lists the requested path itself. When that path names a file,
  the listing row must carry that exact path, not the listed path plus the
  row name. The PC marks a file target in its page; the Engine binds rows to
  the listed path when that mark is set and keeps folder + name otherwise.
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import types
from pathlib import Path

from app.mcp_gateway_shell import (
    PC_JOBS_RECENT_PROPERTIES,
    normalize_pc_jobs_recent_arguments,
    validate_pc_jobs_recent_arguments,
)
from app.mcp_gateway_transport import (
    _TOOLS as MCP_TOOLS,
    validate_tool_arguments,
)
from app.oracle_mesh_pc_read import _pc_files_command


ROOT = Path(__file__).resolve().parents[3]
ENGINE_APP = ROOT / "apps" / "padiem-ai-engine" / "app"
TOOL = "pc_jobs_recent"
DEVICE = "dev_" + "c" * 32
UID = "usr_" + "a" * 32


def _engine_driver():
    """Load the Engine driver from this checkout, without replacing Chat's app."""
    key = "_connector_103_104_engine_driver"
    if key in sys.modules:
        return sys.modules[key]
    original_app = sys.modules.get("app")
    injected = []
    try:
        package = types.ModuleType("app")
        package.__path__ = [str(ENGINE_APP)]
        package.__package__ = "app"
        sys.modules["app"] = package
        for name in ("pc_mcp_response", "tool_projection", "pc_output_pages"):
            spec = importlib.util.spec_from_file_location("app." + name, ENGINE_APP / (name + ".py"))
            module = importlib.util.module_from_spec(spec)
            sys.modules["app." + name] = module
            injected.append("app." + name)
            spec.loader.exec_module(module)
        spec = importlib.util.spec_from_file_location(
            "app.claw_pc_query_step_driver", ENGINE_APP / "claw_pc_query_step_driver.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules["app.claw_pc_query_step_driver"] = module
        injected.append("app.claw_pc_query_step_driver")
        spec.loader.exec_module(module)
    finally:
        for name in injected:
            sys.modules.pop(name, None)
        if original_app is not None:
            sys.modules["app"] = original_app
        else:
            sys.modules.pop("app", None)
    sys.modules[key] = module
    return module


def _bind(path, name, *, target_is_file, drives=("G:",)):
    driver = _engine_driver()
    return driver._pc_list_entries_with_paths(
        path, [{"Name": name, "Length": 8_640_000, "PSIsContainer": False}],
        drives, target_is_file=target_is_file,
    )[0]["relative_path"]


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


# ---------------------------------------------------------------- #104


def test_the_list_command_reports_whether_the_target_is_a_file():
    file_target = _pc_files_command(op="list", root="G:/x", relative="big.txt")
    folder_target = _pc_files_command(op="list", root="G:/x", relative="data")
    for command in (file_target, folder_target):
        assert "target_is_file=$targetIsFile" in command
        assert "Get-Item -LiteralPath $folder -Force" in command


def test_file_target_names_the_file_once():
    assert _bind("G:/x/big.txt", "big.txt", target_is_file=True) == "G:/x/big.txt"


def test_korean_file_target_names_the_file_once():
    assert _bind("G:/x/보고서.txt", "보고서.txt", target_is_file=True) == "G:/x/보고서.txt"


def test_a_real_path_with_repeated_name_is_kept():
    # A file named data inside a folder named data: G:/x/data/data is the real
    # path. It must not be shortened to G:/x/data.
    assert _bind("G:/x/data/data", "data", target_is_file=True) == "G:/x/data/data"


def test_folder_target_still_joins_folder_and_row_name():
    driver = _engine_driver()
    rows = driver._pc_list_entries_with_paths(
        "G:/x/data", [{"Name": "big.txt"}], ("G:",), target_is_file=False)
    assert rows[0]["relative_path"] == "G:/x/data/big.txt"


def test_a_file_named_like_its_folder_is_not_shortened():
    # Same spelling as above but the listed path is the folder: the child is
    # G:/x/data/data, and the folder mark is what tells the two cases apart.
    assert _bind("G:/x/data", "data", target_is_file=False) == "G:/x/data/data"


def test_handler_uses_the_wire_mark_for_a_file_target(monkeypatch):
    driver = _engine_driver()
    output = json.dumps({
        "offset": 0, "total": 1, "has_more": False, "target_is_file": True,
        "items": [{"Name": "big.txt", "Length": 9, "PSIsContainer": False,
                   "Modified": "2026-12-02T21:00:00Z"}],
    })

    async def fake_call(**kwargs):
        mode = kwargs["mode"]
        if mode == "context":
            return {"ok": True, "roots": [{"label": "G:"}], "tools": [],
                    "device": {"status": "configured"}}
        if mode == "dispatch":
            return {"dispatch": {"run_id": "run_104", "kind": "command", "dispatch_id": "dsp_104"}}
        if mode == "command_status":
            return {"dispatch": {"dispatch_id": "dsp_104", "run_id": "run_104",
                                 "kind": "command", "state": "done"}}
        if mode == "result":
            return {"dispatch": {"dispatch_id": "dsp_104", "run_id": "run_104",
                                 "kind": "command", "output": output,
                                 "result_sha256": "a" * 64, "content_sha256": "a" * 64,
                                 "content_bytes": len(output), "termination": "no_exit_code",
                                 "exit_code": None}}
        raise AssertionError("unexpected mode " + str(mode))

    handler_globals = driver._make_pc_file_handler.__globals__
    result_globals = driver._pc_normalize_path.__globals__
    monkeypatch.setitem(handler_globals, "_signed_files_call", fake_call)
    monkeypatch.setitem(result_globals, "_signed_files_call", fake_call)

    async def _no_sleep(_seconds):
        return None

    monkeypatch.setattr(driver.asyncio, "sleep", _no_sleep)
    owner_token = driver._PC_QUERY_OWNER.set(
        ("sub_" + "a" * 32, "run_104", "b62-padiem-claw", DEVICE))
    scope_token = driver.PC_QUERY_RUN_SCOPE.set({})
    try:
        handler = driver._make_pc_file_handler(
        tool_id="claw.pc.list_files", op="list", service=object(),
            request_factory=lambda *a, **k: None, secret="s" * 40)
        result = asyncio.run(handler({"path": "G:/x/big.txt"}))
    finally:
        driver.PC_QUERY_RUN_SCOPE.reset(scope_token)
        driver._PC_QUERY_OWNER.reset(owner_token)
    assert result["items"][0]["path"] == "G:/x/big.txt"

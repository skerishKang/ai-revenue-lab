"""#8953 4B: grade-owned PC search clocks and unlimited administrator rows."""
from __future__ import annotations

import asyncio
import json
import sys

import pytest

from app import oracle_mesh_engine_files as engine_files
from app.claw_pc_search_pager import (
    MAX_PAGE_TIME_MS,
    MAX_SESSION_TIME_MS,
    RETENTION_SECONDS,
    pc_search_page_command,
)
from padiem_ai_core.pc_tool_limits import ADMIN_LIMITS, MEMBER_LIMITS
from tests._support.pc_search_pager import (
    POWERSHELL,
    make_files,
    page_command,
    run_pager,
)

WINDOWS_POWER_SHELL = pytest.mark.skipif(
    sys.platform != "win32" or not POWERSHELL, reason="Windows PowerShell",
)


def _render(**overrides) -> str:
    values = {
        "root": "E:/work", "query": "needle", "mode": "name",
        "owner_id": "owner", "device_id": "device",
    }
    values.update(overrides)
    return pc_search_page_command(**values)


def _dispatch_command(monkeypatch, *, admin: bool, uid: str) -> str:
    import app.member_grade_access as grade

    grade._PC_TOOL_LIMITS_CACHE.clear()

    async def is_admin(request, user_id):
        assert request is not None and user_id == uid
        return admin

    async def workspace(*args, **kwargs):
        return "workspace-1"

    captured = {}

    async def dispatch(*args, **kwargs):
        captured.update(kwargs)
        return engine_files._response({
            "ok": True,
            "dispatch": {"dispatch_id": "dsp-1", "kind": "command"},
        })

    monkeypatch.setattr(grade, "is_model_admin", is_admin)
    monkeypatch.setattr(engine_files, "_dispatch_workspace_id", workspace)
    monkeypatch.setattr(engine_files, "dispatch_oracle_mesh_command_intent", dispatch)
    payload = {
        "run_id": "run-search-1", "op": "search", "path": ".", "query": "needle",
        "search_mode": "name", "page_size": 10, "tool_call_ref": "call-search-1",
    }
    response, _bundle = asyncio.run(engine_files._engine_pc_files_call_dispatch(
        object(), payload=payload, requested_mode="dispatch", mode="dispatch",
        scope_claim={"ops": ["search_name"]},
        roots=[{"label": "work", "path": "E:/work"}],
        selected="device-1", session=object(), uid=uid, target={},
    ))
    assert response.status_code == 200
    return captured["command"]


def test_search_time_budgets_live_in_the_grade_table():
    assert (MAX_PAGE_TIME_MS, MAX_SESSION_TIME_MS, RETENTION_SECONDS) == (
        60_000, 600_000, 600,
    )
    assert MEMBER_LIMITS.search_page_seconds == 60
    assert MEMBER_LIMITS.search_session_seconds == 600
    assert ADMIN_LIMITS.search_page_seconds is None
    assert ADMIN_LIMITS.search_session_seconds is None


def test_default_command_uses_the_member_row():
    command = _render()
    assert "$PageTimeMs=60000" in command
    assert "$SessionTimeMs=600000" in command


def test_unlimited_command_carries_null_clocks():
    command = _render(page_time_ms=None, session_time_ms=None)
    assert "$PageTimeMs=$null" in command
    assert "$SessionTimeMs=$null" in command


def test_dispatch_retains_member_search_clocks(monkeypatch):
    command = _dispatch_command(monkeypatch, admin=False, uid="owner-member")
    assert "$PageTimeMs=60000" in command
    assert "$SessionTimeMs=600000" in command


def test_verified_admin_dispatch_uses_replayable_pages_without_a_search_clock(monkeypatch):
    command = _dispatch_command(monkeypatch, admin=True, uid="owner-admin")
    assert "function Invoke-Page" in command
    assert "Save-Checkpoint $receipt $answer" in command
    assert "$PageTimeMs" not in command and "$SessionTimeMs" not in command


@WINDOWS_POWER_SHELL
def test_member_page_clock_cuts_the_search(tmp_path):
    root, state = tmp_path / "root", tmp_path / "state"
    state.mkdir()
    make_files(root, 2000)
    result = run_pager(tmp_path, page_command(
        root, state, page_scan_cap=5000, page_time_ms=1,
    ))
    assert result["status"] == "running"
    assert result["truncation_reason"] == "page_time_limit"
    assert result["continuation_allowed"] is True


@WINDOWS_POWER_SHELL
def test_member_session_clock_ends_the_search(tmp_path):
    root, state = tmp_path / "root", tmp_path / "state"
    state.mkdir()
    make_files(root, 2000)
    result = run_pager(tmp_path, page_command(
        root, state, page_scan_cap=5000, session_time_ms=1,
    ))
    assert result["status"] == "truncated"
    assert result["truncation_reason"] == "session_time_limit"
    assert result["continuation_allowed"] is False


@WINDOWS_POWER_SHELL
def test_admin_clocks_do_not_cut_the_search(tmp_path):
    root, state = tmp_path / "root", tmp_path / "state"
    state.mkdir()
    make_files(root, 2000)
    result = run_pager(tmp_path, page_command(
        root, state, page_scan_cap=5000,
        page_time_ms=None, session_time_ms=None,
    ))
    assert result["truncation_reason"] not in ("page_time_limit", "session_time_limit")
    assert result["session_time_ms"] is None
    assert result["expires_utc"] is None


@WINDOWS_POWER_SHELL
def test_admin_cursor_has_no_session_expiry(tmp_path):
    root, state = tmp_path / "root", tmp_path / "state"
    state.mkdir()
    make_files(root, 20)
    first = run_pager(tmp_path, page_command(
        root, state, page_scan_cap=1,
        page_time_ms=None, session_time_ms=None,
    ))
    assert first["status"] == "running"
    state_file = state / f"search_{first['search_id']}.json"
    saved = json.loads(state_file.read_text(encoding="utf-8"))
    saved["created"] = "2000-01-01T00:00:00.0000000Z"
    state_file.write_text(json.dumps(saved), encoding="utf-8")
    second = run_pager(tmp_path, page_command(
        root, state, cursor=first["search_id"], page_scan_cap=1,
        page_time_ms=None, session_time_ms=None,
    ))
    assert second["ok"] is True
    assert second["truncation_reason"] == "scan_page_limit"

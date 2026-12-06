"""#45: a verified admin's legacy multi-root search keeps no wall-clock or serial
Office-parser cap of ours; a member and an unknown grade keep today's 180 s / 8.
"""
from __future__ import annotations

import asyncio
import base64
import json
import re

import pytest

from app import oracle_mesh_engine_files as engine
from app import member_grade_access as grade
from app.claw_pc_walk import PC_WALK_SLICE_MS
from padiem_ai_core.pc_tool_limits import ADMIN_LIMITS, MEMBER_LIMITS, limits_for_admin

_WALK_CONFIG = re.compile(
    r"\$config=\[Text\.Encoding\]::UTF8\.GetString\(\[Convert\]::FromBase64String\('([^']+)'\)\)")


def _walk_config(command: str) -> dict:
    match = _WALK_CONFIG.search(command)
    assert match is not None, "a walk page carries its own config"
    return json.loads(base64.b64decode(match.group(1)).decode("utf-8"))


def test_grade_table_preserves_member_and_unknown_search_budgets():
    for limits in (MEMBER_LIMITS, limits_for_admin(None), limits_for_admin(False)):
        assert limits.legacy_search_seconds == 180
        assert limits.legacy_search_max_office_files == 8
    assert ADMIN_LIMITS.legacy_search_seconds is None
    assert ADMIN_LIMITS.legacy_search_max_office_files is None


@pytest.mark.parametrize("admin", [True, False, None, "admin"])
def test_verified_grade_reaches_legacy_multi_root_command(monkeypatch, admin):
    grade._PC_TOOL_LIMITS_CACHE.clear()

    async def is_admin(request, user_id):
        assert user_id == "owner-45" and request is not None
        if admin is None:
            raise RuntimeError("authority temporarily unavailable")
        return admin

    async def workspace(*args, **kwargs):
        return "workspace-1"

    captured = {}

    async def dispatch(*args, **kwargs):
        captured.update(kwargs)
        return engine._response({
            "ok": True, "dispatch": {"dispatch_id": "dsp-45", "kind": "command"},
        })

    monkeypatch.setattr(grade, "is_model_admin", is_admin)
    monkeypatch.setattr(engine, "_dispatch_workspace_id", workspace)
    monkeypatch.setattr(engine, "dispatch_oracle_mesh_command_intent", dispatch)

    payload = {
        "run_id": "run-search-45", "op": "search", "path": ".",
        "query": "needle", "search_mode": "name", "tool_call_ref": "call-45",
    }
    response, _ = asyncio.run(engine._engine_pc_files_call_dispatch(
        object(), payload=payload, requested_mode="dispatch",
        mode="dispatch", scope_claim={"ops": ["search_name"]},
        roots=[{"label": "a", "path": "E:/approved-a"},
               {"label": "b", "path": "E:/approved-b"}],
        selected="device-45", session=object(), uid="owner-45", target={},
    ))
    assert response.status_code == 200
    command = captured["command"]
    if admin is True:
        # The admin row has no legacy clock or serial-parser cap: the search is
        # served as a walk page that ends with next_cursor and continues, so the
        # slice below bounds a console turn only, never the search itself.
        assert "$timeLimit=" not in command
        assert "$maxOffice=" not in command
        assert "$limit=50" not in command
        assert "$prefix=[int64]16777216" not in command
        assert "EnumerateFileSystemInfos().GetEnumerator()" in command
        assert "if ($scanned -ge 2000)" in command
        assert "if ($documents -ge 8)" in command
        assert "next_cursor=$next" in command
        config = _walk_config(command)
        assert (config["mode"], len(config["roots"]), config["slice_ms"]) == (
            "name", 2, PC_WALK_SLICE_MS,
        )
    else:
        # A member or unknown grade's multi-root search is the same bounded
        # walk: pages of 50 rows with next_cursor, and the grade row's totals
        # (2,000 results / 50,000 scanned / 600 s) stop it instead of ours.
        assert "function Invoke-Page" in command
        assert "next_cursor=$next" in command
        config = _walk_config(command)
        assert (config["mode"], len(config["roots"])) == ("name", 2)
        assert (config["max_results"], config["total_scan_cap"], config["session_ms"]) == (
            MEMBER_LIMITS.search_max_results, MEMBER_LIMITS.search_total_scan_cap,
            MEMBER_LIMITS.search_session_seconds * 1000,
        )
        assert config["content_max_bytes"] == MEMBER_LIMITS.search_max_content_file_bytes
        # The one-shot legacy command's own clock, row, scan and parser bounds
        # are no longer the vehicle for this grade.
        assert "$timeLimit=180" not in command
        assert "$maxOffice=8" not in command
        assert "$limit=50" not in command


def test_legacy_parser_count_and_clock_still_reject_invalid_values():
    from app.claw_pc_search_command import pc_search_command

    base = {"roots": [("a", "E:/approved-a"), ("b", "E:/approved-b")],
            "query": "needle", "mode": "name"}
    for key, bad in (("time_limit_seconds", 0),
                     ("time_limit_seconds", "unlimited"),
                     ("office_file_limit", 9),
                     ("office_file_limit", "none")):
        with pytest.raises(ValueError):
            pc_search_command(**base, **{key: bad})


def test_multi_root_content_search_admin_streams_full_documents_and_resume():
    from app.oracle_mesh_pc_walk import search_pc_page

    args = {
        "roots": [{"label": "a", "path": "E:/approved-a"},
                  {"label": "b", "path": "E:/approved-b"}],
        "query": "needle", "mode": "content",
        "owner": "owner-45", "device": "device-45",
        "legacy_device": "device-45", "request_ref": "ref-45",
    }
    admin = search_pc_page(payload={}, limits=ADMIN_LIMITS, **args)
    assert "$documentCode=" in admin
    assert "Find-DocumentMatch" in admin
    assert "$prefix=[int64]16777216" not in admin
    assert "EnumerateFileSystemInfos().GetEnumerator()" in admin
    assert "$scanned -ge 2000" in admin
    assert "$documents -ge 8" in admin
    assert "next_cursor=$next" in admin
    assert _walk_config(admin)["page_size"] == 50

    cursor = "walk_" + "a" * 32
    resumed = search_pc_page(
        payload={"cursor": cursor, "page_size": 50}, limits=ADMIN_LIMITS, **args
    )
    assert _walk_config(resumed)["cursor"] == cursor

    for member_limits in (MEMBER_LIMITS, limits_for_admin(False),
                          limits_for_admin(None), limits_for_admin("admin")):
        member = search_pc_page(payload={}, limits=member_limits, **args)
        assert "Find-DocumentMatch" in member and "next_cursor=$next" in member
        member_config = _walk_config(member)
        assert (member_config["max_results"], member_config["total_scan_cap"],
                member_config["session_ms"]) == (
            member_limits.search_max_results, member_limits.search_total_scan_cap,
            member_limits.search_session_seconds * 1000,
        )
        assert member_config["content_max_bytes"] == member_limits.search_max_content_file_bytes
        member_resume = search_pc_page(
            payload={"cursor": cursor}, limits=member_limits, **args)
        assert _walk_config(member_resume)["cursor"] == cursor


def test_deep_listing_uses_admin_cursor_and_retains_member_depth():
    from app.oracle_mesh_pc_walk import list_pc_page

    args = {"root": "E:/approved-a", "relative": "", "owner": "owner-45",
            "device": "device-45", "request_ref": "ref-list-45"}
    admin = list_pc_page(payload={"depth": 4}, limits=ADMIN_LIMITS, **args)
    assert _walk_config(admin)["depth"] == "4"
    assert "EnumerateFileSystemInfos().GetEnumerator()" in admin
    assert "next_cursor=$next" in admin
    for member_limits in (MEMBER_LIMITS, limits_for_admin(None),
                          limits_for_admin("admin")):
        with pytest.raises(ValueError, match="invalid listing page"):
            list_pc_page(payload={"depth": 4}, limits=member_limits, **args)
    assert MEMBER_LIMITS.list_max_depth == 3
    assert MEMBER_LIMITS.list_max_rows == 200
    assert MEMBER_LIMITS.list_max_offset == 10_000

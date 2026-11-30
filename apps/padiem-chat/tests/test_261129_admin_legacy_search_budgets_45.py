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


@pytest.mark.parametrize("admin", [True, False, None])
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
        config = _walk_config(command)
        assert (config["mode"], len(config["roots"]), config["slice_ms"]) == (
            "name", 2, PC_WALK_SLICE_MS,
        )
    else:
        assert "$timeLimit=180" in command
        assert "$maxOffice=8" in command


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

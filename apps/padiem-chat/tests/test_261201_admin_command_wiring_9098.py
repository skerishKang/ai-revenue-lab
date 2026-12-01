"""#9098: only a server-verified administrator emits the v2 large-selector marker."""
from __future__ import annotations

import asyncio
import json

import pytest

from app import member_grade_access as grade
from app import oracle_mesh_engine_files as engine
from app.mcp_gateway_transport import validate_tool_arguments
from padiem_ai_core.pc_tool_limits import ADMIN_LIMITS, MEMBER_LIMITS


@pytest.mark.parametrize("decision", [True, False, None, "admin", "raises"])
@pytest.mark.parametrize("selector", [
    {"path": "approved/book.pdf", "page": 1, "page_count": 23},
    {"path": "approved/sheet.xlsx", "sheet": "Data", "range": "A1:D1001"},
])
def test_signed_dispatch_requires_exact_verified_admin(monkeypatch, decision, selector):
    grade._PC_TOOL_LIMITS_CACHE.clear()
    captured = []

    async def authority(request, user_id):
        assert user_id == "owner-document-9098"
        if decision == "raises":
            raise RuntimeError("synthetic authority unavailable")
        return decision

    async def workspace(*args, **kwargs):
        return "ws-document"

    async def dispatch(*args, **kwargs):
        captured.append(kwargs)
        return engine._response({
            "ok": True, "dispatch": {"dispatch_id": "dsp_document", "kind": "command"},
        })

    monkeypatch.setattr(grade, "is_model_admin", authority)
    monkeypatch.setattr(engine, "_dispatch_workspace_id", workspace)
    monkeypatch.setattr(engine, "_pc_files_pick_root",
                        lambda roots, path: ("D:/approved", path.split("/")[-1]))
    monkeypatch.setattr(engine, "dispatch_oracle_mesh_command_intent", dispatch)

    async def run():
        return await engine._engine_pc_files_call_dispatch(
            object(), payload={
                "op": "read_chunk", "run_id": "run-document-9098",
                "tool_call_ref": "call-document-9098", **selector,
            },
            requested_mode="dispatch", mode="dispatch",
            scope_claim=None, roots=[{"label": "approved", "path": "D:/approved"}],
            selected="synthetic-device", session=object(),
            uid="owner-document-9098", target={},
        )

    response, _ = asyncio.run(run())
    if decision is True:
        assert response.status_code == 200
        assert len(captured) == 1
        command = captured[0]["command"]
        assert ";unbounded=$true" in command
        assert "PADIEM-PC-DOC/2" in command
        assert "source_limit_exceeded" not in command
    else:
        assert response.status_code == 422
        assert captured == []


def test_member_small_selection_generates_old_header_and_source_guard(monkeypatch):
    grade._PC_TOOL_LIMITS_CACHE.clear()
    captured = []

    async def authority(*args):
        return False

    async def workspace(*args, **kwargs):
        return "ws-document"

    async def dispatch(*args, **kwargs):
        captured.append(kwargs["command"])
        return engine._response({"ok": True, "dispatch": {"dispatch_id": "dsp_ok"}})

    monkeypatch.setattr(grade, "is_model_admin", authority)
    monkeypatch.setattr(engine, "_dispatch_workspace_id", workspace)
    monkeypatch.setattr(engine, "_pc_files_pick_root",
                        lambda roots, path: ("D:/approved", "book.pdf"))
    monkeypatch.setattr(engine, "dispatch_oracle_mesh_command_intent", dispatch)

    async def run():
        return await engine._engine_pc_files_call_dispatch(
            object(), payload={"op":"read_chunk", "path":"approved/book.pdf",
                               "page":1, "page_count":10, "run_id":"run-member",
                               "tool_call_ref":"call-member"},
            requested_mode="dispatch", mode="dispatch", scope_claim=None,
            roots=[], selected="synthetic-device", session=object(),
            uid="owner-member", target={},
        )

    response, _ = asyncio.run(run())
    assert response.status_code == 200
    assert len(captured) == 1
    assert ";unbounded=$true" not in captured[0]
    assert "if($size -gt [int64]20000000)" in captured[0]


def test_unknown_public_unbounded_field_is_never_a_grade():
    assert not validate_tool_arguments(
        "pc_read", {"path":"a.pdf", "page":1, "page_count":11,
                    "unbounded":True}, file_limits=ADMIN_LIMITS)
    assert not validate_tool_arguments(
        "pc_read", {"path":"a.pdf", "page":1, "page_count":11},
        file_limits=MEMBER_LIMITS)

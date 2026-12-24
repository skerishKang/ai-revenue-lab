"""One file change through the engine's real dispatch leg, with only the queue write stood in."""
from __future__ import annotations

import asyncio

from app import member_grade_access, oracle_mesh_engine_files

ROOT_DIR = "D:/문서"


def change(monkeypatch, *, admin, **payload):
    """(status, what was staged) for one write, edit, move, delete or new folder."""
    monkeypatch.setattr(member_grade_access, "_PC_TOOL_LIMITS_CACHE", {})
    captured = {}

    async def is_admin(request, uid):
        return admin

    async def workspace(request, uid, session):
        return "test-workspace"

    async def dispatch(request, **fields):
        captured.update(fields)
        return oracle_mesh_engine_files._response({"ok": True})

    monkeypatch.setattr(member_grade_access, "is_model_admin", is_admin)
    monkeypatch.setattr(oracle_mesh_engine_files, "_dispatch_workspace_id", workspace)
    monkeypatch.setattr(oracle_mesh_engine_files, "dispatch_oracle_mesh_command_intent", dispatch)
    response, _ = asyncio.run(oracle_mesh_engine_files._engine_pc_files_call_dispatch(
        object(), payload={"run_id": "write-run", "tool_call_ref": "write-call", **payload},
        requested_mode="dispatch", mode="dispatch", scope_claim={"ops": [payload["op"]]},
        roots=[{"label": "문서", "path": ROOT_DIR}], selected="device", session=object(),
        uid="verified-owner", target={}))
    return response.status_code, captured

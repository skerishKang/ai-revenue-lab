"""The shared PC command gate, mounted alone on a real local host.

Every lane that runs the owner's own command (chat_pc_command, chat_pc_drive, the PC tools) stages a
run and asks ``dispatch_oracle_mesh_command_intent``. The work lane folds that gate's refusals into one
sentence, so the host tests ask the gate itself, behind the same middleware and session, and see
which refusal it gave.
"""
from __future__ import annotations

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from kagent.p01_run_flow import create_claw_run

from app.auth_routes import current_user_id
from app.chat_pc_command import chat_pc_command_for_turn

OWNER_PC_COMMAND_PATH = "/api/orchestration/test-owner-pc-command"


async def _owner_pc_command(request: Request):
    from app.claw_memory_routes import _resolve_memory_workspace
    from app.oracle_mesh_read_return_routes import dispatch_oracle_mesh_command_intent

    raw, uid = await request.json(), current_user_id(request)
    if not uid:
        return JSONResponse({"error": {"code": "login_required"}}, status_code=401)
    user_text = raw["messages"][-1]["content"]
    command = chat_pc_command_for_turn(user_text)
    assert command, "the sentence must be the owner's own command"
    run_id = create_claw_run("padiem-chat", user_text, model_only_text=True).run_id
    await request.app.state.history_store.record_txt_pending_run(
        user_id=uid, run_id=run_id, workspace_id=await _resolve_memory_workspace(request, uid),
        user_text=user_text, conversation_id=None)
    return await dispatch_oracle_mesh_command_intent(
        request, command=command, read_only=False,
        wire={"run_id": run_id, "device_id": raw.get("device_id"), "confirmed": True})


def mount_owner_pc_command(app) -> None:
    app.router.routes.insert(0, Route(OWNER_PC_COMMAND_PATH, _owner_pc_command, methods=["POST"]))

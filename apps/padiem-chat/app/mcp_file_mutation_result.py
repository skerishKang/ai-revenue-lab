"""Verify terminal file mutations before returning any edit preview to MCP."""

from padiem_ai_core.pc_action_verification import (
    FILE_MUTATION_OPERATIONS, created_dirs_from_account, mutation_observation,
    valid_mutation_job, verify_pc_action,
)


_REFERENCE_OPERATIONS = {
    "write_file": "write", "edit_file": "edit", "move_file": "move",
    "delete_file": "delete", "mkdir": "mkdir",
}


def _reference_operation(row):
    ref = row.get("tool_request_ref")
    parts = ref.rsplit(":", 2) if isinstance(ref, str) else []
    if len(parts) == 3 and parts[0] == row.get("run_id"):
        return _REFERENCE_OPERATIONS.get(parts[1])
    return None


async def read_mcp_file_mutation_result(request, *, uid, dispatch, private):
    """Return None for other jobs after the shell reader's receipt check."""
    op = _reference_operation(private) or _reference_operation(dispatch)
    metadata = private.get("job_operation")
    metadata_op = metadata.get("op") if isinstance(metadata, dict) else None
    start_tool = private.get("_mcp_start_tool")
    source_op = start_tool.removeprefix("pc_") if isinstance(start_tool, str) else None
    if (op is None and source_op not in FILE_MUTATION_OPERATIONS
            and (not isinstance(metadata_op, str) or metadata_op not in FILE_MUTATION_OPERATIONS)):
        return None
    unavailable = {"status": "unavailable", "answer": "파일 변경 결과를 검증하지 못했습니다.",
                   "output": "", "output_ref": None, "next_offset": 0}
    if (op is None or metadata_op != op or not valid_mutation_job(metadata)
            or (start_tool is not None and start_tool != "pc_" + op)
            or private.get("tool_request_ref") != dispatch.get("tool_request_ref")
            or private.get("user_id") != uid or private.get("dispatch_id") != dispatch.get("dispatch_id")
            or private.get("run_id") != dispatch.get("run_id")):
        return unavailable

    from .mcp_gateway_shell import _read_original
    from .pc_file_exchange_routes import _write_account

    store = request.app.state.history_store
    try:
        run = await store.get_claw_run(uid, dispatch["run_id"])
        if not isinstance(run, dict) or run.get("run_id") != dispatch["run_id"]:
            return unavailable
        output = await _read_original(request, uid=uid, dispatch=dispatch, run_row=run)
        account = _write_account(output) if isinstance(output, str) else None
        verification = verify_pc_action(
            operation=op, path=metadata["path"], extra=metadata, account=account,
            state=dispatch.get("state"), termination=dispatch.get("termination"),
            exit_code=dispatch.get("exit_code"), expected_content=metadata if op == "write" else None,
        )
        verified = verification["status"] == "verified"
        observed = mutation_observation(verification=verification, account=account if verified else None,
                                        final=dispatch, dispatch_id=dispatch["dispatch_id"])
    except Exception:
        return unavailable
    status = {"verified": "completed", "failed": "failed"}.get(verification["status"], "unavailable")
    answer = {"completed": "실제 파일 결과를 검증했습니다.", "failed": "파일 변경 검증에 실패했습니다."}
    # #9124-13: a verified admin write reports the folders it made and the
    # count goes to the audit metadata; a member's missing parent has one
    # clear sentence. Paths stay root-relative, never absolute.
    created_dirs = created_dirs_from_account(account)
    extra = {}
    if created_dirs:
        extra.update({"created_dirs": created_dirs,
                      "audit": {"created_dirs_count": len(created_dirs)}})
    text = answer.get(status, unavailable["answer"])
    if verification.get("reason") == "parent_missing":
        text = "부모 폴더가 없습니다."
    return {**unavailable, **extra, "status": status, "answer": text,
            "action_verification": verification, "output": observed["output"]}

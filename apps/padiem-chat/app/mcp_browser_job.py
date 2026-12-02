"""Read an admitted browser dispatch through the shell's owner-checked job receipt."""
from padiem_ai_core.pc_browser_failure import browser_failure_answer, browser_failure_stage, failed_command_code
from padiem_ai_core.pc_browser_result import PcBrowserResultError, browser_gateway_result, browser_observation

from .claw_pc_browser_command import browser_scope_claim
from .claw_pc_browser_failure import failed_browser_code, failed_browser_dispatch
from .claw_pc_browser_routes import _browser_op, public_browser_receipt


async def read_browser_job(request, *, identity, private, dispatch):
    """Return None for another tool. A browser job never returns raw shell output."""
    references = [row.get("tool_request_ref") for row in (dispatch, private)]
    start_tool = private.get("_mcp_start_tool")
    metadata = private.get("job_operation")
    browser_hint = ((isinstance(start_tool, str) and start_tool.startswith("pc_browser"))
                    or (isinstance(metadata, dict) and str(metadata.get("op")).startswith("browser")))
    if not browser_hint and not any(isinstance(ref, str) and ref.startswith("pc_browser") for ref in references):
        return None

    job_id = private["dispatch_id"]
    base = {"job_id": job_id, "run_id": private["run_id"]}
    unavailable = {**base, "status": "unavailable", "code": "pc_browser_result_unavailable",
                   "answer": "브라우저 작업 결과를 확인하지 못했습니다."}
    op = _browser_op(dispatch)
    if (not op or dispatch.get("dispatch_id") != job_id or dispatch.get("run_id") != private["run_id"]
            or start_tool is not None and start_tool != "pc_" + op
            or references[1] is not None and references[1] != references[0]):
        return unavailable
    state = dispatch.get("state")
    if state in {"pending", "received", "store_failed"}:
        queued = state == "pending" and dispatch.get("claimed") is not True
        return {**base, "status": "queued" if queued else "running",
                "answer": "브라우저 작업이 대기 중입니다." if queued else "브라우저 작업이 실행 중입니다."}
    failed = failed_browser_dispatch(dispatch)
    if state == "failed" and not failed:
        code = failed_command_code(dispatch.get("termination"))
        return {**unavailable, "code": code, "stage": "pc_command",
                "answer": browser_failure_answer(code, "pc_command")}
    if not failed and (state != "done" or dispatch.get("termination") not in {"exited", "no_exit_code", "output_too_large"}
            or not (type(dispatch.get("exit_code")) is int and dispatch["exit_code"] == 0
                    or dispatch.get("exit_code") is None and dispatch["termination"] in {"no_exit_code", "output_too_large"})):
        return unavailable

    uid = identity["user_id"]
    store = request.app.state.history_store
    try:
        claim = await store.get_pc_run_scope(user_id=uid, run_id=private["run_id"])
        if (not isinstance(claim, dict) or claim.get("app_id") != "padiem-chat"
                or not browser_scope_claim({key: val for key, val in claim.items() if key != "app_id"})
                or op not in claim["ops"]):
            return unavailable
        # Recheck the action named by the signed dispatch, never one chosen by the result.
        action = None
        if op == "browser_act":
            if not isinstance(metadata, dict) or metadata.get("op") != op or metadata.get("action") not in ("click", "type"):
                return unavailable
            action = metadata["action"]
        if failed:
            raise PcBrowserResultError(await failed_browser_code(store, uid, dispatch, op), "browser step failed")
        receipt = await public_browser_receipt(store, uid, dispatch, op)
        observation = browser_observation(op, dispatch_id=job_id, receipt=receipt, expected_action=action)
        run = await store.get_claw_run(uid, private["run_id"])
        from .mcp_gateway_execution import _mcp_pc_tool_response
        result = await _mcp_pc_tool_response(
            browser_gateway_result(observation), browser=True, conversation_id=run["conversation_id"],
            tool_name="pc_" + op, store=store, uid=uid, device_id=private["device_id"],
            principal={"owner_id": uid, "token_id": identity["token_id"], "device_id": private["device_id"]},
        )
    except PcBrowserResultError as exc:
        stage = browser_failure_stage("pc_result" if failed else "postcondition", exc.code)
        return {**unavailable, "code": exc.code, "stage": stage,
                "answer": browser_failure_answer(exc.code, stage) or unavailable["answer"]}
    except Exception:
        return unavailable
    return {**result, **base}

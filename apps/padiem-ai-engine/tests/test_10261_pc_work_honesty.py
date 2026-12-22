"""#10261 Engine PC step honesty: no tool/no verified result is never success."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from padiem_ai_core.agent_runtime import AgentRuntimeError, AgentStepContext
from padiem_ai_core.contracts import RunStatus, ToolEvent
from padiem_ai_core.tool_runtime import ToolExecutionResult

from app.claw_pc_query_step_driver import (
    ActionGuardedPCQueryStepDriver, PC_WORK_FAILED_CODE,
)
from kagent.pc_query_adapter import PC_REQUEST_SCOPE_TOOLS


def _auth(tools):
    grants = tuple(tools)
    return SimpleNamespace(
        granted_auth_scopes=grants, externally_authorized_tools=frozenset(tools),
    )


def _driver(*, tools, model_answer="저장하도록 요청을 처리했습니다", declared=None):
    async def select_step(**kwargs):
        return {"action": "complete", "answer": model_answer}

    driver = ActionGuardedPCQueryStepDriver(select_step=select_step)
    driver.configure_request_scope(
        _auth(tools), ceiling_tool_ids=frozenset(tools), declared_plan=declared,
    )
    return driver


def _step(driver, results=(), input_text="PC에 저장해줘"):
    context = AgentStepContext.with_results(
        run_id="run_pc_honesty", step_index=max(1, len(results) + 1),
        input_text=input_text, results=tuple(results),
    )
    return asyncio.run(driver.next_step(context, object()))


def _observation(tool_id, output):
    return ToolExecutionResult(
        tool_id=tool_id, output=output,
        event=ToolEvent(tool_id=tool_id, status=RunStatus.COMPLETED),
    )


def test_write_plan_completion_without_any_tool_is_a_failure():
    driver = _driver(
        tools=PC_REQUEST_SCOPE_TOOLS["files_write"], declared="files_write",
    )
    decision = _step(driver)
    assert "저장하지 못했어요" in decision.answer
    assert "했습니다" not in decision.answer


def test_write_failure_observation_is_not_reported_as_saved():
    driver = _driver(
        tools=PC_REQUEST_SCOPE_TOOLS["files_write"], declared="files_write",
    )
    failed = _observation("claw.pc.write_file", {
        "ok": False, "op": "write", "target": "C:/Docs/notes.txt",
        "action_verification": {
            "operation": "write", "status": "failed", "reason": "target_missing",
            "path": "notes.txt",
        },
    })
    decision = _step(driver, results=(failed,))
    assert "저장하지 못했어요" in decision.answer
    assert "저장했습니다" not in decision.answer


def test_nonzero_exit_write_is_an_engine_failure():
    driver = _driver(
        tools=PC_REQUEST_SCOPE_TOOLS["files_write"], declared="files_write",
    )
    failed = _observation("claw.pc.write_file", {
        "ok": False, "op": "write", "target": "C:/Docs/notes.txt",
        "exit_code": 1, "command_failed": True,
        "action_verification": {
            "operation": "write", "status": "failed", "reason": "execution_failed",
            "path": "notes.txt",
        },
    })
    with pytest.raises(AgentRuntimeError) as exc:
        _step(driver, results=(failed,))
    assert exc.value.code == PC_WORK_FAILED_CODE


def test_verified_write_answers_with_re_read_path_and_size():
    driver = _driver(
        tools=PC_REQUEST_SCOPE_TOOLS["files_write"],
        model_answer="저장했습니다.", declared="files_write",
    )
    verified = _observation("claw.pc.write_file", {
        "ok": True, "op": "write", "target": "C:/Docs/notes.txt", "bytes": 5,
        "action_verification": {
            "operation": "write", "status": "verified",
            "path": "notes.txt", "actual_bytes": 5,
        },
    })
    decision = _step(driver, results=(verified,))
    assert decision.kind.value == "complete"
    assert "C:/Docs/notes.txt" in decision.answer
    assert "5바이트" in decision.answer
    assert "다시 읽어 확인" in decision.answer


def test_browser_plan_completion_without_tool_is_a_failure():
    driver = _driver(
        tools=PC_REQUEST_SCOPE_TOOLS["browser"],
        model_answer="페이지를 열었습니다.", declared="browser",
    )
    decision = _step(driver)
    assert "브라우저 작업을 하지 못했어요" in decision.answer
    assert "열었습니다" not in decision.answer


def test_browser_postcondition_unavailable_is_not_reported_as_success():
    driver = _driver(
        tools=PC_REQUEST_SCOPE_TOOLS["browser"],
        model_answer="페이지를 열었습니다.", declared="browser",
    )
    failed = _observation("claw.pc.browser_open", {
        "ok": False, "execution_confirmed": False,
        "action_verification": {
            "operation": "browser_open", "status": "unavailable",
            "reason": "browser_result_unavailable",
        },
    })
    decision = _step(driver, results=(failed,), input_text="PC 브라우저로 example.com 열어줘")
    assert "실제 결과를 확인하지 못했습니다" in decision.answer


def test_browser_nonzero_exit_is_an_engine_failure():
    driver = _driver(
        tools=PC_REQUEST_SCOPE_TOOLS["browser"],
        model_answer="페이지를 열었습니다.", declared="browser",
    )
    failed = _observation("claw.pc.browser_open", {
        "ok": False, "execution_confirmed": False,
        "command_failed": True, "exit_code": 1,
        "action_verification": {
            "operation": "browser_open", "status": "unavailable",
            "reason": "browser_child_bundle_invalid",
        },
    })
    with pytest.raises(AgentRuntimeError) as exc:
        _step(driver, results=(failed,), input_text="PC 브라우저로 example.com 열어줘")
    assert exc.value.code == PC_WORK_FAILED_CODE


def test_browser_verified_observation_stays_completed():
    driver = _driver(
        tools=PC_REQUEST_SCOPE_TOOLS["browser"],
        model_answer="페이지를 열었습니다.", declared="browser",
    )
    verified = _observation("claw.pc.browser_open", {
        "ok": True, "execution_confirmed": True, "state": "opened",
        "url": "https://example.com/", "title": "Example",
        "action_verification": {
            "operation": "browser_open", "status": "verified",
        },
    })
    decision = _step(
        driver, results=(verified,), input_text="PC 브라우저로 example.com 열어줘",
    )
    assert decision.kind.value == "complete"
    assert "페이지를 열었습니다." in decision.answer

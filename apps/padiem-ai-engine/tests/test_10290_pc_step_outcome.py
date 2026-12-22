"""#10290 a PC step says itself that it asks back, and a failure names its real reason."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from padiem_ai_core.agent_runtime import AgentStepContext
from padiem_ai_core.contracts import RunStatus, ToolEvent
from padiem_ai_core.tool_runtime import ToolExecutionResult

from app.claw_pc_query_step_driver import ActionGuardedPCQueryStepDriver, build_live_pc_query_driver
from kagent.pc_query_adapter import PC_REQUEST_SCOPE_TOOLS

WRITE = PC_REQUEST_SCOPE_TOOLS["files_write"]


def _run(*decisions, plan="files_write", results=()):
    """One step whose model gives these decisions in order."""
    queue = list(decisions)

    async def select_step(**kwargs):
        return queue.pop(0)

    tools = PC_REQUEST_SCOPE_TOOLS[plan]
    driver = ActionGuardedPCQueryStepDriver(select_step=select_step)
    driver.configure_request_scope(
        SimpleNamespace(granted_auth_scopes=tuple(tools),
                        externally_authorized_tools=frozenset(tools)),
        ceiling_tool_ids=frozenset(tools), declared_plan=plan,
    )
    context = AgentStepContext.with_results(
        run_id="run_pc_outcome", step_index=len(results) + 1,
        input_text="PC에 저장해줘", results=tuple(results),
    )
    return asyncio.run(driver.next_step(context, object())), driver


def _observation(tool_id, output):
    return ToolExecutionResult(
        tool_id=tool_id, output=output,
        event=ToolEvent(tool_id=tool_id, status=RunStatus.COMPLETED),
    )


def _done(answer, **extra):
    return {"action": "complete", "answer": answer, **extra}


@pytest.mark.parametrize("answer", [
    "어느 폴더에 저장할까요? 폴더 이름을 알려 주세요.",
    "확인했어요.\n어디에 저장할까요?",
])
@pytest.mark.parametrize("plan", ["files_write", "browser"])
def test_marked_question_is_shown_unchanged_whatever_its_shape(answer, plan):
    decision, driver = _run(_done(answer, needs_info=True), plan=plan)

    assert decision.answer == answer
    assert driver.pc_outcome == "needs_info"


@pytest.mark.parametrize("step", [
    _done("저장했어요"),
    _done("저장했어요. 더 필요한 게 있나요?"),
    _done("저장했어요?"),
    _done("저장했어요", needs_info=False),
    _done("저장했어요", needs_info="true"),
])
def test_unmarked_completion_without_a_tool_stays_failed(step):
    decision, driver = _run(step)

    assert driver.pc_outcome == "failed"
    assert decision.answer == "PC에 저장하지 못했어요. 다시 시도해 주세요."


def test_question_after_a_lookup_is_kept_with_the_mark():
    listed = _observation("claw.pc.list_files", {"ok": True, "op": "list", "entries": []})
    decision, driver = _run(
        _done("같은 이름의 폴더가 두 개예요. 어디에 저장할지 알려 주세요.", needs_info=True),
        results=(listed,),
    )

    assert driver.pc_outcome == "needs_info"
    assert decision.answer.startswith("같은 이름의 폴더가 두 개예요.")


@pytest.mark.parametrize("plan", ["files_write", "browser"])
def test_the_model_is_told_how_to_mark_a_question(plan):
    prompts = []

    class _Client:
        async def execute(self, request, *args, **kwargs):
            prompts.append(str(request))
            raise RuntimeError("stop after the prompt")

    driver = build_live_pc_query_driver(
        b14_client=_Client(), model_id="example-a/alpha",
        tool_arguments={"browser": {}} if plan == "browser" else {"files_edit": {}},
    )
    tools = PC_REQUEST_SCOPE_TOOLS[plan]
    driver.configure_request_scope(
        SimpleNamespace(granted_auth_scopes=tuple(tools),
                        externally_authorized_tools=frozenset(tools)),
        ceiling_tool_ids=frozenset(tools), declared_plan=plan,
    )
    context = AgentStepContext.with_results(
        run_id="run_pc_prompt", step_index=1, input_text="PC에 저장해줘", results=())
    with pytest.raises(Exception):
        asyncio.run(driver.next_step(context, object()))

    assert prompts and "needs_info" in prompts[0]


@pytest.mark.parametrize("stage,reason,words", [
    ("pc_path_not_found", "path_not_found", "그 경로를 찾지 못했어요"),
    ("pc_file_arguments_invalid", "arguments_invalid", "파일 이름이나 위치가 올바르지 않아"),
    ("pc_chunk_arguments_invalid", "arguments_invalid", "파일 이름이나 위치가 올바르지 않아"),
    ("pc_files_search_invalid", "search_invalid", "찾을 말이 올바르지 않아"),
    ("pc_files_root_unavailable", "root_unavailable", "폴더 정보를 읽지 못했어요"),
])
def test_a_refusal_that_is_not_a_permission_names_its_own_reason(stage, reason, words):
    refused = _observation("claw.pc.write_file", {"ok": False, "stage": stage, "hint": ""})
    decision, driver = _run(_done("저장했어요"), results=(refused,))

    assert driver.pc_outcome == "failed"
    assert driver.pc_failure_reason == reason
    assert words in decision.answer and "권한" not in decision.answer


def test_a_missing_folder_found_while_looking_is_the_reason_nothing_was_saved():
    refused = _observation(
        "claw.pc.list_files", {"ok": False, "stage": "pc_path_not_found", "hint": ""})
    decision, driver = _run(_done("저장했어요"), results=(refused,))

    assert driver.pc_outcome == "failed"
    assert "그 경로를 찾지 못했어요" in decision.answer


def test_an_unknown_refusal_is_a_plain_failure_not_a_missing_permission():
    refused = _observation(
        "claw.pc.write_file", {"ok": False, "stage": "pc_files_denied", "hint": ""})
    decision, driver = _run(_done("저장했어요"), results=(refused,))

    assert driver.pc_outcome == "failed"
    assert decision.answer == "PC에 저장하지 못했어요. 다시 시도해 주세요."


@pytest.mark.parametrize("tool,operation,status,cause,reason,words", [
    ("claw.pc.delete_file", "delete", "failed", "backup_missing",
     "change_incomplete", "원본 삭제는 확인했지만 백업을 찾지 못했습니다"),
    ("claw.pc.move_file", "move", "failed", "source_remaining",
     "change_incomplete", "이동이 완료되지 않았습니다"),
    ("claw.pc.write_file", "write", "unavailable", "evidence_missing",
     "result_unverified", "저장 결과를 확인하지 못했습니다"),
])
def test_an_unverified_change_tells_what_was_measured(
        tool, operation, status, cause, reason, words):
    seen = _observation(tool, {"ok": True, "op": operation, "action_verification": {
        "operation": operation, "status": status, "reason": cause, "path": "notes.txt"}})
    decision, driver = _run(_done("다 됐어요"), results=(seen,))

    assert driver.pc_outcome == "failed" and driver.pc_failure_reason == reason
    assert words in decision.answer
    assert "저장하지 못했어요" not in decision.answer and "다 됐어요" not in decision.answer


@pytest.mark.parametrize("stage", ["pc_files_path_invalid", "pc_scope_denied"])
def test_a_real_permission_refusal_stays_forbidden(stage):
    refused = _observation("claw.pc.write_file", {"ok": False, "stage": stage, "hint": ""})
    decision, driver = _run(_done("저장했어요"), results=(refused,))

    assert driver.pc_outcome == "forbidden"
    assert "권한이 없어요" in decision.answer


@pytest.mark.parametrize("bad", [
    "not an object",
    {"action": "tool", "tool_id": "claw.pc.write_file", "arguments": {"path": 3}},
    {"action": "complete", "answer": ""},
    {"action": "tool", "tool_id": None, "arguments": {}},
])
def test_two_malformed_steps_are_a_failure_not_a_missing_permission(bad):
    decision, driver = _run(bad, bad)

    assert driver.pc_outcome == "failed"
    assert driver.pc_failure_reason == "step_invalid"
    assert "권한" not in decision.answer


def test_a_tool_outside_the_scope_chosen_twice_is_forbidden():
    outside = {"action": "tool", "tool_id": "claw.pc.browser_open",
               "arguments": {"url": "https://example.com/"}}
    decision, driver = _run(outside, outside)

    assert driver.pc_outcome == "forbidden"
    assert decision.answer == "이 PC 작업을 할 권한이 없어요."


def test_the_deployed_service_bodies_carry_the_outcome_and_reason():
    from app.execution_admission_service import AdmissionBoundOrchestrationEngineService as Admitted
    from app.orchestration_identity_service import IdentityBoundOrchestrationEngineService as Identity

    result = SimpleNamespace(to_public_dict=lambda: {"execution": {}}, approval_pause=None)
    for outcome, reason, expected in (
            ("needs_info", None, {"pc_outcome": "needs_info"}),
            ("failed", "path_not_found",
             {"pc_outcome": "failed", "pc_failure_reason": "path_not_found"}),
            ("failed", "raw model words", {"pc_outcome": "failed"})):
        request = SimpleNamespace(agent_step_driver=SimpleNamespace(
            pc_outcome=outcome, pc_failure_reason=reason))
        for service in (Admitted, Identity):
            body = asyncio.run(service._identity_orchestration_body(
                object.__new__(service), result, request=request))
            assert body == {"execution": {}, **expected}

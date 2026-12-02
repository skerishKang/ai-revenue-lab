"""A browser step the PC refused ends with exit code 1 and the queue state
"failed". The caller must still learn where it stopped and why, from the PC's
own answer, and the step is never dispatched twice.
"""
import asyncio
import json

import pytest

from app.pc_gateway_action import PcGatewayAction
from tests.test_pc_browser_execution_3782 import BrowserPC, RefusedResponse, Response, URL, make, scope  # noqa: F401


class FailedStepPC(BrowserPC):
    """The real shape: the child's refusal exits 1, so the step is "failed"."""

    def __init__(self, output, *, result_error=None, termination="exited"):
        super().__init__()
        self.output, self.result_error, self.termination = output, result_error, termination

    async def fetch(self, request):
        payload = json.loads(request.body)
        if payload["mode"] not in ("command_status", "result"):
            return await super().fetch(request)
        self.calls.append(payload)
        row, _ = self.rows[payload["dispatch_id"]]
        if payload["mode"] == "command_status":
            ended = {"termination": self.termination, "exit_code": 1 if self.termination == "exited" else None}
            return Response({"ok": True, "dispatch": {**row, "state": "failed", **ended}})
        if self.result_error is not None:
            return RefusedResponse(503, {"ok": False, "error": {"code": self.result_error}})
        return Response({"ok": True, "dispatch": {**row, "state": "failed", "termination": "exited",
                                                  "exit_code": 1, "output": self.output}})


def refusal(code):
    return json.dumps({"ok": "false", "code": code, "request_id": "r"})


def gateway_answer(observation, tool="claw.pc.browser_open"):
    action = PcGatewayAction({"version": 1, "source": "mcp", "request_id": "request",
                              "token_id": "token", "tool_id": tool, "arguments": {"url": URL}})
    action.decision([])
    return json.loads(action.decision([{"tool_id": tool, "output": observation}])["answer"])


@pytest.mark.asyncio
@pytest.mark.parametrize("code,stage", [
    ("browser_child_missing", "pc_runtime"),
    ("browser_child_no_answer", "pc_runtime"),
    ("browser_unavailable", "pc_browser"),
    ("browser_url_rejected", "pc_browser"),
])
async def test_failed_step_returns_the_pc_reason_and_stage(scope, code, stage):
    pc = FailedStepPC(refusal(code))
    result = await asyncio.wait_for(make(pc, "browser_open")({"url": URL}), timeout=5)
    assert result["execution_confirmed"] is False
    assert result["dispatch_id"] == next(iter(pc.rows))
    assert result["action_verification"]["reason"] == code
    assert result["action_verification"]["stage"] == stage
    assert "browser_url" not in scope
    # One dispatch only: a failed step is read, never replayed.
    assert [p["mode"] for p in pc.calls].count("dispatch") == 1
    answer = gateway_answer(result)
    assert answer["status"] == "unavailable"
    assert answer["code"] == code and answer["stage"] == stage
    assert answer["answer"] != "브라우저 작업 결과를 확인하지 못했습니다."


@pytest.mark.asyncio
async def test_not_installed_answer_says_the_tool_is_not_ready(scope):
    result = await make(FailedStepPC(refusal("browser_child_missing")), "browser_open")({"url": URL})
    answer = gateway_answer(result)
    assert "설치되어 있지 않" in answer["answer"] and "준비되지 않" in answer["answer"]


@pytest.mark.asyncio
@pytest.mark.parametrize("output", ["\r\n", "", "not json"])
async def test_failed_step_without_a_child_answer_is_named(scope, output):
    result = await make(FailedStepPC(output), "browser_open")({"url": URL})
    assert result["action_verification"]["reason"] == "browser_child_no_answer"
    assert result["action_verification"]["stage"] == "pc_runtime"


@pytest.mark.asyncio
async def test_chat_naming_the_missing_answer_keeps_that_reason(scope):
    pc = FailedStepPC(None, result_error="browser_child_no_answer")
    result = await make(pc, "browser_open")({"url": URL})
    assert result["action_verification"]["reason"] == "browser_child_no_answer"
    assert result["action_verification"]["stage"] == "pc_runtime"


@pytest.mark.asyncio
async def test_success_answer_beside_a_failed_exit_is_never_a_success(scope):
    success = json.dumps({"ok": "true", "result": {"state": "opened", "url": URL, "title": "Example Domain"}})
    result = await make(FailedStepPC(success), "browser_open")({"url": URL})
    assert result["execution_confirmed"] is False
    assert result["action_verification"]["status"] == "unavailable"
    assert "browser_url" not in scope


@pytest.mark.asyncio
async def test_pc_without_python_is_named_from_a_done_step(scope):
    class NoPythonPC(BrowserPC):
        async def fetch(self, request):
            response = await super().fetch(request)
            if json.loads(request.body)["mode"] == "result":
                data = json.loads(await response.text())
                # No native program ran, so the console reports no exit code.
                data["dispatch"].update(termination="no_exit_code", exit_code=None,
                                        output=refusal("browser_runtime_missing"))
                return Response(data)
            return response

    result = await make(NoPythonPC(), "browser_open")({"url": URL})
    assert result["action_verification"]["reason"] == "browser_runtime_missing"
    assert result["action_verification"]["stage"] == "pc_runtime"
    assert "Python" in gateway_answer(result)["answer"]


@pytest.mark.asyncio
async def test_step_the_pc_never_finished_names_how_it_ended(scope):
    pc = FailedStepPC(None, termination="skipped_turn_ended")
    result = await make(pc, "browser_open")({"url": URL})
    assert result["action_verification"]["reason"] == "pc_command_skipped_turn_ended"
    assert result["action_verification"]["stage"] == "pc_command"
    assert "result" not in [p["mode"] for p in pc.calls]
    assert gateway_answer(result)["stage"] == "pc_command"


@pytest.mark.asyncio
async def test_each_stop_names_its_own_stage(scope):
    class RefusedPC(BrowserPC):
        async def fetch(self, request):
            if json.loads(request.body)["mode"] == "dispatch":
                return RefusedResponse(403, {"ok": False, "error": {"code": "oracle_mesh_command_unverified"}})
            return await super().fetch(request)

    refused = await make(RefusedPC(), "browser_open")({"url": URL})
    assert refused["action_verification"]["stage"] == "dispatch"
    assert gateway_answer(refused)["code"] == "oracle_mesh_command_unverified"
    no_page = await make(BrowserPC(), "browser_read")({})
    assert no_page["action_verification"]["stage"] == "server"
    assert no_page["action_verification"]["reason"] == "browser_not_running"

"""#48: Chat producer -> compiled Core plan -> Engine driver ceiling -> edit dispatch."""
from __future__ import annotations

import asyncio
import base64
import json
from unittest.mock import Mock

from app import claw_pc_query_step_driver as driver
from app import pc_file_handler, pc_file_result

from app.orchestration_service import OrchestrationEngineService, _parse_agent_plan
from app.claw_pc_query_step_driver import _PC_STEP_ARGUMENT_KEYS
from kagent.pc_query_adapter import (
    PC_REQUEST_SCOPE_TOOLS, pc_query_agent_definition, pc_query_agent_policy,
    pc_query_registry_entries,
)
from padiem_ai_core.agent_profile_adapter import compile_agent_profile
from padiem_ai_core.agent_planner import validate_agent_plan
from padiem_ai_core.orchestration import OrchestrationRequest
from padiem_ai_core.execution_runtime import ExecutionRequest
from padiem_ai_core.contracts import AgentProfile
from padiem_ai_core import ExecutionContext

from tests.test_261129_pc_edit_chat_engine_route_48 import _edit_plan_and_hint


AGENT = "agent:padiem:chat-pc-query@1"
EDIT = "claw.pc.edit_file"


def test_pc_tool_contract_all_names_match_four_gates():
    definition = pc_query_agent_definition(AGENT)
    policy = pc_query_agent_policy()
    bindings = {b.runtime_tool_id: b.canonical_tool_id for b in policy.tool_bindings}
    registry = {entry.canonical_tool_id for entry in pc_query_registry_entries()}
    allowed = set(definition.allowed_tool_ids)
    scoped = set().union(*PC_REQUEST_SCOPE_TOOLS.values())
    operation = {
        "list_files": "list", "read_file": "read", "write_file": "write",
        "edit_file": "edit", "move_file": "move", "delete_file": "delete",
        "mkdir": "mkdir",
    }
    for tool in scoped:
        assert tool in bindings, ("policy", tool)
        assert bindings[tool] in registry, ("registry", tool)
        assert bindings[tool] in allowed, ("allowed_tool_ids", tool)
        operation_name = operation.get(tool.removeprefix("claw.pc."))
        if operation_name:
            assert operation_name in _PC_STEP_ARGUMENT_KEYS, ("driver", tool)


def test_real_chat_to_core_to_engine_attach_to_edit_decision(monkeypatch):
    raw_plan, hint = _edit_plan_and_hint()
    plan = _parse_agent_plan(raw_plan)
    OrchestrationEngineService._validate_pc_plan_tool_arguments(plan, hint)

    definition = pc_query_agent_definition(AGENT)
    compiled = compile_agent_profile(definition, pc_query_agent_policy())
    validate_agent_plan(plan, definition=definition, compiled_profile=compiled)
    assert EDIT in compiled.runtime_profile.allowed_tools

    configured = {}
    fake_driver = Mock()
    fake_driver.configure_request_scope.side_effect = (
        lambda *args, **kwargs: configured.update(kwargs)
    )
    captured = {}

    def factory(*args, **kwargs):
        captured["arguments"] = kwargs["tool_arguments"]
        return fake_driver

    service = OrchestrationEngineService.__new__(OrchestrationEngineService)
    service._pc_query_step_driver_factory = factory
    profile = AgentProfile(
        id="fixture-agent", title="Fixture", description="Fixture for PC edit",
        system_instruction=None, task_type="general", optimize_for="balanced",
        max_tokens=None, model_policy={"model": "fixture-model"},
    )
    exec_req = ExecutionRequest(agent=profile, messages=({"role": "user", "content": "edit notes"},), trace_id="fixture-48")
    request = OrchestrationRequest(
        execution_request=exec_req, context=ExecutionContext(trace_id="fixture-48"), app_id="padiem-chat",
        subject_id="fixture-owner", agent_plan=plan,
        tool_arguments=hint,
    )
    attached = service._attach_pc_query_step_driver(
        app_id="padiem-chat", orch_req=request, exec_req=exec_req,
        pc_gateway={"version": 1},
    )
    assert isinstance(attached, OrchestrationRequest)
    assert attached.agent_step_driver is fake_driver
    assert captured["arguments"] == hint
    assert configured["ceiling_tool_ids"] == frozenset({EDIT})

    # The same admitted plan now reaches an actual Engine edit dispatch request.
    selection = driver.StructuredPCQueryStepDriver(select_step=lambda **_: None)
    selection._allowed_tool_ids = configured["ceiling_tool_ids"]
    edit_args = {"path": "notes.txt", "old_text": "before",
                 "new_text": "after", "replace_all": False}
    invocation = selection._decision({
        "action": "tool", "tool_id": EDIT, "arguments": edit_args,
    }, []).invocation
    assert invocation.tool_id == EDIT
    sent = []

    async def normalize(path, **kwargs):
        return path, ()

    async def signed(**kwargs):
        sent.append((kwargs["mode"], kwargs.get("payload")))
        if kwargs["mode"] == "dispatch":
            return {"dispatch": {"dispatch_id": "dsp_" + "e" * 32,
                                 "run_id": "run_pc_edit_48", "kind": "command"}}
        if kwargs["mode"] == "command_status":
            return {"dispatch": {"dispatch_id": "dsp_" + "e" * 32,
                                 "run_id": "run_pc_edit_48",
                                 "kind": "command", "state": "done"}}
        account = {"op": "edit", "ok": False, "reason": "edit_not_found",
                   "verification": {"version": 1, "status": "observed",
                                    "source_exists": True, "target_exists": True,
                                    "target_is_file": True}}
        encoded = base64.b64encode(json.dumps(account).encode()).decode()
        return {"dispatch": {"dispatch_id": "dsp_" + "e" * 32,
                             "run_id": "run_pc_edit_48", "kind": "command",
                             "output": driver.PC_WRITE_ACCOUNT_PREFIX + encoded,
                             "termination": "no_exit_code", "exit_code": None}}

    async def no_sleep(seconds):
        return None

    monkeypatch.setattr(pc_file_handler, "_pc_normalize_path", normalize)
    monkeypatch.setattr(pc_file_handler, "_signed_files_call", signed)
    monkeypatch.setattr(pc_file_result, "_signed_files_call", signed)
    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    owner = ("subject", "run_pc_edit_48", "padiem-chat", "dev_" + "a" * 32)
    token = driver._PC_QUERY_OWNER.set(owner)
    try:
        handler = driver._make_pc_file_handler(
            tool_id=EDIT, op="edit", service=object(),
            request_factory=lambda *a, **kw: None, secret="fixture",
        )
        result = asyncio.run(handler(invocation.arguments))
    finally:
        driver._PC_QUERY_OWNER.reset(token)
    assert result["ok"] is False
    assert [mode for mode, payload in sent] == [
        "dispatch", "command_status", "result",
    ]
    assert sent[0][1]["op"] == "edit"
    assert sent[0][1]["old_text"] == "before"

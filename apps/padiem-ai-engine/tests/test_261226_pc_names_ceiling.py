"""드라이브 보기와 폴더 목록 보기의 상한은 Chat이 고른 이름 보기 차례에서만 함께 열린다."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from kagent.pc_query_adapter import (
    PC_CHAT_WRITE_TOOL_IDS, PC_NAMES_TOOL_IDS, PC_QUERY_RUN_SCOPE, PC_REQUEST_SCOPE_TOOLS,
    StructuredPCQueryStepDriver, pc_query_authorization,
)

from app.orchestration_service import OrchestrationEngineService, _parse_agent_plan
from padiem_ai_core import ExecutionContext
from padiem_ai_core.contracts import AgentProfile
from padiem_ai_core.execution_runtime import ExecutionRequest
from padiem_ai_core.orchestration import OrchestrationRequest

CHAT, CLAW = ("padiem-chat", "agent:padiem:chat-pc-query@1"), ("b54-padiem-claw", "agent:padiem:claw-pc-query@1")
NAMES = {"query_drives": ("query_drives",), "files_list": ("list_files",)}
OTHERS = {"files": ("list_files", "read_file"), "files_write": ("write_file", "move_file", "delete_file"),
          "files_edit": ("edit_file",), "browser": ("browser_open", "browser_read", "browser_screenshot", "browser_act")}


def ceiling(product, steps, **options):
    seen = {}
    service = OrchestrationEngineService.__new__(OrchestrationEngineService)
    service._pc_query_step_driver_factory = lambda *_args, **_named: SimpleNamespace(
        configure_request_scope=lambda *_args, **named: seen.update(named),
        configure_gateway=lambda _value: None)
    profile = AgentProfile(id="fixture", title="t", description="d", system_instruction=None, task_type="general",
                           optimize_for="balanced", max_tokens=None, model_policy={"model": "m"})
    asked = ExecutionRequest(agent=profile, messages=({"role": "user", "content": "q"},), trace_id="t-1")
    app_id, agent_id = product
    attached = service._attach_pc_query_step_driver(app_id=app_id, exec_req=asked, orch_req=OrchestrationRequest(
        execution_request=asked, context=ExecutionContext(trace_id="t-1"), app_id=app_id, subject_id="owner",
        agent_plan=_parse_agent_plan({"agent_id": agent_id, "steps": [
            {"step_id": step, "tool_id": "claw.pc." + step, "objective": "o"} for step in steps]})), **options)
    assert isinstance(attached, OrchestrationRequest), attached
    return seen["ceiling_tool_ids"]


@pytest.mark.parametrize("scope", NAMES)
def test_only_a_chat_names_turn_carries_both(scope):
    own = PC_REQUEST_SCOPE_TOOLS[scope]
    assert ceiling(CHAT, NAMES[scope]) == PC_NAMES_TOOL_IDS
    assert ceiling(CLAW, NAMES[scope]) == own
    assert ceiling(CHAT, NAMES[scope], declared_plan=scope) == own
    assert ceiling(CHAT, NAMES[scope], pc_gateway={"version": 1}) == own


@pytest.mark.parametrize("scope", OTHERS)
def test_every_other_turn_keeps_its_own_ceiling(scope):
    expected = PC_CHAT_WRITE_TOOL_IDS if scope == "files_write" else PC_REQUEST_SCOPE_TOOLS[scope]
    assert ceiling(CHAT, OTHERS[scope]) == expected
    assert ceiling(CLAW, OTHERS[scope]) == PC_REQUEST_SCOPE_TOOLS[scope]


def test_names_are_the_drives_and_what_a_folder_holds():
    assert PC_NAMES_TOOL_IDS == {"claw.pc.query_drives", "claw.pc.list_files", "claw.pc.search_files"}


@pytest.mark.parametrize("plan", sorted(set(PC_REQUEST_SCOPE_TOOLS) - {"none"}))
def test_whatever_is_asked_a_names_turn_admits_names_or_nothing(plan):
    grants = pc_query_authorization("padiem-chat", SimpleNamespace(runtime_profile=SimpleNamespace(id="agent")))
    driver = StructuredPCQueryStepDriver(select_step=None)
    run = PC_QUERY_RUN_SCOPE.set({})
    driver.configure_request_scope(grants, ceiling_tool_ids=PC_NAMES_TOOL_IDS)
    driver._admit_request_scope({"plan": plan})
    claim = driver.scope_state["claim"]
    assert claim["admitted"] in ("files_list", "files_search", "none")
    assert driver._allowed_tool_ids <= PC_NAMES_TOOL_IDS and set(claim["ops"]) <= {"list", "search_name"}
    # What was admitted first is not widened by configuring the same run again.
    admitted = driver._allowed_tool_ids
    driver.configure_request_scope(grants, ceiling_tool_ids=PC_NAMES_TOOL_IDS)
    PC_QUERY_RUN_SCOPE.reset(run)
    assert driver._allowed_tool_ids == admitted


def test_a_missing_grant_never_opens_the_other_half():
    grants = pc_query_authorization("padiem-chat", SimpleNamespace(runtime_profile=SimpleNamespace(id="agent")))
    without = SimpleNamespace(granted_auth_scopes=tuple(
        scope for scope in grants.granted_auth_scopes if scope != "claw.pc.query_drives"),
        externally_authorized_tools=grants.externally_authorized_tools)
    driver = StructuredPCQueryStepDriver(select_step=None)
    driver.configure_request_scope(without, ceiling_tool_ids=PC_NAMES_TOOL_IDS)
    driver._admit_request_scope({"plan": "files_list"})
    assert driver._allowed_tool_ids == PC_REQUEST_SCOPE_TOOLS["files_list"]

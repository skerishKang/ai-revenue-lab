"""Chat 쓰기 계획의 상한은 목록·읽기·이름 찾기를 포함하고 다른 길은 그대로다."""
from __future__ import annotations

from types import SimpleNamespace

from kagent.pc_query_adapter import (
    PC_CHAT_WRITE_TOOL_IDS, PC_LIST_FILES_TOOL_ID, PC_MOVE_FILE_TOOL_ID,
    PC_READ_FILE_TOOL_ID, PC_REQUEST_SCOPE_TOOLS, PC_SEARCH_FILES_TOOL_ID,
    PC_WRITE_FILE_TOOL_ID, StructuredPCQueryStepDriver, pc_query_authorization,
)

from app.orchestration_service import OrchestrationEngineService, _parse_agent_plan
from padiem_ai_core import ExecutionContext
from padiem_ai_core.contracts import AgentProfile
from padiem_ai_core.execution_runtime import ExecutionRequest
from padiem_ai_core.orchestration import OrchestrationRequest

CHAT = ("padiem-chat", "agent:padiem:chat-pc-query@1")
CLAW = ("b54-padiem-claw", "agent:padiem:claw-pc-query@1")
WRITE = ("write_file", "move_file", "delete_file")
MKDIR = ("mkdir",)
EDIT = ("edit_file",)


def _ceiling(product, steps):
    seen = {}
    service = OrchestrationEngineService.__new__(OrchestrationEngineService)
    service._pc_query_step_driver_factory = lambda *_args, **_named: SimpleNamespace(
        configure_request_scope=lambda *_args, **named: seen.update(named),
        configure_gateway=lambda _value: None)
    profile = AgentProfile(id="fixture", title="t", description="d", system_instruction=None,
                           task_type="general", optimize_for="balanced", max_tokens=None,
                           model_policy={"model": "m"})
    asked = ExecutionRequest(agent=profile, messages=({"role": "user", "content": "q"},),
                             trace_id="t-1")
    app_id, agent_id = product
    attached = service._attach_pc_query_step_driver(
        app_id=app_id, exec_req=asked,
        orch_req=OrchestrationRequest(
            execution_request=asked, context=ExecutionContext(trace_id="t-1"),
            app_id=app_id, subject_id="owner",
            agent_plan=_parse_agent_plan({"agent_id": agent_id, "steps": [
                {"step_id": step, "tool_id": "claw.pc." + step, "objective": "o"}
                for step in steps]})),
    )
    assert isinstance(attached, OrchestrationRequest), attached
    return seen["ceiling_tool_ids"]


def test_chat_write_plan_ceiling_adds_list_read_and_name_search():
    ceiling = _ceiling(CHAT, WRITE)
    assert ceiling == PC_CHAT_WRITE_TOOL_IDS
    assert {PC_LIST_FILES_TOOL_ID, PC_READ_FILE_TOOL_ID, PC_SEARCH_FILES_TOOL_ID,
            PC_WRITE_FILE_TOOL_ID, PC_MOVE_FILE_TOOL_ID} <= ceiling
    assert ceiling == PC_REQUEST_SCOPE_TOOLS["files_write"] | {
        PC_LIST_FILES_TOOL_ID, PC_READ_FILE_TOOL_ID, PC_SEARCH_FILES_TOOL_ID}


def test_other_products_and_other_plans_keep_their_ceiling():
    assert _ceiling(CLAW, WRITE) == PC_REQUEST_SCOPE_TOOLS["files_write"]
    assert _ceiling(CHAT, MKDIR) == PC_REQUEST_SCOPE_TOOLS["files_write"]
    assert _ceiling(CHAT, EDIT) == PC_REQUEST_SCOPE_TOOLS["files_edit"]
    assert _ceiling(CLAW, MKDIR) == PC_REQUEST_SCOPE_TOOLS["files_write"]


def test_chat_write_claim_names_the_read_ops_it_was_admitted_for():
    grants = pc_query_authorization("padiem-chat", SimpleNamespace(
        runtime_profile=SimpleNamespace(id="agent")))
    driver = StructuredPCQueryStepDriver(select_step=None)
    driver.configure_request_scope(
        grants, ceiling_tool_ids=PC_CHAT_WRITE_TOOL_IDS, declared_plan="files_write")
    driver._admit_request_scope({})
    claim = driver.scope_state["claim"]
    assert claim["admitted"] == "files_write"
    assert set(claim["ops"]) == {"list", "read", "read_chunk", "search_name", "write", "move", "delete", "mkdir"}
    # Without the read grants the same declaration admits the write ops only.
    write_only = SimpleNamespace(
        app_id="padiem-chat",
        granted_auth_scopes=tuple(sorted(PC_REQUEST_SCOPE_TOOLS["files_write"])),
        externally_authorized_tools=PC_REQUEST_SCOPE_TOOLS["files_write"],
    )
    narrow = StructuredPCQueryStepDriver(select_step=None)
    narrow.configure_request_scope(
        write_only, ceiling_tool_ids=PC_CHAT_WRITE_TOOL_IDS, declared_plan="files_write")
    narrow._admit_request_scope({})
    assert narrow.scope_state["claim"]["admitted"] == "files_write"
    assert set(narrow.scope_state["claim"]["ops"]) == {"write", "move", "delete", "mkdir"}

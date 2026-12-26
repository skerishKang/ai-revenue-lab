"""Chat이 넘기는 첫 단계는 Chat의 PC 계획에서 읽기 하나뿐이고, 엔진의 규칙을 넓히지 않는다."""
from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest
from padiem_ai_core.pc_first_decision import FIRST_DECISION_ARGUMENTS, parse_pc_first_decision

from app.claw_pc_query_step_driver import ActionGuardedPCQueryStepDriver
from app.orchestration_idempotency_service import _initial_execution_fingerprint
from app.orchestration_service import _validated_pc_first_decision
from app.service import ServiceContractError
from kagent.pc_query_adapter import PC_NAMES_TOOL_IDS, PC_REQUEST_SCOPE_TOOLS

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "clients" / "python"))
from padiem_ai_engine_client import PadiemAiEngineClientError, client  # noqa: E402

LIST = {"tool_id": "claw.pc.list_files", "arguments": {"path": "D:"}}
PLAIN = {"pc": "DESK-01 · 사무실", "language": "ko"}
PLAN = {"agent_id": "agent:padiem:chat-pc-query@1", "steps": [
    {"step_id": "list_files", "tool_id": "claw.pc.list_files", "objective": "o"}]}


def payload(**more):
    return {"app_id": "padiem-chat", "agent_plan": PLAN, "pc_first_decision": LIST, **more}


BAD = [
    None, "D:", {}, {**LIST, "action": "tool"}, {"tool_id": "claw.pc.list_files"},
    {"tool_id": "claw.pc.list_files", "arguments": {}}, {"tool_id": "claw.pc.list_files", "arguments": {"path": ""}},
    {"tool_id": "claw.pc.list_files", "arguments": {"path": "D:", "depth": 3}},
    {"tool_id": "claw.pc.list_files", "arguments": {"path": "D:\n"}}, {"tool_id": ["claw.pc.list_files"], "arguments": {"path": "D:"}},
    {"tool_id": "claw.pc.query_drives", "arguments": {"device_id": "node//x"}},
    {"tool_id": "claw.pc.read_file", "arguments": {"path": "D:/a.txt"}, "plain": PLAIN},
    *({**LIST, "plain": plain} for plain in (
        None, True, {}, {"pc": "a"}, {**PLAIN, "language": "fr"}, {**PLAIN, "language": ["ko"]}, {**PLAIN, "pc": " "},
        {**PLAIN, "pc": "a\nb"}, {**PLAIN, "answer": "x"})),
    *({"tool_id": "claw.pc." + tool, "arguments": {"path": "D:/a"}} for tool in (
        "write_file", "edit_file", "move_file", "delete_file", "mkdir", "browser_open", "batch", "start_job",
        "search_contents", "read_file_chunk")),
]


@pytest.mark.parametrize("value", BAD, ids=repr)
def test_only_a_closed_read_step_is_taken_on_either_side(value):
    with pytest.raises(ValueError):
        parse_pc_first_decision(value)
    with pytest.raises(ServiceContractError):
        _validated_pc_first_decision(payload(pc_first_decision=value))
    with pytest.raises(PadiemAiEngineClientError):
        client._pc_first_decision(payload(pc_first_decision=value), "padiem-chat")


@pytest.mark.parametrize("more", [
    {"app_id": "b54-padiem-claw"}, {"declared_plan": "files_list"}, {"pc_tools": {}}, {"pc_gateway": {}},
    {"agent_plan": None}, {"agent_plan": {**PLAN, "agent_id": "agent:padiem:claw-pc-query@1"}}], ids=repr)
def test_no_other_request_carries_one(more):
    with pytest.raises(ServiceContractError):
        _validated_pc_first_decision(payload(**more))
    with pytest.raises(PadiemAiEngineClientError):
        client._pc_first_decision(payload(**more), more.get("app_id", "padiem-chat"))


def test_the_two_sides_agree_and_absent_stays_absent():
    assert client._PC_FIRST_DECISION_ARGUMENTS == FIRST_DECISION_ARGUMENTS
    assert client._pc_first_decision(payload(), "padiem-chat") == _validated_pc_first_decision(payload()) == LIST
    assert _validated_pc_first_decision({"app_id": "padiem-chat", "agent_plan": PLAN}) is None
    plain = payload(pc_first_decision={**LIST, "plain": PLAIN})
    assert client._pc_first_decision(plain, "padiem-chat") == _validated_pc_first_decision(plain) == {**LIST, "plain": PLAIN}


def test_another_first_step_is_another_request():
    record = Path(__file__).with_name("fixtures") / "5015_chat_pc_engine_payloads.json"
    base = json.loads(record.read_text(encoding="utf-8"))["files"]
    prints = {_initial_execution_fingerprint(one) for one in (
        base, {**base, "pc_first_decision": LIST},
        {**base, "pc_first_decision": {**LIST, "arguments": {"path": "E:"}}},
        {**base, "pc_first_decision": {**LIST, "plain": PLAIN}})}
    assert len(prints) == 4 and None not in prints


@pytest.mark.parametrize("ceiling, taken", [
    (PC_NAMES_TOOL_IDS, {"query_drives", "list_files", "search_files"}),
    (PC_REQUEST_SCOPE_TOOLS["files"], {"list_files", "search_files", "read_file"}),
    (PC_REQUEST_SCOPE_TOOLS["files_write"], set()), (PC_REQUEST_SCOPE_TOOLS["browser"], set())])
def test_a_step_outside_the_plans_ceiling_is_not_taken(ceiling, taken):
    driver = ActionGuardedPCQueryStepDriver(select_step=None, allowed_tool_ids=ceiling)
    found = {tool.removeprefix("claw.pc.") for tool, names in FIRST_DECISION_ARGUMENTS.items()
             if driver.can_take_first({"action": "tool", "tool_id": tool, "arguments": dict.fromkeys(names, "자료")})}
    assert found == taken and driver.pc_outcome is None and driver.scope_state == {}
    assert driver.can_take_first({"action": "complete", "answer": "다 했습니다"}) is False and driver.pc_outcome is None

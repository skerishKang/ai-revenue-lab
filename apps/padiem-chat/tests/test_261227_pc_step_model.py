"""PC 단계에 넘기는 모델은 이번 차례의 계획이 정한 모델이고, 회원이 직접 골랐는지도 함께 간다."""
from __future__ import annotations

import asyncio

import pytest
from padiem_ai_core.conversation_bounds import ConversationTurnOptions

from _support.pc_tool_lanes import ASK, PcLanes
from app import chat_routes
from app.conversation_model_options import ConversationPlan
from app.orchestration_bridge import B62EngineOrchestrationBridge
from app.task_modes import get_task_mode

pytestmark = pytest.mark.no_model


@pytest.mark.parametrize("picked", [False, True], ids=["grade-default", "picked-by-member"])
def test_the_step_gets_the_model_this_turn_answers_with(monkeypatch, picked):
    lanes = PcLanes(monkeypatch)
    turn = ConversationTurnOptions("free", False, len(ASK), model_override=picked)

    async def plan(*_args, **_kwargs):
        return None, ConversationPlan("synthetic/first-now", {}, turn)

    monkeypatch.setattr(chat_routes, "prepare_conversation_turn", plan)
    status, _frames = asyncio.run(asyncio.wait_for(lanes.frames("chat"), 60))
    assert status == 200
    [asked] = lanes.bridge.started
    assert asked["model_id"] == "synthetic/first-now"
    wire = B62EngineOrchestrationBridge.build_engine_request(
        user_id="usr-1", messages=asked["messages"], skill=get_task_mode("auto"), model_id=asked["model_id"],
        conversation_id=None, agent_plan=asked["agent_plan"], conversation_options=asked["conversation_options"])
    policy = wire["agent"]["model_policy"]
    assert (policy["model"], policy["product_tier"]) == ("synthetic/first-now", "free")
    assert policy["conversation_options"]["model_override"] is picked

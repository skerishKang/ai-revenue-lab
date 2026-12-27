"""PC 단계를 묻는 호출은 보통 답처럼 등급의 순서를 따른다. 이미 한 PC 일은 다음 모델이 그대로 이어받는다.

모델 서버로 나가는 본문까지 실제 코드다. 이 본문을 모델 서버가 어떻게 넘기는지는
korean-ai-platform의 test_261227_pc_step_tier_order.py가 같은 모양으로 본다.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from padiem_ai_core.agent_runtime import AgentStepContext
from padiem_ai_core.b14_execution import B14ExecutionError
from padiem_ai_core.contracts import RunStatus, ToolEvent
from padiem_ai_core.tool_runtime import ToolExecutionResult

from app.claw_pc_query_step_driver import PCQueryStepError, build_live_pc_query_driver
from app.service import _model_policy

TURN = {"grade": "plus", "administrator": False, "text_length": 5, "depth": None, "input_chars": None}
LISTED = {"entries": ["견적서.xlsx"], "marker": "앞 단계의 결과"}


class Model:
    def __init__(self, error=None):
        self.bodies, self.error = [], error

    async def execute(self, request):
        self.bodies.append(json.loads(json.dumps(request.to_payload())))
        if self.error is not None:
            raise self.error
        return SimpleNamespace(answer=json.dumps({"action": "complete", "answer": "다 했습니다."}, ensure_ascii=False), usage=None)


async def step(policy, *, model=None, results=()):
    model = model or Model()
    # 채팅이 보낸 모델 설정은 엔진의 요청 확인을 거쳐 온다.
    policy = _model_policy({"model": "named-by-chat", "max_retries": 1, **policy})
    driver = build_live_pc_query_driver(b14_client=model, model_id=policy["model"], model_policy=policy)
    text = "폴더 목록 보여줘"
    driver.configure_messages([{"role": "user", "content": text}])
    context = AgentStepContext.with_results(
        run_id="order-test", step_index=1 + len(results), input_text=text, results=results)
    return model, await driver.next_step(context, None)


async def test_a_model_the_member_did_not_pick_is_left_to_the_grades_order():
    model, _ = await step({"product_tier": "plus", "conversation_options": {**TURN, "model_override": False}})
    [body] = model.bodies
    assert "model" not in body
    assert body["business14"] == {"product_tier": "plus", "max_retries": 1, "required_capabilities": ["tools"]}


async def test_a_model_the_member_picked_keeps_its_name():
    model, _ = await step({"product_tier": "plus", "conversation_options": {**TURN, "model_override": True}})
    assert model.bodies[0]["model"] == "named-by-chat"


@pytest.mark.parametrize("policy", [{}, {"product_tier": "plus"}], ids=["no-grade", "no-turn"])
async def test_a_caller_that_says_nothing_about_the_pick_is_asked_as_before(policy):
    model, _ = await step(policy)
    assert model.bodies[0]["model"] == "named-by-chat"


async def test_the_work_already_done_is_in_the_question_that_moves_on():
    done = ToolExecutionResult("claw.pc.list_files", LISTED, ToolEvent("claw.pc.list_files", RunStatus.COMPLETED))
    model, decision = await step(
        {"product_tier": "plus", "conversation_options": {**TURN, "model_override": False}}, results=(done,))
    [body] = model.bodies
    assert "앞 단계의 결과" in json.dumps(body["messages"], ensure_ascii=False)
    assert decision.answer == "다 했습니다."


async def test_when_the_whole_order_failed_the_step_fails_once():
    model = Model(B14ExecutionError("upstream_server_error", "down", upstream_status_code=502))
    with pytest.raises(PCQueryStepError):
        await step({"product_tier": "plus", "conversation_options": {**TURN, "model_override": False}}, model=model)
    assert len(model.bodies) == 1, "다음 모델을 고르는 일은 모델 서버가 한다. 엔진이 또 묻지 않는다"

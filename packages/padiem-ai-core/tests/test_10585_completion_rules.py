"""#10585: the completion rules travel only when the caller says the dispatch is work.

Real Core runtimes compose the system message; only the B14 side is a fake that keeps what it was
sent. The wording apart from the rules must stay as it is, so the two shapes are compared whole.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import pytest

from padiem_ai_core.b14_execution import B14ExecutionResult, B14RouteMetadata
from padiem_ai_core.b14_streaming import B14StreamEvent
from padiem_ai_core.contracts import AgentProfile
from padiem_ai_core.dispatch_preinstruction import COMPLETION_RULES, render_dispatch_preinstruction
from padiem_ai_core.execution_runtime import ExecutionRequest, ExecutionRuntime
from padiem_ai_core.multimodal_execution_runtime import MultimodalExecutionRequest, MultimodalExecutionRuntime
from padiem_ai_core.streaming_runtime import StreamingExecutionRuntime
from padiem_ai_core.tool_channel import ToolDefinition

SAMPLE = datetime(2026, 12, 27, 3, 0, 0, tzinfo=timezone.utc)
BLOCK = " 완료 규칙: " + " ".join(COMPLETION_RULES)
TOOLS = (ToolDefinition(name="files_write", description="write a file"),)
PNG = ("data:image/png;base64,"
       "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")


class ModelSide:
    def __init__(self) -> None:
        self.calls: list = []

    async def execute(self, request):
        self.calls.append(request)
        return B14ExecutionResult(answer="답")

    async def stream(self, request):
        self.calls.append(request)
        route = B14RouteMetadata(route_mode="manual")
        yield B14StreamEvent(model="test/route", delta_content="답", route=route, done=False)
        yield B14StreamEvent(model="test/route", delta_content=None, route=route, done=True)


def agent() -> AgentProfile:
    return AgentProfile(
        id="agent", title="Agent", description="Agent", system_instruction="Answer carefully.",
        task_type="general", optimize_for="korean", max_tokens=None, model_policy={"model": "test/route"})


def sent(streamed: bool, **options) -> str:
    side = ModelSide()
    request = ExecutionRequest(
        agent=agent(), messages=({"role": "user", "content": "뜻이 뭐야?"},),
        additional_system_context="CONTEXT", **options)

    async def scenario() -> None:
        if streamed:
            runtime = StreamingExecutionRuntime(app_id="test-app", b14_stream_client=side, wall_clock=lambda: SAMPLE)
            async for _event in runtime.stream(request):
                pass
        else:
            await ExecutionRuntime(app_id="test-app", b14_client=side, wall_clock=lambda: SAMPLE).run(request)

    asyncio.run(scenario())
    return system_of(side)


def system_of(side: ModelSide) -> str:
    [request] = side.calls
    [text] = [item["content"] for item in request.to_payload()["messages"] if item["role"] == "system"]
    return text


@pytest.mark.parametrize("streamed", [False, True])
@pytest.mark.parametrize("tools", [(), TOOLS])
def test_a_caller_that_says_nothing_sends_no_rules_with_or_without_tools(streamed, tools):
    text = sent(streamed, tools=tools)
    assert "완료 규칙" not in text
    assert not any(rule in text for rule in COMPLETION_RULES)


@pytest.mark.parametrize("streamed", [False, True])
def test_the_rules_are_the_only_difference_between_work_and_a_question(streamed):
    question, work = sent(streamed), sent(streamed, completion_rules=True)
    assert work.count(BLOCK) == 1
    assert work.replace(BLOCK, "") == question


def test_the_shared_text_ends_where_the_rules_began():
    question = render_dispatch_preinstruction(SAMPLE)
    assert question.endswith("중립적인 PADIEM AI 정체성으로 답하세요.")
    assert render_dispatch_preinstruction(SAMPLE, completion_rules=True) == question + BLOCK


def test_a_picture_question_sends_no_rules():
    side = ModelSide()
    request = MultimodalExecutionRequest(agent=agent(), messages=({"role": "user", "content": [
        {"type": "text", "text": "무슨 사진이야?"}, {"type": "image_url", "image_url": {"url": PNG}}]},))
    runtime = MultimodalExecutionRuntime(app_id="test-app", b14_client=side, wall_clock=lambda: SAMPLE)
    asyncio.run(runtime.run(request))
    assert system_of(side) == render_dispatch_preinstruction(SAMPLE) + "\n\nAnswer carefully."


@pytest.mark.parametrize("value", [1, "yes", None])
def test_the_choice_is_a_plain_yes_or_no(value):
    with pytest.raises(ValueError):
        ExecutionRequest(agent=agent(), messages=({"role": "user", "content": "질문"},), completion_rules=value)

"""An omitted model is valid only with an explicit trusted product tier."""
from __future__ import annotations

import asyncio

import pytest

from padiem_ai_core.b14_execution import B14ChatRequest, B14ExecutionResult
from padiem_ai_core.b14_execution import B14RoutingOptions
from padiem_ai_core.contracts import AgentProfile, ErrorClass, RunStatus
from padiem_ai_core.execution_runtime import (
    ExecutionRequest,
    ExecutionRuntime,
    ExecutionRuntimeError,
)


class _FakeExecutor:
    def __init__(self) -> None:
        self.calls = []

    async def execute(self, request):
        self.calls.append(request)
        return B14ExecutionResult(answer="ok")


def _agent(model_policy) -> AgentProfile:
    return AgentProfile(
        id="general-agent",
        title="General",
        description="General product-neutral agent",
        system_instruction="Answer carefully.",
        task_type="general",
        optimize_for="korean",
        max_tokens=700,
        required_capabilities=("free",),
        model_policy=model_policy,
    )


def _request(profile) -> ExecutionRequest:
    return ExecutionRequest(
        agent=profile,
        messages=({"role": "user", "content": "안녕하세요"},),
        trace_id="trace-1",
        session_id="session-1",
    )


def test_omitted_model_with_product_tier_sends_no_model_key() -> None:
    executor = _FakeExecutor()
    runtime = ExecutionRuntime(app_id="test-app", b14_client=executor)
    asyncio.run(runtime.run(_request(_agent({"product_tier": "free"}))))
    assert len(executor.calls) == 1
    payload = executor.calls[0].to_payload()
    assert "model" not in payload
    assert payload["business14"] == {
        "required_capabilities": ["free"],
        "product_tier": "free",
    }


def test_explicit_model_with_product_tier_keeps_its_model_key() -> None:
    executor = _FakeExecutor()
    runtime = ExecutionRuntime(app_id="test-app", b14_client=executor)
    asyncio.run(runtime.run(_request(_agent({
        "model": "chosen/model-abc",
        "product_tier": "free",
    }))))
    payload = executor.calls[0].to_payload()
    assert payload["model"] == "chosen/model-abc"
    assert payload["business14"]["product_tier"] == "free"


@pytest.mark.parametrize("policy", [{}, {"model": None}, {"model": ""}, {"product_tier": "bogus"}])
def test_omitted_model_without_valid_tier_still_fails_closed(policy) -> None:
    executor = _FakeExecutor()
    runtime = ExecutionRuntime(app_id="test-app", b14_client=executor)
    with pytest.raises(ExecutionRuntimeError) as info:
        asyncio.run(runtime.run(_request(_agent(policy))))
    assert info.value.code == "invalid_execution_request"
    assert info.value.metadata.status is RunStatus.REJECTED
    assert info.value.metadata.error_class is ErrorClass.INPUT_ERROR
    assert executor.calls == []


def test_b14_chat_request_requires_model_or_tier() -> None:
    messages = ({"role": "user", "content": "hello"},)
    with pytest.raises(ValueError):
        B14ChatRequest(messages=messages, model=None)
    with pytest.raises(ValueError):
        B14ChatRequest(messages=messages, model="")
    request = B14ChatRequest(
        messages=messages,
        model=None,
        routing=B14RoutingOptions(product_tier="free"),
    )
    assert request.to_payload() == {
        "messages": [{"role": "user", "content": "hello"}],
        "business14": {"product_tier": "free"},
    }

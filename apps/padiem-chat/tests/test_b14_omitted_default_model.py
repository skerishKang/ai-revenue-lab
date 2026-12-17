"""Default tier requests omit the model so B14 follows its registry order.

Only a user's explicit model choice pins the exact model on the B14 request.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from padiem_ai_core.conversation_bounds import (
    ConversationTurnOptions,
    conversation_turn_scope,
)

from app.b14_client import B14Client, _execution_request
from app.model_policy import (
    request_tier_context,
    resolve_request_model_policy,
)
from app.task_modes import TaskMode


def _skill() -> TaskMode:
    return TaskMode(
        id="auto",
        title="Auto",
        short_description="Auto",
        system_instruction=None,
        task_type="general",
        optimize_for="korean",
        max_tokens=None,
    )


def _turn(*, model_override: bool) -> ConversationTurnOptions:
    return ConversationTurnOptions(
        grade="free",
        administrator=False,
        text_length=4,
        depth=None,
        input_chars=None,
        model_override=model_override,
    )


def test_default_free_turn_is_not_a_selected_model() -> None:
    messages = [{"role": "user", "content": "안녕"}]
    with conversation_turn_scope(_turn(model_override=False)), request_tier_context(
        "free", model_id="synthetic/default-model"
    ):
        policy = resolve_request_model_policy(messages)
    assert policy.model_id == "synthetic/default-model"
    assert policy.model_selected is False


def test_user_selected_model_stays_pinned() -> None:
    messages = [{"role": "user", "content": "안녕"}]
    with conversation_turn_scope(_turn(model_override=True)), request_tier_context(
        "free", model_id="chosen/model-abc"
    ):
        policy = resolve_request_model_policy(messages)
    assert policy.model_id == "chosen/model-abc"
    assert policy.model_selected is True


def test_omitted_default_request_has_no_model_key_but_keeps_product_tier() -> None:
    request = _execution_request(
        [{"role": "user", "content": "안녕"}],
        skill=_skill(),
        model=None,
        required_capabilities=("chat",),
        additional_system_context=None,
        product_tier="free",
    )
    policy = request.agent.model_policy
    assert "model" not in policy
    assert policy["product_tier"] == "free"


def test_selected_model_request_keeps_its_model_key() -> None:
    request = _execution_request(
        [{"role": "user", "content": "안녕"}],
        skill=_skill(),
        model="chosen/model-abc",
        required_capabilities=("chat",),
        additional_system_context=None,
        product_tier="free",
    )
    policy = request.agent.model_policy
    assert policy["model"] == "chosen/model-abc"
    assert policy["product_tier"] == "free"


def _capture_stream_request(*, model_override: bool) -> dict:
    client = object.__new__(B14Client)
    client.settings = SimpleNamespace(runtime_mode="live")
    client.require_service_binding = False
    client.stream_transport = object()
    captured = {}

    async def fake_stream_core(request, **kwargs):
        captured["request"] = request
        if False:
            yield None

    client._stream_core = fake_stream_core

    async def consume() -> None:
        with conversation_turn_scope(_turn(model_override=model_override)), request_tier_context(
            "free", model_id="synthetic/default-model" if not model_override else "chosen/model-abc"
        ):
            stream = client.stream_text_auto([{"role": "user", "content": "안녕"}])
            async for _ in stream:
                pass

    asyncio.run(consume())
    return captured["request"].agent.model_policy


def test_stream_text_auto_omits_default_model_and_keeps_user_choice() -> None:
    default_policy = _capture_stream_request(model_override=False)
    assert "model" not in default_policy
    assert default_policy["product_tier"] == "free"

    chosen_policy = _capture_stream_request(model_override=True)
    assert chosen_policy["model"] == "chosen/model-abc"
    assert chosen_policy["product_tier"] == "free"

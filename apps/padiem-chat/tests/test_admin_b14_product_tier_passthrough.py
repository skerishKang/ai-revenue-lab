"""The server-verified administrator grade reaches B14 as ``product_tier=admin``.

Chat used to lower the administrator grade to ``free`` on the way to B14, so
the registry's ``admin`` tier was never used. The grade is decided on the
server only: the turn wire carries ``admin`` only for a verified administrator,
a member grade keeps its own product tier, and the browser cannot name the
administrator grade on its own.
"""
from __future__ import annotations

import pytest

from app import b14_client
from app.model_policy import request_tier_context
from app.orchestration_bridge import B62EngineOrchestrationBridge
from app.task_modes import get_task_mode

from padiem_ai_core.conversation_bounds import (
    ConversationTurnOptions,
    conversation_turn_scope,
)

MESSAGES = [{"role": "user", "content": "hello"}]
MODEL_ID = "fixture/primary"


def _turn(grade: str, administrator: bool) -> ConversationTurnOptions:
    return ConversationTurnOptions.parse({
        "grade": grade,
        "administrator": administrator,
        "text_length": 5,
        "depth": None,
        "input_chars": None,
        "model_override": False,
    })


def _execution_request(model=MODEL_ID):
    return b14_client._execution_request(
        MESSAGES,
        skill=get_task_mode(),
        model=model,
        required_capabilities=("chat",),
        additional_system_context=None,
    )


def test_verified_admin_turn_sends_the_admin_product_tier():
    """(가) A server-built administrator turn carries ``product_tier=admin``."""
    with conversation_turn_scope(_turn("admin", True)):
        request = _execution_request()
    assert request.agent.model_policy["model"] == MODEL_ID
    assert request.agent.model_policy["product_tier"] == "admin"


def test_verified_admin_default_turn_omits_model_and_keeps_admin_tier():
    """A default admin turn follows B14's admin roster without pinning a model."""
    with conversation_turn_scope(_turn("admin", True)):
        request = _execution_request(model=None)
    policy = request.agent.model_policy
    assert "model" not in policy
    assert policy["product_tier"] == "admin"


@pytest.mark.parametrize("grade", ["free", "plus", "pro", "max"])
def test_member_grades_keep_their_own_product_tier(grade):
    """(나) A member grade is unchanged: it travels as its own product tier."""
    with conversation_turn_scope(_turn(grade, False)):
        request = _execution_request()
    assert request.agent.model_policy["product_tier"] == grade


def test_a_browser_claimed_admin_grade_is_not_a_member_turn():
    """(나) A turn that claims admin without the administrator flag is invalid."""
    with pytest.raises(ValueError):
        _turn("admin", False)


def test_request_product_tier_keeps_admin_only_under_server_admin_context():
    """(나/가) Only the verified administrator context answers ``admin``."""
    with conversation_turn_scope(_turn("admin", True)):
        assert b14_client._request_product_tier("free") == "admin"
    with conversation_turn_scope(_turn("free", False)):
        assert b14_client._request_product_tier("free") == "free"
        assert b14_client._request_product_tier("high") == "max"
    with request_tier_context("admin"):
        assert b14_client._request_product_tier("high") == "admin"
    with request_tier_context("plus"):
        assert b14_client._request_product_tier("low") == "plus"


def test_engine_request_wire_carries_the_turn_grade_to_b14():
    """(가) The Engine wire keeps ``admin`` for the administrator turn."""
    admin_request = B62EngineOrchestrationBridge.build_engine_request(
        user_id="usr_admin_tier",
        messages=[dict(m) for m in MESSAGES],
        skill=get_task_mode(),
        model_id=MODEL_ID,
        conversation_id=None,
        conversation_options=_turn("admin", True),
    )
    assert admin_request["agent"]["model_policy"]["product_tier"] == "admin"
    member_request = B62EngineOrchestrationBridge.build_engine_request(
        user_id="usr_admin_tier",
        messages=[dict(m) for m in MESSAGES],
        skill=get_task_mode(),
        model_id=MODEL_ID,
        conversation_id=None,
        conversation_options=_turn("plus", False),
    )
    assert member_request["agent"]["model_policy"]["product_tier"] == "plus"

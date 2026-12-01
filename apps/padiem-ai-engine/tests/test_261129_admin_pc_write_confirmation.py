"""PC gateway approval respects only Chat-verified caller grade, not folder count."""
import json

import pytest

from app.pc_gateway_action import PcGatewayAction
from padiem_ai_core.pc_gateway import parse_pc_gateway


DEVICE = "dev_" + "a" * 32
EMPTY = {"version": 1, "rules": []}
UNAVAILABLE = {"version": 1, "available": False, "rules": []}
ALLOW = {"version": 1, "rules": [{
    "id": "allow", "device_id": DEVICE, "folder": ".",
    "actions": ["write"], "mode": "allow", "enabled": True,
}]}


def action(*, confirm_writes=True):
    return PcGatewayAction({
        "version": 1, "source": "mcp", "token_id": "pc_token",
        "request_id": "pc_request", "tool_id": "claw.pc.write_file",
        "arguments": {"path": "notes.txt", "content": "verified bytes"},
        "confirm_writes": confirm_writes,
    })


def question(gateway, policy):
    return gateway.question("claw.pc.write_file", {"path": "notes.txt", "content": "verified bytes"},
                            policy=policy, device_id=DEVICE, context={})


def test_admin_empty_delegation_dispatches_write_without_confirmation():
    gateway = action(confirm_writes=False)
    assert question(gateway, EMPTY) is None
    assert gateway.decision([]) == {
        "action": "tool", "tool_id": "claw.pc.write_file",
        "arguments": {"path": "notes.txt", "content": "verified bytes"},
    }


def test_admin_grade_lookup_failure_falls_back_to_member_approval():
    # A failed authority check is represented by the member table, never by a
    # caller-provided admin flag. Chat computes this before signing the gateway.
    from padiem_ai_core.pc_tool_limits import limits_for_admin
    assert limits_for_admin(None).confirm_writes is True
    assert question(action(confirm_writes=limits_for_admin(None).confirm_writes), EMPTY)


def test_member_empty_rules_asks_with_outside_delegation_message():
    value = question(action(), EMPTY)
    assert value.startswith("이 폴더는 사전 위임 밖입니다 — 승인하거나 설정에서 위임을 추가하세요")


def test_member_within_delegation_dispatches_without_confirmation():
    gateway = action()
    assert question(gateway, ALLOW) is None
    assert gateway.decision([])["tool_id"] == "claw.pc.write_file"


def test_real_policy_load_failure_keeps_unavailable_message():
    assert question(action(), UNAVAILABLE).startswith("위임 설정을 확인하지 못했습니다.")


@pytest.mark.parametrize("value", ["false", None, 0, 1, {}, []])
def test_gateway_rejects_nonboolean_grade_policy(value):
    invalid = dict(action().value, confirm_writes=value)
    with pytest.raises(ValueError):
        parse_pc_gateway(invalid)


def test_admin_bypass_never_accepts_mutated_write_arguments():
    gateway = action(confirm_writes=False)
    assert question(gateway, EMPTY) is None
    assert gateway.question("claw.pc.write_file", {"path": "elsewhere.txt", "content": "verified bytes"},
                            policy=EMPTY, device_id=DEVICE, context={}) is not None

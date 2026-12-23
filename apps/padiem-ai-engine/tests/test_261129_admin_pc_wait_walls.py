"""The signed gateway caller grade determines PC's first answer wait budget."""

import pytest

from app import claw_pc_query_step_driver as driver
from app import pc_file_transport
from kagent.pc_query_adapter import PC_QUERY_RUN_SCOPE
from padiem_ai_core.pc_tool_limits import ADMIN_LIMITS, MEMBER_LIMITS, limits_for_admin
from padiem_ai_core.pc_gateway import parse_pc_gateway


def _gateway(**fields):
    return {"version": 1, "source": "mcp", "token_id": "token", "request_id": "request",
            "tool_id": "claw.pc.read_file", "arguments": {"path": "notes.txt"}, **fields}


@pytest.mark.parametrize("admin,expected", [(True, None), (False, 21.0)])
def test_first_response_budget_with_fake_clock(monkeypatch, admin, expected):
    clock = {"now": 0.0}
    monkeypatch.setattr(pc_file_transport.time, "monotonic", lambda: clock["now"])
    scope = PC_QUERY_RUN_SCOPE.set({"unbounded_wait": admin})
    try:
        budget = driver._pc_files_wait_seconds()
        assert budget == expected
        deadline = None if budget is None else clock["now"] + budget
        clock["now"] = 22.0
        assert (deadline is not None and clock["now"] >= deadline) is not admin
    finally:
        PC_QUERY_RUN_SCOPE.reset(scope)


def test_failure_to_prove_admin_uses_member_time_wall(monkeypatch):
    assert limits_for_admin(None) is MEMBER_LIMITS
    assert limits_for_admin(False).engine_first_response_seconds == 21.0
    scope = PC_QUERY_RUN_SCOPE.set({"unbounded_wait": False})
    try:
        assert driver._pc_files_wait_seconds() == 21.0
    finally:
        PC_QUERY_RUN_SCOPE.reset(scope)


def test_signed_gateway_rejects_nonboolean_wait_authority():
    assert parse_pc_gateway(_gateway(unbounded_wait=True))["unbounded_wait"] is True
    for value in (None, "true", 1, 0, [], {}):
        with pytest.raises(ValueError):
            parse_pc_gateway(_gateway(unbounded_wait=value))


def test_sdk_and_core_accept_only_admin_response_deadlines():
    from padiem_ai_engine_client.client import _parse_pc_gateway

    due_ms = 1_800_000_000_000
    admin = _gateway(unbounded_wait=True, response_due_ms=due_ms)
    for parse in (_parse_pc_gateway, parse_pc_gateway):
        assert parse(admin)["response_due_ms"] == due_ms
        assert "response_due_ms" not in parse(_gateway(unbounded_wait=False))
        for invalid in (None, True, str(due_ms), 0, 2**53):
            with pytest.raises(ValueError):
                parse({**admin, "response_due_ms": invalid})
        with pytest.raises(ValueError):
            parse({**admin, "unbounded_wait": False})


def test_grade_table_keeps_member_and_admin_separate():
    assert MEMBER_LIMITS.engine_first_response_seconds == 21
    assert ADMIN_LIMITS.engine_first_response_seconds is None
    # handler_seconds was removed (#9098): nothing read it, so it bounded nothing.
    assert not hasattr(MEMBER_LIMITS, "handler_seconds")
    assert not hasattr(ADMIN_LIMITS, "handler_seconds")

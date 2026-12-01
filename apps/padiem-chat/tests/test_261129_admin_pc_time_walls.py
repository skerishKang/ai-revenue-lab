"""Signed caller grade leaves members' response ceilings intact."""

import json

import pytest

from app.local_engine_transport import LocalEngineHttpTransport, ENGINE_INTERNAL_ORIGIN, ENGINE_ORCHESTRATE_PATH
from app.mcp_gateway_shell import pc_shell_properties, validate_pc_shell_arguments
from app.mcp_gateway_transport import validate_tool_arguments, _static_tool_definitions
from padiem_ai_core.pc_tool_limits import ADMIN_LIMITS, MEMBER_LIMITS, limits_for_admin


def _body(admin):
    return json.dumps({"pc_gateway": {"unbounded_wait": admin}, "agent_plan": {"steps": []}}).encode()


@pytest.mark.parametrize("admin,expected", [(True, None), (False, 30.0)])
def test_chat_engine_request_timeout_with_fake_clock(monkeypatch, admin, expected):
    from app import local_engine_transport as module
    clock = {"now": 0.0}
    monkeypatch.setattr(module, "perf_counter", lambda: clock["now"])
    transport = LocalEngineHttpTransport("http://127.0.0.1:4540")
    timeout = transport._request_timeout(ENGINE_ORCHESTRATE_PATH, _body(admin))
    assert timeout == expected
    deadline = None if timeout is None else clock["now"] + timeout
    clock["now"] = 31.0
    assert (deadline is None or clock["now"] < deadline) is admin


def test_unknown_authority_fails_closed_to_member_timeout():
    assert limits_for_admin(None) is MEMBER_LIMITS
    assert limits_for_admin(False).chat_engine_seconds == 30
    assert ADMIN_LIMITS.chat_engine_seconds is None
    assert MEMBER_LIMITS.chat_engine_stream_seconds == 600
    assert ADMIN_LIMITS.chat_engine_stream_seconds is None


def test_shell_schema_and_validation_match_verified_caller_grade():
    args = {"command": "echo ok", "wait_seconds": 151}
    assert pc_shell_properties()["wait_seconds"]["maximum"] == 150
    assert "maximum" not in pc_shell_properties(max_wait_seconds=None)["wait_seconds"]
    assert validate_pc_shell_arguments(args) is False
    assert validate_pc_shell_arguments(args, max_wait_seconds=None) is True
    assert validate_tool_arguments("pc_shell", args, shell_wait_seconds=150) is False
    assert validate_tool_arguments("pc_shell", args, shell_wait_seconds=None) is True
    for ceiling in (150, None):
        definitions = _static_tool_definitions(shell_wait_seconds=ceiling)
        schema = next(row["inputSchema"]["properties"]["wait_seconds"] for row in definitions
                      if row["name"] == "pc_shell")
        assert schema.get("maximum") == ceiling


def test_member_default_shell_wait_unchanged():
    assert validate_pc_shell_arguments({"command": "echo ok", "wait_seconds": 150})
    assert not validate_pc_shell_arguments({"command": "echo ok", "wait_seconds": 151})
    assert MEMBER_LIMITS.shell_wait_seconds == 150
    assert ADMIN_LIMITS.shell_wait_seconds is None

"""#48: real Chat producer -> Engine contract -> tool decision -> fake PC result.

Only production source is executed; no test-module imports or physical PC access.
"""
from __future__ import annotations

import ast
import asyncio
import base64
import hashlib
import json
from pathlib import Path

import pytest

from app import claw_pc_query_step_driver as driver
from app import pc_file_handler, pc_file_result
from app.orchestration_service import (
    OrchestrationEngineService, ServiceContractError, _parse_agent_plan,
)
from app.pc_gateway_action import PcGatewayAction
from kagent.pc_query_adapter import PC_REQUEST_SCOPE_TOOLS, PC_FILE_TOOL_ARGUMENT_KEYS
from padiem_ai_core.tool_runtime import ToolInvocation

DEVICE = "dev_" + "a" * 32
RUN = "run_pc_edit_48"
DISPATCH = "dsp_" + "e" * 32
OWNER = ("subject", RUN, "padiem-chat", DEVICE)
CHAT = Path(__file__).resolve().parents[2] / "padiem-chat" / "app" / "chat_pc_drive.py"


def _chat_producer():
    """Run the two pure producer functions *from actual Chat source*, without
    importing Chat's app package over Engine's identically named app package.
    """
    source = ast.parse(CHAT.read_text(encoding="utf-8"))
    names = {"build_chat_pc_files_edit_agent_plan", "_tool_arguments_for_plan"}
    functions = [node for node in source.body
                 if isinstance(node, ast.FunctionDef) and node.name in names]
    assert {node.name for node in functions} == names
    code = compile(ast.Module(body=functions, type_ignores=[]), str(CHAT), "exec")
    namespace = {"Mapping": __import__("collections").abc.Mapping,
                 "Any": __import__("typing").Any,
                 "CHAT_PC_QUERY_AGENT_ID": "agent:padiem:chat-pc-query@1"}
    exec(code, namespace)
    return namespace


def _edit_plan_and_hint():
    producer = _chat_producer()
    plan = producer["build_chat_pc_files_edit_agent_plan"]()
    return plan, producer["_tool_arguments_for_plan"](plan, DEVICE)


def test_chat_sends_exact_engine_edit_hint_without_other_mutation_grants():
    plan_json, hint = _edit_plan_and_hint()
    plan = _parse_agent_plan(plan_json)
    assert hint == {"files_edit": {"device_id": DEVICE}}
    OrchestrationEngineService._validate_pc_plan_tool_arguments(plan, hint)
    assert PC_REQUEST_SCOPE_TOOLS["files_edit"] == frozenset({"claw.pc.edit_file"})
    assert driver._scope_allowed_tool_ids(hint) == frozenset({"claw.pc.edit_file"})
    for wrong in ({"files_write": {"device_id": DEVICE}},
                  {"files_edit": {"device_id": DEVICE, "path": "notes.txt"}}):
        with pytest.raises(ServiceContractError):
            OrchestrationEngineService._validate_pc_plan_tool_arguments(plan, wrong)


@pytest.mark.parametrize("step_ids,key", [
    (("write_file", "move_file", "delete_file"), "files_write"),
    (("edit_file",), "files_edit"),
    (("list_files",), "files_list"),
    (("list_files", "read_file"), "files"),
    (("mkdir",), "files_mkdir"),
    (("search_contents",), "files_search_contents"),
    (("search_files",), "files_search"),
    (("read_chunk",), "files_chunk"),
    (("browser_open", "browser_read", "browser_screenshot", "browser_act"), "browser"),
])
def test_chat_plan_key_matches_engine_validator_for_other_tool_families(step_ids, key):
    producer = _chat_producer()["_tool_arguments_for_plan"]
    tool_id = {
        "mkdir": "claw.pc.mkdir", "read_chunk": "claw.pc.read_file_chunk",
    }
    plan_json = {"agent_id": "agent:padiem:chat-pc-query@1",
                 "steps": [{"step_id": step, "objective": "fixture",
                            "tool_id": tool_id.get(step, "claw.pc." + step)}
                           for step in step_ids]}
    hint = producer(plan_json, DEVICE)
    assert hint == {key: {"device_id": DEVICE}}
    plan = _parse_agent_plan(plan_json)
    OrchestrationEngineService._validate_pc_plan_tool_arguments(plan, hint)


@pytest.mark.parametrize("text,replace_all,reason,count", [
    ("alpha", False, None, 1),
    ("alpha\nalpha", True, None, 2),
    ("beta", False, "edit_not_found", 0),
    ("alpha\nalpha", False, "edit_not_unique", 0),
    ("cp949-source", False, "edit_encoding_unsupported", 0),
])
def test_chat_to_engine_edit_through_fake_pc_result(monkeypatch, text, replace_all, reason, count):
    plan_json, hint = _edit_plan_and_hint()
    plan = _parse_agent_plan(plan_json)
    OrchestrationEngineService._validate_pc_plan_tool_arguments(plan, hint)
    assert set(PC_FILE_TOOL_ARGUMENT_KEYS["claw.pc.edit_file"]) == {
        "path", "old_text", "new_text", "replace_all"}

    step_args = {"path": "notes.txt", "old_text": "alpha",
                 "new_text": "NEW", "replace_all": replace_all}
    selector = driver.StructuredPCQueryStepDriver(select_step=lambda **_: None)
    selector._allowed_tool_ids = driver._scope_allowed_tool_ids(hint)
    invocation = selector._decision({
        "action": "tool", "tool_id": "claw.pc.edit_file", "arguments": step_args,
    }, []).invocation
    assert invocation == ToolInvocation(tool_id="claw.pc.edit_file", arguments=step_args)

    outcome = text.replace("alpha", "NEW") if reason is None else text
    digest = hashlib.sha256(outcome.encode("utf-8")).hexdigest()
    account = {"ok": reason is None, "op": "edit", "reason": reason,
               "target": "notes.txt", "backup": "backup/notes.txt",
               "bytes": len(outcome.encode("utf-8")), "line_start": 1, "line_end": 1,
               "before_context": text, "after_context": outcome,
               "replacement_count": count,
               "truncated": False, "newline_converted": False,
               "edit_expected_sha256": digest,
               "verification": {"version": 1, "status": "observed",
                    "source_exists": True, "target_exists": True,
                    "target_is_file": True, "target_bytes": len(outcome.encode("utf-8")),
                    "target_sha256": digest, "backup_exists": True,
                    "backup_is_file": True, "edit_verified": reason is None}}
    sent = []

    async def normalize(path, **kwargs):
        return path, ()

    async def signed(**kwargs):
        mode = kwargs["mode"]
        sent.append((mode, kwargs.get("payload")))
        if mode == "dispatch":
            return {"dispatch": {"dispatch_id": DISPATCH, "run_id": RUN,
                                 "kind": "command"}}
        if mode == "command_status":
            return {"dispatch": {"dispatch_id": DISPATCH, "run_id": RUN,
                                 "kind": "command", "state": "done"}}
        encoded = base64.b64encode(json.dumps(account).encode()).decode()
        return {"dispatch": {"dispatch_id": DISPATCH, "run_id": RUN,
                "kind": "command", "output": driver.PC_WRITE_ACCOUNT_PREFIX + encoded,
                "termination": "no_exit_code", "exit_code": None}}

    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(pc_file_handler, "_pc_normalize_path", normalize)
    monkeypatch.setattr(pc_file_handler, "_signed_files_call", signed)
    monkeypatch.setattr(pc_file_result, "_signed_files_call", signed)
    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    token = driver._PC_QUERY_OWNER.set(OWNER)
    try:
        handler = driver._make_pc_file_handler(
            tool_id=invocation.tool_id, op="edit", service=object(),
            request_factory=lambda *a, **kw: None, secret="fixture")
        result = asyncio.run(handler(invocation.arguments))
        assert result["ok"] is (reason is None)
        assert result["execution_confirmed"] is (reason is None)
        assert [mode for mode, _ in sent] == ["dispatch", "command_status", "result"]
        assert sent[0][1]["op"] == "edit"
        assert sent[0][1]["replace_all"] is replace_all
        assert sent[0][1]["old_text"] == "alpha"
        if reason is not None:
            assert result["action_verification"]["reason"] == reason
    finally:
        driver._PC_QUERY_OWNER.reset(token)


def test_admin_confirmation_bypass_is_the_same_for_edit_and_write():
    policy = {"version": 1, "rules": []}
    for tool, arguments in (
        ("claw.pc.edit_file", {"path": "notes.txt", "old_text": "a",
                               "new_text": "b", "replace_all": False}),
        ("claw.pc.write_file", {"path": "notes.txt", "content": "b"}),
    ):
        payload = {"version": 1, "source": "mcp", "token_id": "token",
                   "request_id": "request", "tool_id": tool,
                   "arguments": arguments, "confirm_writes": False}
        gateway = PcGatewayAction(payload)
        assert gateway.question(tool, arguments, policy=policy,
                                device_id=DEVICE, context={}) is None
        assert gateway.decision([])["tool_id"] == tool

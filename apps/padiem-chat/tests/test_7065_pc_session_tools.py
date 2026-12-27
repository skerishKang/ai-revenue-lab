"""Session v1 crosses the existing dispatch/receipt boundaries without a PC."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from types import SimpleNamespace

import pytest

from app import mcp_gateway_session as sessions
from app import mcp_gateway_shell as shell
from padiem_ai_core.pc_tool_limits import ADMIN_LIMITS, MEMBER_LIMITS
from _support.mcp_pc_session_rig import (
    DEVICE,
    IDENTITY,
    UID,
    call,
    rig,
    start,
)

def test_start_input_read_stop_use_helper_v1_and_common_receipt(rig):
    opened = start(rig)
    assert opened["status"] == "completed" and opened["alive"] is True
    job = opened["job_id"]
    assert opened["session"] == job[4:]
    typed = call(rig, "pc_shell_input", {"job_id": job, "text": "한글", "wait_ms": 10})
    assert typed["output"] == "한글\n" and typed["offset"] == opened["end_offset"]
    assert typed["program_state"] == "running"
    read = call(rig, "pc_shell_read", {"job_id": job, "offset": typed["offset"], "length": 7})
    assert read["output"] == "한글\n" and read["next_offset"] == typed["next_offset"]
    ended = call(rig, "pc_shell_stop", {"job_id": job})
    assert ended["alive"] is False and ended["ended"] == "stopped"
    assert ended["program_state"] == "ended"
    staged = rig[1].staged
    assert [s["background"] for s in staged] == [True, False, False, False]
    assert staged[0]["job_operation"] == {"op": "session"}
    assert all(s["user_mode"] is True for s in staged)
    assert all(json.loads(s["command"])["shell"] == "session" for s in staged)


def test_large_read_uses_helper_pages_and_reports_live_and_terminal_cursors(rig):
    job = start(rig)["job_id"]
    helper = rig[2]
    original = b"x" * 90_001
    helper.outputs[job[4:]] = original
    args = {"job_id": job, "length": 90_000, "wait_ms": 0}
    assert shell.validate_pc_shell_read_arguments(args, session_enabled=True, max_read_bytes=None)
    assert not shell.validate_pc_shell_read_arguments(args, session_enabled=True)

    first = call(rig, "pc_shell_read", args)
    assert helper.operations[-1]["length"] == 65_536
    assert first["alive"] is True and first["eof"] is False
    assert first["offset"] == 0 and first["bytes_returned"] == first["next_offset"] == 65_536
    assert first["committed_bytes"] == len(original)

    call(rig, "pc_shell_stop", {"job_id": job})
    last = call(rig, "pc_shell_read", {**args, "offset": first["next_offset"]})
    assert last["alive"] is False and last["eof"] is True
    assert last["offset"] == first["next_offset"] and last["next_offset"] == len(original)
    assert last["bytes_returned"] == len(original) - last["offset"]
    assert (first["output"] + last["output"]).encode("utf-8") == original


@pytest.mark.parametrize("identity", [
    {**IDENTITY, "token_id": "mcp_" + "d" * 32}, {**IDENTITY, "user_id": "usr_" + "e" * 32}])
@pytest.mark.parametrize("tool", ["pc_shell_input", "pc_shell_read", "pc_shell_stop"])
def test_other_account_or_token_cannot_operate_session(rig, identity, tool):
    job = start(rig)["job_id"]
    result = call(rig, tool, {"job_id": job, **({"text": "no"} if tool == "pc_shell_input" else {})}, identity=identity)
    assert result is None or result["status"] == "denied"
    assert len(rig[1].staged) == 1 and not rig[3].values


def test_status_projects_only_the_authorized_job(rig):
    job = start(rig)["job_id"]
    rig[2].outputs["f" * 32], rig[2].alive["f" * 32] = b"foreign", True
    result = call(rig, "pc_shell_read", {"job_id": job, "status_only": True})
    assert [r["session"] for r in result["sessions"]] == [job[4:]]
    assert "foreign" not in json.dumps(result) and "f" * 32 not in json.dumps(result)


@pytest.mark.parametrize("code, expected", [("user_helper_refused", "pc_session_unsupported"),
                                           ("user_session_unavailable", "user_session_unavailable")])
def test_missing_or_old_helper_fails_without_system_fallback(rig, code, expected):
    rig[2].error = code
    assert start(rig)["code"] == expected
    assert len(rig[1].staged) == 1 and rig[1].staged[0]["user_mode"] is True


def test_disabled_sessions_and_system_mode_never_dispatch(rig):
    rig[0].app.state.settings.mcp_pc_session_enabled = False
    assert start(rig)["status"] == "tool_not_enabled"
    rig[0].app.state.settings.mcp_pc_session_enabled = True
    assert call(rig, "pc_shell_start", {"interactive": True, "command": "", "mode": "system"})["code"] == "pc_session_user_mode_only"
    assert not rig[1].staged


def test_secret_requires_missing_helper_masking_before_deposit(rig):
    job = start(rig)["job_id"]
    value = "secret-never-deposited"
    result = call(rig, "pc_shell_input", {"job_id": job, "text": value, "secret": True})
    assert result["code"] == "pc_session_unsupported"
    assert not rig[3].values and not rig[3].takes
    assert [op["op"] for op in rig[2].operations] == ["start", "status"]
    assert value not in json.dumps(rig[1].staged, default=vars)


def test_logout_during_secret_preflight_keeps_user_session_unavailable(rig):
    job = start(rig)["job_id"]
    rig[2].error = "user_session_unavailable"
    result = call(rig, "pc_shell_input", {"job_id": job, "text": "not-sent", "secret": True})
    assert result["code"] == "user_session_unavailable"
    assert not rig[3].values and not rig[3].takes
    assert [op["op"] for op in rig[2].operations] == ["start", "status"]


def test_capable_fake_helper_secret_never_enters_durable_input_material(rig):
    job = start(rig)["job_id"]
    rig[2].features.append("secret_mask")
    value = "one-shot-secret"
    result = call(rig, "pc_shell_input", {"job_id": job, "text": value, "secret": True})
    assert result["output"] == "[masked]\n"
    records = json.dumps(rig[1].staged, default=vars) + repr(rig[1].originals) + json.dumps(rig[1].runs)
    assert value not in records and base64.b64encode(value.encode()).decode() not in records
    assert hashlib.sha256(value.encode()).hexdigest()[:8] not in records
    marker = json.loads(rig[1].staged[-1]["command"])["session_input"]
    assert set(marker) == {"ref", "chars", "bytes"}
    assert asyncio.run(rig[3].take_desktop_text(ref=marker["ref"])) is None


def test_lost_input_reply_is_uncertain_and_not_resubmitted(rig, monkeypatch):
    job = start(rig)["job_id"]
    async def unavailable(*args, **kwargs):
        return None
    monkeypatch.setattr(shell, "_read_original", unavailable)
    result = call(rig, "pc_shell_input", {"job_id": job, "text": "once"})
    assert result["code"] == "pc_session_input_uncertain"
    assert sum(op["op"] == "input" for op in rig[2].operations) == 1


@pytest.mark.parametrize("tool,fields,operation", [
    ("pc_shell_start", {"interactive": True}, "start"),
    ("pc_shell_read", {}, "read"),
    ("pc_shell_input", {"text": "one line"}, "input"),
    ("pc_shell_stop", {}, "stop"),
])
def test_admin_http_deadline_returns_the_original_session_job(rig, monkeypatch, tool, fields, operation):
    request, _, helper, _ = rig
    job = None if tool == "pc_shell_start" else start(rig)["job_id"]
    args = fields if job is None else {"job_id": job, **fields}
    read_original = shell._read_original

    async def slow_read(*args, **kwargs):
        await asyncio.sleep(0.25)
        return await read_original(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(shell, "_read_original", slow_read)
        request.state = SimpleNamespace(mcp_response_deadline=sessions._NOW() + 0.02)
        response = call(rig, tool, args)
    assert response["status"] == "running"
    session_job = job or response["job_id"]
    assert response["job_id"] == response["_job_receipt"] == session_job
    if operation == "read":
        assert response["offset"] == response["next_offset"] == 0
        assert response["bytes_returned"] == response["committed_bytes"] == 0
        assert response["eof"] is False
    assert [op["op"] for op in helper.operations] == ((["start"] if job else []) + [operation])
    request.state = SimpleNamespace()
    result = call(rig, "pc_shell_read", {"job_id": session_job})
    assert result["ok"] and result["alive"] == (operation != "stop")
    if operation == "input":
        assert result["output"].count("one line") == 1


def test_pending_capability_check_reports_that_no_input_was_sent(rig):
    request, history, helper, queue = rig
    job = start(rig)["job_id"]
    helper.features.append("secret_mask")
    request.state = SimpleNamespace(mcp_response_deadline=sessions._NOW() - 1)
    response = call(rig, "pc_shell_input", {"job_id": job, "text": "sample", "secret": True})
    assert response["status"] == "running" and response["job_id"] == job
    assert response["input_sent"] is False and "입력은 전송되지 않았습니다" in response["answer"]
    assert [op["op"] for op in helper.operations] == ["start", "status"]
    assert len(history.staged) == 2 and not queue.values and not queue.takes


def test_bounds_and_invalid_types_are_rejected():
    job = "dsp_" + "a" * 32
    good = {"job_id": job, "text": "x" * 4000, "wait_ms": 10000, "length": 65536}
    assert sessions.validate_pc_session_input_arguments(good)
    for bad in ({"text": "x" * 4001}, {"text": "\r"}, {"text": "\x00"}, {"text": "\x1b"}, {"wait_ms": 10001},
                {"wait_ms": True}, {"length": 65537}, {"offset": -1}, {"secret": 1}, {"key": []}):
        assert not sessions.validate_pc_session_input_arguments({**good, **bad})
    assert shell.validate_pc_shell_start_arguments({"interactive": True, "command": ""})
    assert not shell.validate_pc_shell_start_arguments({"interactive": True, "command": ""}, session_enabled=False)


def test_foreign_reply_is_never_the_requested_session():
    body = json.dumps({"v": 1, "ok": True, "op": "read", "session": "b" * 32}) + "\nforeign"
    assert sessions.project_session_reply(body, op="read", session_id="a" * 32)["code"] == "pc_session_bad_reply"


@pytest.mark.parametrize("bad", [{"v": True}, {"alive": "false"}, {"ended": 123},
                                 {"exit_code": "0"}, {"backend": "unknown"}])
def test_bad_v1_metadata_is_not_success(bad):
    header = {"v": 1, "ok": True, "op": "read", "session": "a" * 32, **bad}
    assert sessions.project_session_reply(json.dumps(header), op="read", session_id="a" * 32)["code"] == "pc_session_bad_reply"


def test_status_refusal_keeps_its_error():
    header = {"v": 1, "ok": False, "op": "status", "code": "pc_session_bad_request"}
    result = sessions.project_session_reply(json.dumps(header), op="status", session_id="a" * 32)
    assert result["status"] == "failed" and result["code"] == "pc_session_bad_request"


def test_execution_adapter_routes_all_session_tools_without_normal_command_fallback(rig, monkeypatch):
    from app import mcp_gateway_execution as execution
    async def owner(*args):
        return SimpleNamespace(session_id="session_fixture", tenant_id="workspace"), "subject_fixture", "workspace"
    monkeypatch.setitem(vars(execution), "_resolve_chat_owner", owner)
    principal = {"owner_id": UID, "token_id": IDENTITY["token_id"], "device_id": DEVICE}
    def execute(tool, arguments):
        return asyncio.run(execution.execute_mcp_pc_tool(rig[0], principal, tool, arguments))
    opened = execute("pc_shell_start", {"interactive": True, "command": "", "mode": "user"})
    job = opened["job_id"]
    rig[1].receipts.add(job)
    typed = execute("pc_shell_input", {"job_id": job, "text": "one"})
    assert typed["output"] == "one\n"
    assert execute("pc_shell_read", {"job_id": job, "offset": typed["offset"]})["output"] == "one\n"
    assert execute("pc_shell_stop", {"job_id": job})["ended"] == "stopped"
    assert [op["op"] for op in rig[2].operations] == ["start", "input", "read", "stop"]


def test_disabled_ordinary_job_does_not_touch_session_receipts(rig):
    rig[0].app.state.settings.mcp_pc_session_enabled = False
    async def unexpected(**kwargs):
        raise AssertionError("ordinary off path must not inspect a session")
    rig[1].get_pc_output_dispatch_for_owner = unexpected
    assert call(rig, "pc_shell_read", {"job_id": "dsp_" + "1" * 32}) is None


def test_blank_line_uses_one_newline_before_the_optional_key(rig):
    job = start(rig)["job_id"]
    result = call(rig, "pc_shell_input", {"job_id": job, "text": "", "key": "tab"})
    assert result["output"] == "\n"
    operation = rig[2].operations[-1]
    assert base64.b64decode(operation["text_b64"]) == b"\n"
    assert operation["enter"] is False and operation["key"] == "tab"
    queued = json.loads(rig[1].staged[-1]["command"])
    assert "text_b64" not in json.loads(base64.b64decode(queued["command"]))
    assert not sessions.validate_pc_session_input_arguments({"job_id": job, "text": "", "enter": False})


@pytest.mark.parametrize("command", ["x" * 40000, "한" * 13000, "\ud800"], ids=["ascii_limit", "utf8_limit", "surrogate"])
def test_start_is_bounded_by_the_encoded_helper_frame(rig, command):
    args = {"interactive": True, "command": command, "mode": "user"}
    assert not sessions.validate_pc_session_start_arguments(args)
    assert call(rig, "pc_shell_start", args)["code"] == "pc_session_bad_request"
    assert not rig[1].staged


def test_unicode_start_uses_utf8_inside_the_ascii_base64_frame():
    args = {"interactive": True, "command": "한" * 10000}
    assert sessions.validate_pc_session_start_arguments(args)
    frame = json.loads(sessions.build_session_material(sessions._start_operation(args)))
    assert len(frame["command"]) <= sessions.MAX_OPERATION_CHARS
    assert json.loads(base64.b64decode(frame["command"]))["command"] == args["command"]


# #8953 1/5: explicit device must match the verified session owner PC.
def test_input_rejects_explicit_other_pc_before_any_input_is_staged(rig):
    job = start(rig)["job_id"]
    previous = len(rig[1].staged)
    other = {**IDENTITY, "device_id": "dev_" + "d" * 32}
    rejected = call(rig, "pc_shell_input",
                    {"job_id": job, "device": "other-device", "text": "do-not-send"},
                    identity=other)
    assert rejected["status"] == "denied"
    assert rejected["code"] == "pc_session_device_mismatch"
    assert "PC" in rejected["answer"]
    assert len(rig[1].staged) == previous
    assert not rig[3].values and not rig[3].takes
    # A correctly selected PC keeps the existing one-shot input semantics.
    accepted = call(rig, "pc_shell_input",
                    {"job_id": job, "device": "owner-device", "text": "ok"},
                    identity=IDENTITY)
    assert accepted["output"] == "ok\n"


def test_multiline_input_up_to_4000_chars_is_one_dispatch(rig):
    job = start(rig)["job_id"]
    script = "a" * 1999 + "\n" + "b" * 2000
    assert len(script) == 4000
    before = len(rig[1].staged)
    sent = call(rig, "pc_shell_input", {"job_id": job, "text": script})
    assert sent["status"] == "completed"
    assert sent["output"] == script + "\n"
    assert len(rig[1].staged) == before + 1
    assert script not in json.dumps(rig[1].staged, default=vars)
    assert not sessions.validate_pc_session_input_arguments(
        {"job_id": job, "text": script + "x"})


def test_verified_admin_input_crosses_storage_windows_as_one_line(rig, monkeypatch):
    from app import member_grade_access

    job = start(rig)["job_id"]
    owner_limits = MEMBER_LIMITS

    async def limits_for_owner(_request, _uid):
        return owner_limits

    monkeypatch.setattr(member_grade_access, "verified_pc_tool_limits", limits_for_owner)
    script = "가" * 20000 + "tail"
    args = {"job_id": job, "text": script}
    refused = call(rig, "pc_shell_input", args)
    assert refused["code"] == "pc_session_bad_request"
    assert len(rig[1].staged) == 1 and not rig[3].values and not rig[3].takes

    owner_limits = ADMIN_LIMITS
    sent = call(rig, "pc_shell_input", {**args, "length": 66000, "wait_ms": 12000})
    assert sent["ok"] and sent["output"] == script + "\n"
    assert sent["program_state"] == "running"
    assert rig[2].operations[-1]["length"] == 65536
    # A verified administrator's wait is not cut to the member ceiling (#9098 PR 2).
    assert rig[2].operations[-1]["wait_ms"] == 12000
    assert len(rig[1].staged) == 2 and len(rig[3].takes) == 2 and not rig[3].values
    queued = rig[1].staged[-1]["command"]
    marker = json.loads(queued)["session_input"]
    assert marker["parts"] == rig[3].takes
    assert sessions.session_input_refs(queued) == ()
    assert sessions.session_input_refs(queued, allow_parts=True) == tuple(marker["parts"])
    assert script not in queued and base64.b64encode(script.encode()).decode() not in queued

    replay = asyncio.run(sessions.take_session_input(rig[0], queued, limits=ADMIN_LIMITS))
    assert replay is None


def test_prompt_state_projection_is_closed_and_keeps_existing_hint():
    sid = "a" * 32
    base = {"v": 1, "ok": True, "op": "read", "session": sid,
            "alive": True, "input_state": "waiting_likely",
            "waiting_hint": "input", "prompt_kind": "secret",
            "idle_ms": 410, "ends_with_newline": False}
    result = sessions.project_session_reply(json.dumps(base) + "\nPassword: ",
                                            op="read", session_id=sid)
    assert result["input_state"] == "waiting_likely"
    assert result["program_state"] == "waiting_input"
    assert result["waiting_hint"] == "input"
    assert result["prompt_kind"] == "secret"
    for invalid in ("waiting", "confirmed", "connected", "", 1, True):
        bad = {**base, "input_state": invalid}
        assert sessions.project_session_reply(json.dumps(bad),
            op="read", session_id=sid)["code"] == "pc_session_bad_reply"


def test_older_helper_without_prompt_state_fails_closed_to_unknown():
    sid = "a" * 32
    legacy = {"v": 1, "ok": True, "op": "read", "session": sid,
              "alive": True, "waiting_hint": "input", "ends_with_newline": False}
    reply = sessions.project_session_reply(
        json.dumps(legacy) + "\n>>> ", op="read", session_id=sid)
    assert reply["input_state"] == "unknown"
    assert reply["program_state"] == "running"
    assert reply["waiting_hint"] == "input"
    status = {"v": 1, "ok": True, "op": "status", "features": ["pipe"],
              "sessions": [{"session": sid, "alive": True, "backend": "pipe",
                            "end_offset": 4, "idle_ms": 800}]}
    state = sessions.project_session_reply(json.dumps(status), op="status", session_id=sid)
    assert state["sessions"] == [{"session": sid, "alive": True, "backend": "pipe",
                                  "end_offset": 4, "idle_ms": 800,
                                  "input_state": "unknown", "program_state": "running"}]

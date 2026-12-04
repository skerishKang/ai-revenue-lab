"""A stopped command must retain the bytes already exposed to its caller."""
import base64
import json
from types import SimpleNamespace

import pytest

from kagent import local_agent_oracle_mesh_executor as executor_module
from kagent.local_agent_oracle_mesh_executor import OracleMeshExecutor
from kagent.local_agent_oracle_user_mode import UserModeRun
from kagent.local_agent_user_helper_outcome import parse_user_helper_outcome


OUTPUT = b"STOP-TEST-01\r\nSTOP-TEST-02\r\n"
ERROR = b"diagnostic\r\n"


def frame(status, stdout, stderr=b"", exit_code=None):
    return json.dumps({
        "status": status,
        "stdout_b64": base64.b64encode(stdout).decode("ascii"),
        "stderr_b64": base64.b64encode(stderr).decode("ascii"),
        "exit_code": exit_code,
    }).encode("ascii")


@pytest.mark.parametrize("stdout,stderr", [(OUTPUT, ERROR), (b"", b"")])
def test_cancelled_helper_keeps_captured_bytes(stdout, stderr):
    result = parse_user_helper_outcome(frame("cancelled", stdout, stderr))
    assert (result.termination, result.exit_code, result.body) == (
        "cancelled", None, stdout + stderr,
    )


@pytest.mark.parametrize("stdout,stderr", [(OUTPUT, ERROR), (b"", b"")])
def test_cancelled_executor_keeps_captured_bytes(monkeypatch, stdout, stderr):
    executor = object.__new__(OracleMeshExecutor)
    dispatch = SimpleNamespace(command_text="{}", dispatch_id="dsp_" + "1" * 32)
    receipt = ("a" * 64, "b" * 32)
    stopped = []
    executor._end_user_mode_job = lambda job, phase: stopped.append(job)
    run = UserModeRun({}, "powershell", None, "req_" + "1" * 32,
                      "cancelled", frame("cancelled", stdout, stderr),
                      lambda *_: None, receipt)
    monkeypatch.setattr(executor_module, "run_user_mode_command", lambda *_a, **_kw: run)
    result = executor._execute_user_mode_command(dispatch)
    assert stopped == [dispatch]
    assert result.helper_receipt == receipt
    assert (result.termination, result.exit_code, result.body) == (
        "cancelled", None, stdout + stderr,
    )


def test_normal_exit_keeps_existing_stream_projection():
    result = parse_user_helper_outcome(frame("ok", OUTPUT, ERROR, 23))
    assert (result.termination, result.exit_code, result.body) == (
        "exited", 23, OUTPUT + ERROR,
    )


def test_cancelled_carrier_without_helper_frame_has_no_output(monkeypatch):
    executor = object.__new__(OracleMeshExecutor)
    executor._end_user_mode_job = lambda *_: None
    run = UserModeRun({}, "powershell", None, "req_" + "1" * 32,
                      "cancelled", b"", lambda *_: None)
    monkeypatch.setattr(executor_module, "run_user_mode_command", lambda *_a, **_kw: run)
    result = executor._execute_user_mode_command(SimpleNamespace(command_text="{}"))
    assert (result.termination, result.exit_code, result.body) == ("cancelled", None, b"")

def test_running_page_and_final_cancelled_output_share_offsets():
    from kagent.local_agent_output_page_envelope import envelope_range_line, read_job_page
    from padiem_ai_core.pc_detached_page import parse_detached_output_page

    def held(status):
        return json.dumps({
            "request_id": "req_" + "1" * 32,
            "status": status,
            "stdout_b64": base64.b64encode(OUTPUT).decode("ascii"),
            "stderr_b64": base64.b64encode(ERROR).decode("ascii"),
            "exit_code": None,
        }, separators=(",", ":")).encode("ascii")

    def page(raw, offset, length):
        def ask(start, count):
            return "exited", 0, envelope_range_line(raw, start, count)
        term, code, body = read_job_page(ask, {"offset": offset, "length": length})
        assert (term, code) == ("exited", 0)
        return parse_detached_output_page(body, offset)

    before, committed = page(held("ok"), 0, len(OUTPUT + ERROR))
    assert before == OUTPUT + ERROR
    assert committed == len(before)
    after, committed = page(held("cancelled"), 0, len(before))
    assert after == before and committed == len(before)
    assert parse_user_helper_outcome(held("cancelled")).body == before

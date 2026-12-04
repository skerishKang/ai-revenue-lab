"""Preserve refusal details and apply quoting advice to actual PowerShell commands."""
import base64
import json
from types import SimpleNamespace

import pytest

from kagent import local_agent_oracle_mesh_executor as executor_module
from kagent.local_agent_oracle_mesh_executor import OracleMeshExecutor, OracleMeshExecutionOutcome, _ps_quote_hint
from kagent.local_agent_oracle_user_mode import UserModeRun
from kagent.local_agent_user_helper_outcome import parse_user_helper_outcome


QUOTED = 'Write-Output "a\\"b"'
HINT = "[힌트]".encode()
CWD_HINT = "작업 위치(cwd)가 PC 에 있는지도 확인하세요"


def frame(stderr, *, status="error", detail=None):
    result = {"status": status, "stderr_b64": base64.b64encode(stderr).decode(),
              "stdout_b64": "", "exit_code": 1, "error_code": "user_helper_refused"}
    if detail is not None:
        result["detail"] = detail
    return json.dumps(result).encode()


def test_refusal_stderr_becomes_detail():
    outcome = parse_user_helper_outcome(frame("실행 거절".encode()))
    assert (outcome.termination, outcome.exit_code) == ("exited", 1)
    assert json.loads(outcome.body) == {
        "ok": False, "error_code": "user_helper_refused", "detail": "실행 거절",
    }


def test_explicit_detail_wins():
    outcome = parse_user_helper_outcome(frame(b"fallback", detail="original"))
    assert json.loads(outcome.body)["detail"] == "original"


@pytest.mark.parametrize("output", [
    b"CategoryInfo : ParserError: (:) [], ParentContainsErrorRecordException",
    b"The string is missing the terminator: \"",
    "문자열에 ' 종결자가 없습니다.".encode(),
    b"Missing terminator",
    b"accepts 1 arg(s), received 3",
    b"CommandNotFoundException",
])
def test_escaped_powershell_failure_gets_hint(output):
    outcome = OracleMeshExecutionOutcome(termination="exited", exit_code=1, body=output)
    result = _ps_quote_hint(QUOTED, outcome)
    assert result.body.startswith(output)
    assert HINT in result.body
    assert _ps_quote_hint(QUOTED, result) is result


@pytest.mark.parametrize("output", [
    b'{"ok":false,"error_code":"user_helper_refused","detail":"ParserError"}',
    b'{"ok":false,"error_code":"user_helper_refused","detail":"the executable is not on this PC"}',
])
def test_refusal_json_gets_no_hint(output):
    outcome = OracleMeshExecutionOutcome(termination="exited", exit_code=1, body=output)
    assert _ps_quote_hint(QUOTED, outcome) is outcome


def execute(monkeypatch, command, raw, *, cwd=None, shell="powershell"):
    executor = object.__new__(OracleMeshExecutor)
    material = {"shell": shell, "command": command, "cwd": cwd}
    run = UserModeRun(material, shell, None, "req_test", "exited", raw, lambda *_: None)
    monkeypatch.setattr(executor_module, "run_user_mode_command", lambda *_a, **_kw: run)
    return executor._execute_user_mode_command(SimpleNamespace(command_text=json.dumps(material)))


def test_cwd_refusal_preserves_reason_and_adds_cwd_advice(monkeypatch):
    result = execute(monkeypatch, QUOTED, frame(b"the executable is not on this PC"), cwd="missing")
    assert json.loads(result.body) == {"ok": False, "error_code": "user_helper_refused",
        "detail": "the executable is not on this PC\n" + CWD_HINT}


def test_no_cwd_advice_for_other_refusal(monkeypatch):
    result = execute(monkeypatch, QUOTED, frame(b"shell is not one this helper runs"), cwd="missing")
    assert json.loads(result.body)["detail"] == "shell is not one this helper runs"


def test_no_cwd_advice_without_cwd(monkeypatch):
    result = execute(monkeypatch, QUOTED, frame(b"the executable is not on this PC"))
    assert json.loads(result.body)["detail"] == "the executable is not on this PC"


@pytest.mark.parametrize("output", [b"ParserError", b"CommandNotFoundException", b"accepts 1 arg(s), received 3"])
def test_json_escaping_is_not_a_user_backslash_quote(monkeypatch, output):
    result = execute(monkeypatch, 'Write-Output "a"', frame(output, status="ok"))
    assert result.body == output


def test_native_argument_error_in_actual_powershell_command_gets_hint(monkeypatch):
    output = b"accepts 1 arg(s), received 3"
    result = execute(monkeypatch, QUOTED, frame(output, status="ok"))
    assert result.body.startswith(output)
    assert HINT in result.body


def test_non_powershell_failure_has_no_hint(monkeypatch):
    result = execute(monkeypatch, QUOTED, frame(b"ParserError", status="ok"), shell="cmd")
    assert result.body == b"ParserError"
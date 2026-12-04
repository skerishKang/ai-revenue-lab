"""PowerShell quoting advice requires a real parser error."""
from __future__ import annotations

from kagent.local_agent_oracle_mesh_executor import OracleMeshExecutionOutcome, _ps_quote_hint

QUOTED = 'gh api repos/x --jq ".description // \\"no-desc\\""'


def _outcome(code: int, body: bytes = b"accepts 1 arg(s), received 3") -> OracleMeshExecutionOutcome:
    return OracleMeshExecutionOutcome(termination="exited", exit_code=code, body=body)


def test_a_failing_escaped_command_gets_the_correct_spelling():
    hint = _ps_quote_hint(QUOTED, _outcome(1, b"ParserError: missing terminator"))
    assert "[힌트]".encode("utf-8") in hint.body
    assert "작은따옴표".encode("utf-8") in hint.body
    assert hint.body.startswith(b"ParserError: missing terminator")


def test_native_argument_error_is_untouched():
    outcome = _outcome(1)
    assert _ps_quote_hint(QUOTED, outcome) is outcome


def test_a_successful_command_is_untouched():
    outcome = _outcome(0)
    assert _ps_quote_hint(QUOTED, outcome) is outcome


def test_a_command_without_the_bash_escape_is_untouched():
    outcome = _outcome(1, b"ParserError: missing terminator")
    assert _ps_quote_hint('Write-Output "abc""def"', outcome) is outcome


def test_a_cancelled_outcome_is_untouched():
    outcome = OracleMeshExecutionOutcome(termination="cancelled", exit_code=None, body=b"")
    assert _ps_quote_hint(QUOTED, outcome) is outcome

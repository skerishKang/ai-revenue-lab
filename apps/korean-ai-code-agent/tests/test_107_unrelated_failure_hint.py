"""Unrelated failures must not be diagnosed as quoting mistakes."""
from kagent.local_agent_user_helper_outcome import _ps_quote_hint
from kagent.local_agent_oracle_mesh_executor import OracleMeshExecutionOutcome


def test_unrelated_failure_has_no_quoting_hint():
    outcome = OracleMeshExecutionOutcome(termination="exited", exit_code=1, body=b"Access is denied")
    assert _ps_quote_hint('Write-Output "a\\"b"', outcome) is outcome

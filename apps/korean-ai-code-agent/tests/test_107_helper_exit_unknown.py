"""A helper result with no trustworthy exit code must not claim success."""
import json

import pytest

from kagent.local_agent_user_helper_outcome import parse_user_helper_outcome


@pytest.mark.parametrize("code", [None, True, "0"])
def test_missing_or_invalid_exit_code_is_unknown(code):
    frame = json.dumps({"status": "ok", "exit_code": code, "stdout_b64": "b3V0"}).encode()
    result = parse_user_helper_outcome(frame)
    assert result.termination == "no_exit_code"
    assert result.exit_code is None
    assert result.body == b"out"


def test_explicit_zero_remains_success():
    result = parse_user_helper_outcome(b'{"status":"ok","exit_code":0}')
    assert result.termination == "exited"
    assert result.exit_code == 0

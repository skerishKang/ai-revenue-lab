"""#107-6 (server side): the cwd_not_found reply keeps its code and its text, and the old cwd hint is not added to it."""
import base64
import json

from kagent.local_agent_user_helper_outcome import parse_user_helper_outcome

DETAIL = "작업 위치가 이 PC 에 없습니다"
OLD_HINT = "작업 위치(cwd)가 PC 에 있는지도 확인하세요"


def _frame(error_code, detail=None):
    result = {"status": "error", "stderr_b64": base64.b64encode(b"").decode(),
              "stdout_b64": "", "exit_code": 1, "error_code": error_code}
    if detail is not None:
        result["detail"] = detail
    return json.dumps(result).encode()


def test_cwd_not_found_keeps_its_code_and_its_text():
    outcome = parse_user_helper_outcome(_frame("cwd_not_found", DETAIL), cwd="C:/missing")
    assert (outcome.termination, outcome.exit_code) == ("exited", 1)
    assert json.loads(outcome.body) == {"ok": False, "error_code": "cwd_not_found", "detail": DETAIL}


def test_cwd_not_found_without_a_detail_gets_the_fixed_text():
    outcome = parse_user_helper_outcome(_frame("cwd_not_found"), cwd="C:/missing")
    assert json.loads(outcome.body) == {"ok": False, "error_code": "cwd_not_found", "detail": DETAIL}


def test_cwd_not_found_gets_no_old_hint_even_with_a_cwd():
    body = json.loads(parse_user_helper_outcome(_frame("cwd_not_found", DETAIL), cwd="C:/x").body)
    assert OLD_HINT not in body["detail"]


def test_the_old_missing_program_message_still_gets_the_old_hint():
    outcome = parse_user_helper_outcome(
        _frame("user_helper_refused", "the executable is not on this PC"), cwd="C:/x")
    assert json.loads(outcome.body)["detail"].endswith(OLD_HINT)

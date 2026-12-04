"""#107-6 (chat side): the cwd_not_found reply reaches the PC session projection as its own failure."""
import json

from app.mcp_gateway_session import project_session_reply

TEXT = "작업 위치가 이 PC 에 없습니다"


def test_cwd_not_found_is_projected_with_its_code_and_a_plain_sentence():
    out = project_session_reply(json.dumps({"error_code": "cwd_not_found"}) + "\n", op="status", session_id="s1")
    assert out["status"] == "failed" and out["code"] == "cwd_not_found"
    assert TEXT in out["answer"]
    assert "\\" not in out["answer"] and ":/" not in out["answer"]

"""#9124 13번 — 회원 쓰기의 '부모 폴더가 없습니다' 한 줄."""
from app.claw_pc_query_step_driver import PC_WRITE_REASONS, _pc_refusal_hint


def test_parent_missing_is_a_closed_write_reason_with_one_sentence():
    assert "parent_missing" in PC_WRITE_REASONS
    assert _pc_refusal_hint("pc_write_parent_missing") == "부모 폴더가 없습니다."


def test_a_place_the_member_may_not_write_is_said_in_plain_words():
    from app.pc_file_common import PC_WRITE_REASONS
    from padiem_ai_core.pc_action_verification import PC_ACCESS_DENIED_ANSWER
    from padiem_ai_core.pc_work_failure import pc_work_failure_answer, pc_work_failure_reason

    assert "access_denied" in PC_WRITE_REASONS
    assert _pc_refusal_hint("pc_write_access_denied") == PC_ACCESS_DENIED_ANSWER
    assert pc_work_failure_answer(pc_work_failure_reason("pc_write_access_denied")) == PC_ACCESS_DENIED_ANSWER

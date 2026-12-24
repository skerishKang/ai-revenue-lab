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


def test_a_file_the_member_may_not_read_or_that_changed_is_said_in_plain_words():
    from padiem_ai_core.pc_action_verification import PC_READ_CHANGED_ANSWER, PC_READ_DENIED_ANSWER
    from padiem_ai_core.pc_work_failure import pc_work_failure_answer, pc_work_failure_reason

    for stage, answer in (("pc_file_access_denied", PC_READ_DENIED_ANSWER),
                          ("pc_file_changed_during_read", PC_READ_CHANGED_ANSWER)):
        assert _pc_refusal_hint(stage) == pc_work_failure_answer(pc_work_failure_reason(stage)) == answer


def test_the_answer_says_the_missing_right_even_when_the_model_does_not():
    from app.pc_action_result_answer import append_pc_action_facts
    from padiem_ai_core.pc_action_verification import PC_ACCESS_DENIED_ANSWER

    answer = append_pc_action_facts("저장했습니다.", [{"tool_id": "claw.pc.write_file", "output": {
        "action_verification": {"operation": "write", "status": "failed", "reason": "access_denied", "path": "글.txt"}}}])
    assert answer.endswith("파일 글.txt: " + PC_ACCESS_DENIED_ANSWER)


def test_a_delete_the_bin_could_not_hold_is_said_as_not_deleted():
    from app.pc_action_result_answer import append_pc_action_facts
    from app.pc_file_common import PC_WRITE_REASONS as reasons
    from padiem_ai_core.pc_action_verification import PC_RECYCLE_UNAVAILABLE_ANSWER

    assert "recycle_unavailable" in reasons
    assert _pc_refusal_hint("pc_write_recycle_unavailable") == PC_RECYCLE_UNAVAILABLE_ANSWER
    answer = append_pc_action_facts("지웠습니다.", [{"tool_id": "claw.pc.delete_file", "output": {
        "action_verification": {"operation": "delete", "status": "failed", "reason": "recycle_unavailable", "path": "글.txt"}}}])
    assert answer.endswith("파일 글.txt: " + PC_RECYCLE_UNAVAILABLE_ANSWER)

"""#9124 13번 — 회원 쓰기의 '부모 폴더가 없습니다' 한 줄."""
from app.claw_pc_query_step_driver import PC_WRITE_REASONS, _pc_refusal_hint


def test_parent_missing_is_a_closed_write_reason_with_one_sentence():
    assert "parent_missing" in PC_WRITE_REASONS
    assert _pc_refusal_hint("pc_write_parent_missing") == "부모 폴더가 없습니다."

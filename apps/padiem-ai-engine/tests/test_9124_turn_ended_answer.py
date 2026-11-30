"""#9124 - the Engine's answer for a job the queue skipped because the conversation had ended."""
from __future__ import annotations

from app.claw_pc_query_step_driver import _pc_files_running

SENTENCE = "PC가 늦게 켜져서 이 작업은 하지 않았어요"


def _wait(**extra):
    return {"state": "expired", "position": None, "queue_size": None, "eta_seconds": None,
            "expires_in_seconds": 400, "reason": None, "ask_user": False, **extra}


def test_a_skipped_job_says_the_sentence_and_cannot_be_resumed():
    answer = _pc_files_running("dsp_" + "d" * 32, "notes.txt", "claw.pc.read_file",
                               _wait(code="skipped_turn_ended"))
    assert answer["status"] == "failed" and answer["code"] == "skipped_turn_ended"
    assert answer["answer"] == SENTENCE
    assert "resume" not in answer


def test_an_ordinary_expiry_keeps_its_own_code_and_text():
    answer = _pc_files_running("dsp_" + "e" * 32, "notes.txt", "claw.pc.read_file", _wait())
    assert answer["code"] == "pc_dispatch_expired" and answer["answer"] != SENTENCE

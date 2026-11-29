"""#25 — the Engine's first PC file answer carries the wait block."""
from __future__ import annotations

from app.claw_pc_query_step_driver import _pc_files_running


def test_a_running_answer_carries_the_wait_block_and_stays_resumable():
    wait = {"state": "running", "position": None, "queue_size": None,
            "eta_seconds": None, "expires_in_seconds": 400, "reason": None,
            "ask_user": False}
    answer = _pc_files_running("dsp_" + "a" * 32, "notes.txt", "claw.pc.read_file", wait)
    assert answer["status"] == "running"
    assert answer["wait"] == wait
    assert answer["resume"]["job_id"] == "dsp_" + "a" * 32


def test_an_expired_job_has_no_resume_and_says_it_never_ran():
    wait = {"state": "expired", "position": None, "queue_size": None,
            "eta_seconds": None, "expires_in_seconds": 0, "reason": None,
            "ask_user": False}
    answer = _pc_files_running("dsp_" + "b" * 32, "notes.txt", "claw.pc.read_file", wait)
    assert answer["status"] == "failed"
    assert answer["code"] == "pc_dispatch_expired"
    assert "resume" not in answer
    assert answer["wait"]["state"] == "expired"


def test_without_a_wait_block_the_answer_is_unchanged():
    answer = _pc_files_running("dsp_" + "c" * 32, "notes.txt", "claw.pc.read_file")
    assert "wait" not in answer
    assert answer["status"] == "running" and answer["resume"]

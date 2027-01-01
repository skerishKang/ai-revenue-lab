"""#9124 desktop: what the jobs door passes on for screen steps, and what the member reads about one."""
from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace

import pytest

from app import pc_helper_jobs as door
from app.oracle_mesh_desktop_words import DESKTOP_ENDS, desktop_note_ko
from app.pc_helper_desktop_door import DESKTOP_OPT_IN_HEADER, desktop_asked, desktop_fields, desktop_switch_on

TEXT = "비밀 글"
TYPE = {"v": 1, "op": "type", "chars": len(TEXT), "sha256": hashlib.sha256(TEXT.encode("utf-8")).hexdigest()}
STEP = {"dispatch_id": "dsp_" + "a" * 32, "attempt": 1, "lease_until": 1, "kind": "desktop", "command_text": None,
        "operation": None, "read_only": False, "expires_at": "2099-01-01T00:00:00Z",
        "cancel_poll_url": "https://chat.invalid/x", "cancel_token": "b" * 64}
CLICK = {"v": 1, "op": "click", "x": 1, "y": 2, "screen": "c" * 64}


def _answer(job, **options):
    answer = door._answer({"outcome": "taken", "job": job, "server_time": 1}, cancel_opt_in=True, **options)
    return answer.status_code, json.loads(answer.body)


def test_the_word_counts_only_with_this_hosts_switch():
    for enabled, said, expected in ((True, "1", True), (True, "yes", False), (False, "1", False)):
        request = SimpleNamespace(headers={DESKTOP_OPT_IN_HEADER: said},
                                  app=SimpleNamespace(state=SimpleNamespace(pc_helper_desktop_enabled=enabled)))
        assert desktop_asked(request) is expected
    assert not desktop_switch_on({}) and desktop_switch_on({"MESH_QUEUE_PC_HELPER_DESKTOP": " ON "})


def test_a_step_is_answered_whole_and_only_to_a_helper_that_runs_them():
    job = {**STEP, "desktop_op": TYPE, "desktop_text": TEXT}
    status, body = _answer(job, desktop_opt_in=True)
    assert status == 200 and body["job"] == job
    assert _answer(job)[0] == 404


def test_new_action_requires_new_helper_but_old_actions_remain_available():
    old_job = {**STEP, "desktop_op": CLICK}
    assert _answer(old_job, desktop_opt_in=True)[0] == 200
    for advanced in (
        {"v": 1, "op": "scroll", "x": 1, "y": 2, "direction": "up", "steps": 1, "screen": "c" * 64},
        {"v": 1, "op": "double_click", "x": 1, "y": 2, "screen": "c" * 64},
        {"v": 1, "op": "right_click", "x": 1, "y": 2, "screen": "c" * 64},
    ):
        new_job = {**STEP, "desktop_op": advanced}
        status, body = _answer(new_job, desktop_opt_in=True)
        assert status == 409 and body["error"]["code"] == "pc_helper_update_required"
        assert _answer(new_job, desktop_opt_in=True, desktop_actions_opt_in=True)[0] == 200


@pytest.mark.parametrize("changed", [
    {"desktop_op": {**CLICK, "x": "1"}}, {"desktop_op": {**CLICK, "more": 1}}, {"desktop_op": None},
    {"desktop_op": CLICK, "desktop_text": TEXT}, {"desktop_op": TYPE}, {"desktop_op": TYPE, "desktop_text": "다른 글"},
    {"desktop_op": CLICK, "command_text": "desktop:click\n1,2"}, {"desktop_op": CLICK, "read_only": True}])
def test_a_step_that_does_not_hold_together_is_no_answer(changed):
    assert desktop_fields({**STEP, **changed}) is None
    assert _answer({**STEP, **changed}, desktop_opt_in=True)[0] == 404


def test_the_member_reads_plain_sentences():
    assert desktop_note_ko("screen_locked") == "PC 화면이 잠겨 있습니다."
    assert desktop_note_ko("focus_changed after 3 complete inputs; do not replay") == desktop_note_ko("focus_changed")
    for what in ("click", "2 keys", "5 UTF-16 units"):
        assert "입력을 보냈습니다" in desktop_note_ko("sent %s on 1920x1080; screen effect not verified" % what)
    assert desktop_note_ko("something new") == "something new"
    assert DESKTOP_ENDS["timed_out"].startswith("모름")

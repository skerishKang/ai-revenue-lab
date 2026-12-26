"""An answer of an interactive session, as the one check leaves it.

``fixtures/pc_session_result_261225.json`` was written by the executor's own functions as they stood before
they moved here, so a difference is a change of what members' sessions are stored as.
"""
from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest

from padiem_ai_core.pc_session_result import helper_session_outcome

GOLDEN = json.loads((Path(__file__).parent / "fixtures" / "pc_session_result_261225.json").read_text("utf-8"))
JOB = {name: GOLDEN["cases"][0][name] for name in ("status", "exit_code", "session")}


def _bytes(text):
    return None if text is None else base64.b64decode(text)


@pytest.mark.parametrize("case", GOLDEN["cases"], ids=lambda case: case["name"])
def test_every_answer_is_kept_as_the_executor_kept_it(case):
    told = helper_session_outcome(case, GOLDEN["dispatch_id"], _bytes(case["stdout"]), _bytes(case["stderr"]))
    want = case["want"]
    assert told.kind == "command"
    assert (told.termination, told.exit_code, told.body, told.stream_stdout, told.stream_stderr) == (
        want["termination"], want["exit_code"], *(_bytes(want[name]) for name in ("body", "stream_stdout", "stream_stderr")))


@pytest.mark.parametrize("session", [
    None, "read", {}, {"command": "e30="}, {"command": 1, "scope": None}, {"command": "e30=", "scope": 1},
    {"command": "e30=", "scope": None, "more": 1}])
def test_a_job_that_does_not_name_its_operation_is_left_alone(session):
    assert helper_session_outcome({**JOB, "session": session}, GOLDEN["dispatch_id"], b"", b"") is None


@pytest.mark.parametrize("dispatch_id", ["", "dsp_", "dsp_" + "G" * 32, None])
def test_a_job_with_no_number_is_left_alone(dispatch_id):
    assert helper_session_outcome(JOB, dispatch_id, b"", b"") is None

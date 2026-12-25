"""A PC helper's answer to a screen step, as whoever stores it sends it to the result's steps.

``fixtures/pc_desktop_result_261225.json`` was written by the executor as it stood before its rules moved here:
the fields it sent and the picture beside them. A difference is a change of what a screen step is stored as.
"""
from __future__ import annotations

import base64
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from padiem_ai_core.pc_desktop_result import PICTURE_MEDIA, blob_payload, helper_desktop_outcome

GOLDEN = json.loads((Path(__file__).parent / "fixtures" / "pc_desktop_result_261225.json").read_text("utf-8"))
DISPATCH = SimpleNamespace(**{name: GOLDEN[name] for name in ("dispatch_id", "nonce", "node_ref")})


@pytest.mark.parametrize("case", GOLDEN["cases"], ids=lambda case: case["name"])
def test_every_answer_is_sent_as_the_executor_sent_it(case):
    told = helper_desktop_outcome(case, base64.b64decode(case["stdout"]))
    assert blob_payload(DISPATCH, told, note=told.note, media=PICTURE_MEDIA) == case["wire"]
    assert (told.kind, told.body) == ("desktop", base64.b64decode(case["picture"]))


def test_what_cannot_be_read_is_unknown_and_never_not_done():
    ends = {case["name"]: case["wire"]["termination"] for case in GOLDEN["cases"]}
    known = ["a look", "a click", "a text", "keys", "not executed", "nobody knows", "no desktop",
             "a picture that is too large", "stopped before it began"]
    assert {ends[name] for name in ends if name not in known} == {"timed_out"}
    assert ends["not executed"] == ends["stopped before it began"] == "not_executed"

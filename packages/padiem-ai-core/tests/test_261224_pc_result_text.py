"""The text of a PC result is the one the executor made before these rules moved here.

``fixtures/pc_result_text_261224.json`` was written by the executor's own functions as they stood before
the move. A changed value there means a result that arrives twice is no longer recognised as one, so a
rule may only change together with every place that stores results.
"""
from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path

import pytest

from padiem_ai_core.pc_result_text import combine_process_streams, command_text, helper_ending

GOLDEN = json.loads((Path(__file__).parent / "fixtures" / "pc_result_text_261224.json").read_text("utf-8"))


def _bytes(parts):
    return b"".join(base64.b64decode(piece) * count for piece, count in parts)


@pytest.mark.parametrize("case", GOLDEN["cases"], ids=lambda case: case["name"])
def test_text_hash_and_marks_are_the_executors_own(case):
    body = combine_process_streams(_bytes(case["stdout"]), _bytes(case["stderr"]))
    assert hashlib.sha256(body).hexdigest() == case["body_sha256"]
    text, encoding, lossy = command_text(body)
    if "text" in case:
        assert text == case["text"]
    data = text.encode("utf-8")
    assert (hashlib.sha256(data).hexdigest(), len(data)) == (case["text_sha256"], case["text_bytes"])
    assert (encoding, lossy) == (case["encoding"], case["lossy"])


@pytest.mark.parametrize("status, exit_code, ending", GOLDEN["endings"])
def test_the_ending_is_the_executors_own(status, exit_code, ending):
    assert helper_ending(status, exit_code) == (None if ending is None else tuple(ending))


def test_the_cases_cover_every_way_a_line_is_read():
    marks = {(case["encoding"], case["lossy"]) for case in GOLDEN["cases"]}
    assert {None, "cp949", "utf-8-sig", "utf-16-le", "utf-16-be", "mixed"} == {encoding for encoding, _ in marks}
    assert {lossy for _, lossy in marks} == {True, False}
    edge, over = (next(case for case in GOLDEN["cases"] if case["name"] == name)
                  for name in ("clixml_at_the_page_edge", "clixml_over_the_page"))
    assert edge["text_bytes"] < over["text_bytes"]      # the last one that is unwrapped, the first that is not

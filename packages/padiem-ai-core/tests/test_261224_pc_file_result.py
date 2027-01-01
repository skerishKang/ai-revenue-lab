"""A file a PC helper fetched becomes what the executor made of it before these rules moved here.

``fixtures/pc_file_result_261224.json`` was written by the executor's own functions as they stood before
the move: whole files of every sort, every word a helper may end with, and the document lane.
"""
from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path

import pytest

from padiem_ai_core import pc_file_result
from padiem_ai_core.pc_file_result import helper_outcome, read_shape

GOLDEN = json.loads((Path(__file__).parent / "fixtures" / "pc_file_result_261224.json").read_text("utf-8"))


def _stdout(case):
    return b"".join(base64.b64decode(piece) * count for piece, count in case["stdout"])


@pytest.mark.parametrize("case", GOLDEN["cases"], ids=lambda case: case["name"])
def test_a_fetched_file_becomes_what_the_executor_made_of_it(case):
    told = helper_outcome(case["kind"], case["status"], case["exit_code"], _stdout(case), base64.b64decode(case["stderr"]))
    assert {"kind": told.kind, "termination": told.termination, "exit_code": told.exit_code,
            "body_sha256": hashlib.sha256(told.body).hexdigest(), "body_bytes": len(told.body),
            "image": told.content_is_image} == {
        key: value for key, value in case["expected"].items() if key != "payload_sha256"}


def test_an_unknown_kind_or_status_is_left_alone():
    assert helper_outcome("desktop", "ok", 0, b"x", b"") is None
    assert helper_outcome("command", "other", 0, b"x", b"") is None


def test_the_pc_is_asked_for_a_small_picture_only_where_no_codec_is_here(monkeypatch):
    big = b"\x89PNG\r\n\x1a\n" + b"\xff" * pc_file_result.IMAGE_WIRE_PREVIEW_THRESHOLD
    asked = []
    assert read_shape(big, preview=lambda: asked.append(1) or b"small").body.endswith(base64.b64encode(b"small"))
    assert asked == [1]
    monkeypatch.setattr(pc_file_result, "image_for_transport", lambda raw, mime: (b"codec", "image/jpeg"))
    assert read_shape(big, preview=lambda: asked.append(2)).body.endswith(base64.b64encode(b"codec"))
    assert asked == [1]


@pytest.mark.parametrize("raw", [b"\x81\x8eCP949", b"PK\x03\x04docx", b"%PDF-1.7", b"\xff\xd8\xffjpg"])
def test_original_envelope_round_trips_and_rejects_corruption(raw):
    envelope = pc_file_result.original_for_transport(raw)
    assert pc_file_result.original_from_transport(envelope) == raw
    assert pc_file_result.read_shape(raw, original=True).body == envelope
    with pytest.raises(ValueError):
        pc_file_result.original_from_transport(envelope + b"x")
    assert pc_file_result.is_original_ref(pc_file_result.mark_original_ref("run-x:pc_file_exchange:" + "a" * 24))
    assert not pc_file_result.is_original_ref("orig_model:read_file:" + "a" * 24)

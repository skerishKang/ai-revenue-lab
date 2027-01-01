"""The PC picker shows a fixed reason and next step for known failures.

The headless harness drives the shipped script under Node for both the Chat copy and
the council copy.  The server checks pin the one code change on /api/pc/result and
prove that /api/pc/file still returns the same status codes and body shapes the
council app already consumes.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import locale_bundle  # noqa: E402
import app.pc_file_exchange_routes as exchange  # noqa: E402
from _support import pc_file_exchange_component_source as sheets  # noqa: E402
from _support.pc_file_exchange import (  # noqa: E402
    _Request, _answer, _finished, _state, pairing,
)

HARNESS = Path(__file__).with_name("pc_pick_reason_harness.js")


def _run_node(script: str) -> subprocess.CompletedProcess[str]:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed in this runner")
    completed = subprocess.run(
        [node, str(HARNESS), script, str(locale_bundle.SOURCE)],
        cwd=sheets.chat_root(), capture_output=True, text=True, encoding="utf-8",
        timeout=120,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert "PC_PICK_REASON=PASS" in completed.stdout
    assert "FAIL" not in completed.stdout
    return completed


def test_the_six_reasons_unknown_failure_and_retry_pass_under_node_for_chat():
    _run_node(sheets.static_path("pc-file-exchange.js"))


def test_the_same_reasons_pass_under_node_for_the_council_copy():
    _run_node(sheets.council_path("pc-file-exchange.js"))


def test_the_council_inline_copy_has_every_fixed_sentence():
    source = sheets.council_source()
    for key in (
        "pc-exchange-file-locked", "pc-exchange-file-changed", "pc-exchange-file-too-large",
        "pc-exchange-file-not-found", "pc-exchange-pc-unavailable", "pc-exchange-file-unsupported",
    ):
        assert f'"{key}":' in source, key


def test_output_too_large_is_distinguished_from_no_answer_with_same_error_shape(monkeypatch):
    dispatch = "dsp_" + "7" * 32
    state, _captured, _link, _ = _state(monkeypatch)
    _finished(state, dispatch_id=dispatch, kind="command", text="{}",
              state_name="failed", termination="output_too_large")
    status, body = _answer(pairing.run(exchange.pc_file_exchange_result(
        _Request(state, query={"dispatch_id": dispatch}, method="GET")
    )))
    assert status == 422
    assert set(body) == {"ok", "error"}
    assert body["ok"] is False
    assert body["error"]["code"] == "pc_file_too_large"
    assert "20" not in body["error"].get("message", "")


def test_api_pc_file_statuses_and_shapes_are_unchanged_for_the_council_app(monkeypatch):
    dispatch = "dsp_" + "8" * 32
    state, _captured, _link, _ = _state(monkeypatch)
    document = b"PK\x03\x04council-document-bytes"
    _finished(state, dispatch_id=dispatch, kind="read", text=document)
    state.history_store.dispatches[dispatch]["file_path"] = "C:/Users/qa/보고서.hwpx"

    answer = pairing.run(exchange.pc_file_exchange_file(
        _Request(state, query={"dispatch_id": dispatch}, method="GET")
    ))
    assert answer.status_code == 200
    assert answer.body == document
    assert answer.headers["x-padiem-pc-content-sha256"] == hashlib.sha256(document).hexdigest()

    # Unknown dispatch keeps the same 404 error shape the council reference section reads.
    missing = pairing.run(exchange.pc_file_exchange_file(
        _Request(state, query={"dispatch_id": "dsp_" + "9" * 32}, method="GET")
    ))
    missing_body = json.loads(missing.body.decode("utf-8"))
    assert missing.status_code == 404
    assert set(missing_body) == {"ok", "error"}
    assert missing_body["ok"] is False and missing_body["error"]["code"] == "pc_dispatch_not_found"

    # A still-working dispatch keeps the same 409 error shape too.
    pending = "dsp_" + "a" * 32
    state.history_store.dispatches[pending] = {
        "dispatch_id": pending, "user_id": pairing.OWNER, "run_id": "run-5895", "kind": "read",
        "state": "pending", "expires_at": "2099-01-01T00:00:00.000Z",
        "command_id": "cmd-1", "revision_ref": "rev-1",
    }
    not_ready = pairing.run(exchange.pc_file_exchange_file(
        _Request(state, query={"dispatch_id": pending}, method="GET")
    ))
    not_ready_body = json.loads(not_ready.body.decode("utf-8"))
    assert not_ready.status_code == 409
    assert set(not_ready_body) == {"ok", "error"}
    assert not_ready_body["error"]["code"] == "oracle_mesh_result_not_ready"

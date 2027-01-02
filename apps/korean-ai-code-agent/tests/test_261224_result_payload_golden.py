"""The whole result payload is byte for byte the one built before its text rules moved to the shared core.

The expected hashes were made with the executor as it stood before the move; see the core's own test,
packages/padiem-ai-core/tests/test_261224_pc_result_text.py, for the texts themselves.
"""
from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from padiem_ai_core.pc_shell_selection import PC_SHELL_STREAMS_PREFIX

from kagent.local_agent_helper_results import completed_helper_job
from kagent.local_agent_result_payload import result_payload

GOLDEN = json.loads((Path(__file__).resolve().parents[3] / "packages" / "padiem-ai-core" / "tests" / "fixtures"
                     / "pc_result_text_261224.json").read_text("utf-8"))
DISPATCH, NONCE, NODE = "dsp_" + "a" * 32, "b" * 64, "node//golden"


def _bytes(parts):
    return b"".join(base64.b64decode(piece) * count for piece, count in parts)


def _helper_job(status, exit_code, stdout=b"", stderr=b""):
    job = {"dispatch_id": DISPATCH, "nonce": NONCE, "node_ref": NODE, "status": status, "exit_code": exit_code}
    for name, data in (("stdout", stdout), ("stderr", stderr)):
        job[name + "_b64"] = base64.b64encode(data).decode("ascii")
        job[name + "_sha256"] = hashlib.sha256(data).hexdigest()
    return completed_helper_job(SimpleNamespace(
        _helper_results=True, _queue_origin="https://queue.invalid", _post=lambda path, body: (200, {"ok": True, "job": job})))


def _payload(command, body):
    dispatch = SimpleNamespace(kind="command", dispatch_id=DISPATCH, nonce=NONCE, node_ref=NODE, command_text=command)
    return result_payload(dispatch, SimpleNamespace(termination="exited", exit_code=0, body=body))


def _shell(name):
    return f"$env:PADIEM_MCP_COMMAND_B64=AAAA;$env:PADIEM_MCP_SHELL='{name}';x"


@pytest.mark.parametrize("case", GOLDEN["cases"], ids=lambda case: case["name"])
def test_every_lane_sends_the_payload_it_sent_before(case):
    stdout, stderr = _bytes(case["stdout"]), _bytes(case["stderr"])
    record = (PC_SHELL_STREAMS_PREFIX + base64.b64encode(stdout).decode("ascii") + ":"
              + base64.b64encode(stderr).decode("ascii") + "\r\n").encode("ascii")
    sent = {
        "helper": result_payload(*_helper_job("ok", 0, stdout, stderr)),
        "system_powershell": _payload(_shell("powershell"), record),
        "system_cmd": _payload(_shell("cmd"), record),
        "plain": _payload("dir", stdout + stderr),
    }
    assert {lane: hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
            for lane, payload in sent.items()} == case["payload_sha256"]


@pytest.mark.parametrize("status, exit_code, ending", GOLDEN["endings"])
def test_a_helper_job_ends_with_the_word_it_ended_with_before(status, exit_code, ending):
    relayed = _helper_job(status, exit_code)
    assert (relayed and [relayed[1].termination, relayed[1].exit_code]) == ending


FILES = json.loads((Path(__file__).resolve().parents[3] / "packages" / "padiem-ai-core" / "tests" / "fixtures"
                    / "pc_file_result_261224.json").read_text("utf-8"))


@pytest.mark.parametrize("case", FILES["cases"], ids=lambda case: case["name"])
def test_a_file_the_helper_fetched_is_sent_as_it_was_before(case):
    stdout, stderr = _bytes(case["stdout"]), base64.b64decode(case["stderr"])
    job = {"dispatch_id": DISPATCH, "nonce": NONCE, "node_ref": "n", "status": case["status"],
           "exit_code": case["exit_code"], "kind": case["kind"]}
    for name, data in (("stdout", stdout), ("stderr", stderr)):
        job[name + "_b64"] = base64.b64encode(data).decode("ascii")
        job[name + "_sha256"] = hashlib.sha256(data).hexdigest()
    dispatch, outcome = completed_helper_job(SimpleNamespace(
        _helper_results=True, _queue_origin="https://queue.invalid", _trace_read=lambda *args, **facts: None,
        _post=lambda path, body: (200, {"ok": True, "job": job})))
    expected = case["expected"]
    assert (dispatch.kind, outcome.termination, outcome.exit_code, outcome.content_is_image) == (
        expected["kind"], expected["termination"], expected["exit_code"], expected["image"])
    assert hashlib.sha256(outcome.body).hexdigest() == expected["body_sha256"]
    if case["name"] == "read-cp949":
        # #10681: a Notepad cp949 file is read as Korean, not refused as binary.
        assert outcome.body.decode("utf-8").strip() == "홍길동 계정의 한글 폴더"
    if expected["payload_sha256"] is not None:
        payload = json.dumps(result_payload(dispatch, outcome), sort_keys=True, separators=(",", ":")).encode()
        assert hashlib.sha256(payload).hexdigest() == expected["payload_sha256"]

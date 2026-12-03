"""#9124: the route's answer to a page reply the queue can no longer take is final, and it is logged.

A fake queue stands in for the real one (that is tested beside the queue). The journal line carries the
status, the code and the hashed dispatch id only: never the reply, the nonce or a path.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging

from app.oracle_mesh_result_routes import _page_result
from padiem_ai_core.pc_detached_page import PAGE_COMMAND_TEXT

OWNER = "usr_" + "a" * 32
JOB = "dsp_" + "e" * 32
PAGE_OP = {"op": "output_page", "job_id": JOB, "offset": 6, "length": 4}
DISPATCH = {"dispatch_id": "dsp_" + "9" * 32, "user_id": OWNER, "run_id": "chat_pcq_" + "1" * 32, "command_id": "cmd-9",
            "kind": "command", "command_text": PAGE_COMMAND_TEXT, "receipt_ref": None}
RAW = b"PADIEM_DETACHED_PART:6:10:" + base64.b64encode(b"abcd")


class Store:
    def __init__(self, finished):
        self.finished = finished

    async def record_oracle_mesh_first_result(self, **_):
        return True

    async def store_oracle_mesh_page_result(self, **_):
        return True

    async def finish_oracle_mesh_dispatch(self, **_):
        return self.finished


def _answer(finished):
    wire = {"dispatch_id": DISPATCH["dispatch_id"], "nonce": "nonce-value-123", "termination": "exited",
            "exit_code": 0, "content_utf8": RAW.decode(), "content_sha256": hashlib.sha256(RAW).hexdigest(),
            "content_bytes": len(RAW)}
    return asyncio.run(_page_result(Store(finished), DISPATCH, wire, RAW, "preview", PAGE_OP))


def test_a_page_the_queue_says_has_ended_is_410_with_a_code_and_one_journal_line(caplog):
    with caplog.at_level(logging.WARNING, logger="app.oracle_mesh_read_return_routes"):
        response = _answer("page_gone")
    assert response.status_code == 410
    assert json.loads(response.body)["error"]["code"] == "oracle_mesh_page_gone"
    lines = [r.getMessage() for r in caplog.records if "stage=page_refused" in r.getMessage()]
    assert len(lines) == 1 and "status=410" in lines[0] and "code=oracle_mesh_page_gone" in lines[0]
    assert "nonce-value-123" not in lines[0] and "PADIEM_DETACHED_PART" not in lines[0]


def test_a_queue_that_did_not_finish_the_page_is_still_a_503_and_is_logged(caplog):
    with caplog.at_level(logging.WARNING, logger="app.oracle_mesh_read_return_routes"):
        response = _answer(False)
    assert response.status_code == 503
    lines = [r.getMessage() for r in caplog.records if "stage=page_refused" in r.getMessage()]
    assert len(lines) == 1 and "status=503" in lines[0] and "code=oracle_mesh_dispatch_unavailable" in lines[0]


def test_a_finished_page_is_200_and_logs_no_refusal(caplog):
    with caplog.at_level(logging.WARNING, logger="app.oracle_mesh_read_return_routes"):
        assert _answer(True).status_code == 200
    assert not [r for r in caplog.records if "page_refused" in r.getMessage()]

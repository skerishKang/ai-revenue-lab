"""#9124 files level 5: the jobs door passes a whole-file read by the reads switch, and the panel says why it failed."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import app.pc_file_exchange_routes as exchange  # noqa: E402
import _support.pc_device_pairing as pairing  # noqa: E402
from _support.pc_file_exchange import _answer, _finished, _Request, _state  # noqa: E402
from _support.pc_helper_door_take import FILES, FILES_LEVEL_HEADER, Queue, take  # noqa: E402
from padiem_ai_core.pc_action_verification import PC_READ_CHANGED_ANSWER, PC_READ_DENIED_ANSWER  # noqa: E402

WRITES = "MESH_QUEUE_PC_HELPER_FILE_WRITES"
WHOLE = {"v": 1, "op": "read_file", "root": "D:/문서", "relative": "글.md", "max_bytes": 20_000_000}
JOB = {"file_op": WHOLE, "kind": "read", "command_text": None}


@pytest.mark.parametrize("reads,writes,said,level,given", [
    ("on", "off", "5", 5, True), ("on", "on", "5", 5, True), (None, "on", "5", 4, False), ("off", "off", "5", None, False),
    ("on", "on", "4", 4, False), ("on", "off", "4", 2, False), ("on", "on", "two", None, False)])
def test_the_level_that_is_passed_follows_the_two_switches(reads, writes, said, level, given):
    queue = Queue(JOB)
    status, answer = take(reads, {**FILES, FILES_LEVEL_HEADER: said}, queue, **{WRITES: writes})
    assert status == 200 and (answer["job"].get("file_op") == WHOLE) is given
    assert queue.calls[0][1].get("files_level") == level
    if given:
        assert answer["job"]["kind"] == "read" and answer["job"]["command_text"] is None


@pytest.mark.parametrize("said,code,message,expected", [
    ("PADIEM_PC_FILE_ERROR:access_denied", None, PC_READ_DENIED_ANSWER, 422),
    ("PADIEM_PC_FILE_ERROR:changed_during_read", None, PC_READ_CHANGED_ANSWER, 422),
    ("Access to D:/문서/글.md is denied", "pc_dispatch_failed", None, 502)])
def test_the_panel_says_why_a_fetch_failed_and_keeps_its_general_answer_for_the_rest(monkeypatch, said, code, message, expected):
    state, _captured, _link, _ = _state(monkeypatch)
    dispatch = "dsp_" + "e" * 32
    _finished(state, dispatch_id=dispatch, kind="read", text=said, state_name="failed")
    status, body = _answer(pairing.run(exchange.pc_file_exchange_result(
        _Request(state, query={"dispatch_id": dispatch}, method="GET"))))
    assert status == expected and body.get("ok") is not True
    if message:
        assert body["error"]["message"] == message and body["error"]["code"] != "pc_dispatch_failed"
    else:
        assert body["error"]["code"] == code and "D:/" not in str(body)

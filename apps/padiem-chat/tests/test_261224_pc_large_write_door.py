"""#9124 files level 7: the jobs door hands a large write over without its bytes, and the bytes to who holds it."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from _support.pc_helper_door_take import FILES, FILES_LEVEL_HEADER, Queue, take  # noqa: E402
from app.pc_helper_job_data_door import data_ask, job_data_answer  # noqa: E402
from padiem_ai_core import pc_file_op_wire as wire  # noqa: E402

WRITES = "MESH_QUEUE_PC_HELPER_FILE_WRITES"
LARGE = {"v": 1, "op": "write_large", "root": "D:/문서", "relative": "큰 글.txt", "backup_day": "2026-12-24",
         "backup_keep_days": 7, "append": False, "create_parents": False, "bytes": 1_200_000, "sha256": "a" * 64}
JOB = {"file_op": LARGE, "file_data": {}, "read_only": False}
ASK = {"node": "node//helper-direct-alpha", "dispatch_id": "dsp_" + "a" * 32, "attempt": 1, "offset": 262_144}


@pytest.mark.parametrize("reads,writes,said,level", [
    ("on", "on", "7", 7), (None, "on", "7", 7), ("on", "off", "7", 6), ("off", "off", "7", None),
    ("on", "on", "6", 6), (None, "on", "6", 4)])
def test_a_large_write_goes_to_a_helper_of_its_level_while_the_writes_switch_is_on(reads, writes, said, level):
    queue = Queue(JOB)
    status, answer = take(reads, {**FILES, FILES_LEVEL_HEADER: said}, queue, **{WRITES: writes})
    assert status == 200 and queue.calls[0][1].get("files_level") == level
    given = level == 7
    assert (answer["job"].get("file_op") == LARGE) is given
    if given:
        assert answer["job"]["file_data"] == {} and answer["job"]["command_text"] is None


@pytest.mark.parametrize("data", [None, {"content": ""}, {"content": "eA=="}, []])
def test_a_large_write_that_carries_anything_beside_its_name_is_no_job(data):
    status, answer = take("on", {**FILES, FILES_LEVEL_HEADER: "7"}, Queue({**JOB, "file_data": data}), **{WRITES: "on"})
    assert status == 404 and "job" not in answer


def test_the_body_of_an_ask_for_bytes_is_closed():
    assert data_ask(json.dumps(ASK).encode()) == ASK
    for change in ({"node": 1}, {"dispatch_id": "dsp_x"}, {"attempt": "1"}, {"attempt": True}, {"offset": 1.0}, {"more": 1}):
        assert data_ask(json.dumps({**ASK, **change}).encode()) is None, change
    assert data_ask(json.dumps({"node": ASK["node"]}).encode()) is None and data_ask(b"{") is None


@pytest.mark.parametrize("outcome,status", [
    ({"outcome": "piece", "offset": 0, "size": 9, "content": "eA==", "server_time": 5}, 200),
    ({"outcome": "unknown"}, 404), ({"outcome": "limited", "retry_after": 7}, 429), (None, 503), (OSError(), 503),
    ({"outcome": "piece", "offset": 0, "size": 9, "content": None, "server_time": 5}, 404)])
def test_the_answers_an_ask_for_bytes_can_get(outcome, status):
    import asyncio

    calls = []

    async def call(name, **arguments):
        calls.append((name, arguments))
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    answer = asyncio.run(job_data_answer(call, ASK, b"raw", {"public": "x"}))
    assert answer.status_code == status and calls[0][0] == "read_pc_helper_job_data"
    assert {key: calls[0][1][key] for key in ASK} == ASK
    if status == 200:
        assert json.loads(answer.body)["piece"] == {"offset": 0, "size": 9, "content": "eA=="}
    if status == 429:
        assert answer.headers["Retry-After"] == "7"


def test_a_name_that_is_not_checked_is_no_large_write():
    assert wire.checked_file_op(LARGE) == LARGE and wire.is_change(LARGE) and wire.op_job(LARGE) == "write"
    for change in ({"bytes": -1}, {"bytes": True}, {"sha256": "A" * 64}, {"relative": "../밖.txt"}, {"relative": "CON"},
                   {"root": "//server/share"}, {"content": "x"}):
        assert wire.checked_file_op({**LARGE, **change}) is None, change


EDIT = {"v": 1, "op": "edit_large", "root": "D:/문서", "relative": "글.txt", "backup_day": "2026-12-24",
        "backup_keep_days": 7, "replace_all": False, "preview_bytes": 2048, "old_bytes": 10, "old_sha256": "a" * 64,
        "new_bytes": 900_000, "new_sha256": "b" * 64}


@pytest.mark.parametrize("writes,said,level,given", [
    ("on", "8", 8, True), ("on", "7", 7, False), ("off", "8", 6, False)])
def test_a_large_edit_needs_the_level_after_and_the_same_switch(writes, said, level, given):
    queue = Queue({"file_op": EDIT, "file_data": {}, "read_only": False})
    status, answer = take("on", {**FILES, FILES_LEVEL_HEADER: said}, queue, **{WRITES: writes})
    assert status == 200 and queue.calls[0][1].get("files_level") == level
    assert (answer["job"].get("file_op") == EDIT) is given


def test_a_large_edit_names_two_texts_in_one_order():
    assert wire.checked_file_op(EDIT) == EDIT and wire.op_job(EDIT) == "edit" and wire.is_change(EDIT)
    assert list(wire.payload_sizes(EDIT).items()) == [("old", 10), ("new", 900_000)]
    assert wire.payload_sizes(LARGE) == {"content": 1_200_000}
    for change in ({"old_bytes": 0}, {"new_bytes": -1}, {"new_sha256": "x"}, {"replace_all": 1}, {"bytes": 1}):
        assert wire.checked_file_op({**EDIT, **change}) is None, change

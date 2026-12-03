"""Ops issue 102: a finished whole-file read of 8,640,000 bytes must come back.

Production on 12-03: the PC read the file in about 9 s. The first lookup then spent
74-78 s copying the original into the queue's output store, one part per queue call
(0.23-0.37 s each), inside the Engine's call to Chat. That call and the connector
both give up at 60 s, so the lookup was lost both times. The answer that did come back
pointed at has_more/next_cursor, yet pc_shell_read with that job id and an offset
returned the same preview again, so the rest of the file could not be read.

These tests drive the same lookups against a queue that charges each part its
production time: every lookup must end inside the 60 s window, the Engine must find
the stored copy complete, and pc_shell_read must page through it to the last byte.
#9365 bounds each pc_shell_read reply, so a whole-copy read is paged; see
test_9365_reply_message_size.py for the reply size itself.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from types import SimpleNamespace

import pytest

from _support.stored_read_fixture import (
    USER,
    SUBJECT,
    DEVICE,
    JOB,
    RUN,
    WINDOW_SECONDS,
    _file_text,
    _Clock,
    _Queue,
    _Conversation,
    _World,
)
from app import mcp_gateway_execution as execution
from app import mcp_gateway_shell as shell
from app.queue_store_proxy import QueueForwardingHistoryStore
from padiem_ai_core.output_store import PC_OUTPUT_PART_BYTES
from padiem_ai_core.pc_tool_limits import MEMBER_LIMITS


def test_the_8640000_byte_read_comes_back_inside_the_window(monkeypatch):
    world = _World(monkeypatch, text=_file_text(120_000))
    assert len(world.raw) == 8_640_000
    answers = []
    while len(answers) < 10:
        started = world.clock.now
        answers.append((world.lookup(), world.clock.now - started))
        if answers[-1][0]["status"] != "running":
            break
    # No lookup outlives the Engine's call to Chat or the connector's wait.
    assert [seconds for _, seconds in answers if seconds >= WINDOW_SECONDS] == []
    final = answers[-1][0]
    assert final["status"] == "completed"
    assert final["output"]["output_ref"]["size"] == len(world.raw)
    # The Engine was asked once, when the stored copy was already complete.
    assert world.engine.calls == [{"seconds": 0, "parts": 0}]
    running = [answer for answer, _ in answers[:-1]]
    assert running, "one window cannot carry 8.6 MB at the measured part time"
    assert {answer["code"] for answer in running} == {"pc_output_staging"}
    assert all(answer["resume"] == {"tool": "pc_read", "argument": "job_id", "job_id": JOB}
               for answer in running)
    staged = [answer["staged_bytes"] for answer in running]
    assert staged == sorted(staged) and staged[-1] < len(world.raw)
    assert all(answer["content_bytes"] == len(world.raw) for answer in running)
    # Each byte crossed to the queue once: a later lookup resumes, it never starts over.
    assert world.queue.appended == len(world.raw)


def test_pc_shell_read_pages_the_stored_copy_to_the_last_byte(monkeypatch):
    world = _World(monkeypatch, text=_file_text(20_000))

    async def engine_preview(request, **kwargs):
        return {"status": "completed", "output": world.text[:4096]}

    monkeypatch.setattr(execution, "_resume_pc_files", engine_preview)
    pieces, offset, page = [], 0, {}
    for _ in range(200):
        started = world.clock.now
        page = world.shell_read(offset)
        assert world.clock.now - started < WINDOW_SECONDS
        if page["status"] == "running":
            assert page["code"] == "pc_output_staging"
            continue
        assert page["status"] == "completed", page
        assert "next_offset" in page, "the same preview again, with no byte position to go on from"
        pieces.append(page["output"])
        offset = page["next_offset"]
        if page["eof"]:
            break
    assert page.get("eof") is True
    assert "".join(pieces) == world.text
    assert page["output_ref"]["size"] == len(world.raw)


def test_the_stored_copy_resumes_where_the_queue_committed():
    text = _file_text(20_000)
    raw = text.encode("utf-8")
    clock = _Clock()
    queue = _Queue(clock, raw=raw, state="done")
    store = QueueForwardingHistoryStore(_Conversation(raw), queue)
    owner = dict(user_id=USER, subject_id=SUBJECT, run_id=RUN, device_id=DEVICE, dispatch_id=JOB)
    first = asyncio.run(store.store_pc_output(**owner, content=text,
                                              stop_when=lambda: queue.appends >= 3))
    assert first == {"pending": True, "offset": queue.appended, "size": len(raw)}
    assert queue.appends == 3
    ref = asyncio.run(store.store_pc_output(**owner, content=text))
    expected = hashlib.sha256(json.dumps(["pc_tool", JOB, hashlib.sha256(raw).hexdigest()],
                                         separators=(",", ":")).encode()).hexdigest()
    assert ref["handle"] == expected and ref["size"] == len(raw)
    assert queue.appended == len(raw)
    parts = queue.appends
    assert asyncio.run(store.store_pc_output(**owner, content=text))["handle"] == expected
    assert queue.appends == parts


@pytest.mark.parametrize("case", ["small", "picture", "running"])
def test_small_picture_and_running_reads_go_to_the_engine_untouched(monkeypatch, case):
    text = {"small": "짧은 글\n",
            "picture": "PADIEM_IMAGE_CONTENT:image/png:" + base64.b64encode(b"\x89PNG" * 40_000).decode(),
            "running": _file_text(20_000)}[case]
    world = _World(monkeypatch, text=text, state="received" if case == "running" else "done")
    seen = []

    async def engine(**kwargs):
        seen.append(world.queue.appends)
        return SimpleNamespace(answer=json.dumps({"status": "running", "job_id": JOB}))

    world.engine.start = engine
    result = world.lookup()
    assert seen == [0], "nothing is copied before the Engine is asked"
    assert result["status"] == "running" and result.get("code") != "pc_output_staging"


def test_the_cut_preview_names_the_tool_that_reads_on():
    from app.mcp_pc_read_output import read_continuation

    note = read_continuation({"dispatch_id": JOB, "output_ref": {"size": 8_640_000}})
    assert "pc_shell_read" in note and JOB in note and "offset" in note



def _whole_copy_read(world, *, offset, length):
    """pc_shell_read on the finished read: the copy is staged on the first calls, then paged."""
    for _ in range(200):
        page = world.shell_read(offset, length=length)
        if page["status"] != "running":
            return page
    raise AssertionError("the stored copy never finished staging")


def test_an_admin_read_of_the_whole_stored_copy_comes_back_in_replies(monkeypatch):
    # #9365 changed this contract: one reply is held to the MCP message size, so the
    # whole copy never comes back in one answer; the first window names where to go on.
    world = _World(monkeypatch, text=_file_text(120_000))
    assert len(world.raw) == 8_640_000
    page = _whole_copy_read(world, offset=0, length=len(world.raw))
    assert page["status"] == "completed", page
    assert 0 < page["bytes_returned"] < len(world.raw)
    assert page["offset"] == 0 and page["next_offset"] == page["bytes_returned"]
    assert page["eof"] is False
    assert page["output"] == world.raw[:page["next_offset"]].decode("utf-8")


def test_a_long_read_from_the_middle_is_joined_at_character_boundaries(monkeypatch):
    world = _World(monkeypatch, text=_file_text(120_000))
    offset, length, raw = 100_001, 300_000, world.raw
    start = offset
    while raw[start] & 0xC0 == 0x80:
        start += 1
    end = offset + length
    while raw[end] & 0xC0 == 0x80:
        end -= 1
    # One reply is bounded, so the range comes back in replies that meet at next_offset.
    pieces, cursor, page = [], offset, {}
    for _ in range(20):
        page = _whole_copy_read(world, offset=cursor, length=end - cursor)
        assert page["status"] == "completed", page
        assert page["offset"] == (cursor if pieces else start)
        assert page["bytes_returned"] == page["next_offset"] - page["offset"]
        assert page["output"] == raw[page["offset"]:page["next_offset"]].decode("utf-8")
        pieces.append(page["output"])
        cursor = page["next_offset"]
        if cursor == end:
            break
    assert cursor == end and "".join(pieces) == raw[start:end].decode("utf-8")
    assert page["eof"] is False


def test_a_member_read_is_held_to_the_grade_value(monkeypatch):
    from app.mcp_gateway_shell import validate_pc_shell_read_arguments
    grade = MEMBER_LIMITS.shell_read_max_bytes
    assert grade == 65_536
    over = {"job_id": JOB, "offset": 0, "length": grade + 1}
    assert validate_pc_shell_read_arguments(over, max_read_bytes=grade) is False
    assert validate_pc_shell_read_arguments(over, max_read_bytes=None) is True
    world = _World(monkeypatch, text=_file_text(120_000))
    page = _whole_copy_read(world, offset=0, length=grade)
    assert page["status"] == "completed", page
    assert grade - 4 < page["bytes_returned"] <= grade
    assert page["output"] == world.raw[:page["next_offset"]].decode("utf-8")
    assert page["eof"] is False


def test_a_long_read_stops_at_the_response_budget_and_names_where_to_go_on(monkeypatch):
    world = _World(monkeypatch, text=_file_text(120_000))
    _whole_copy_read(world, offset=0, length=len(world.raw))
    monkeypatch.setattr(shell, "PC_SHELL_READ_LONG_POLL_SECONDS", 0)
    page = world.shell_read(0, length=len(world.raw))
    assert page["status"] == "completed", page
    assert 0 < page["bytes_returned"] <= PC_OUTPUT_PART_BYTES
    assert page["eof"] is False
    assert page["next_offset"] == page["offset"] + page["bytes_returned"]
    assert page["output"] == world.raw[:page["next_offset"]].decode("utf-8")

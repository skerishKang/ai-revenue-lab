"""A page of a helper-run job comes from what the helper reported, never from the PC.

One job goes the PC helper's way and one the executor's, on the real Chat store, queue RPC,
page store and report inbox (the ``Loop`` of test_9124_helper_commands.py). For the executor's
job a stand-in PC answers page requests by the page script's own rule, through the real result
handler. Both must read the same.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from pathlib import Path
import sys

import pytest

QUEUE = Path(__file__).resolve().parents[1]
for _path in (QUEUE, QUEUE.with_name("padiem-chat")):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from app import pc_running_page as paging  # noqa: E402
from app.oracle_mesh_result_routes import _page_result  # noqa: E402
from padiem_ai_core.pc_detached_page import PART_PREFIX  # noqa: E402
from test_9124_helper_commands import (  # noqa: E402,F401  (make_loop is the fixture)
    OTHER, OWNER, _run, make_loop,
)

SHELL = {"op": "shell", "detached": True}
TEXT = "첫 줄: 한글 출력\n둘째 줄 끝".encode("utf-8")
PAGES = "SELECT COUNT(*) FROM queue_background_dispatch WHERE json_extract(job_operation_json,'$.op')='output_page'"


async def stage(loop, number):
    return await loop.stage(background=True, operation=SHELL, run="run_" + format(number, "032x"))


async def helper_job(loop, *, stdout=b"", stderr=b"", piece=7):
    """A job its helper took and is still running, with this much of its output reported."""
    key = await loop.enrolled()
    await loop.take(key)
    job = await stage(loop, 1)
    assert loop.helper_row(job)[0] == "assigned"
    assert (await loop.take(key))["dispatch_id"] == job
    seq = 1
    for kind, data in (("stdout", stdout), ("stderr", stderr)):
        for start in range(0, len(data), piece):
            answer = await loop.report(key, job, seq, {
                "kind": kind, "data": base64.b64encode(data[start:start + piece]).decode("ascii")})
            assert answer.json()["received"] == "accepted"
            seq += 1
    return key, job, seq


async def both_jobs(loop, **reported):
    """(the helper's job, the executor's job), both running."""
    console = await stage(loop, 2)             # before any helper asked: the executor's
    assert loop.helper_row(console) is None
    _key, job, _seq = await helper_job(loop, **reported)
    assert await loop.authority.claim_oracle_mesh_dispatch(
        dispatch_id=console, nonce_sha256=hashlib.sha256(b"executor").hexdigest())
    return job, console


def read(loop, job, offset, length, *, user=OWNER, wait=0.6):
    return paging.read_running_job_page(
        loop.chat.state.history_store, user_id=user, job_id=job, offset=offset, length=length,
        wait_seconds=wait)


async def a_pc(loop, output):
    """The PC of the old way: each page request answered from ``running.bin`` as the script does."""
    history, answered = loop.chat.state.history_store, set()
    while True:
        for row in loop.queue_db.execute(
                "SELECT d.*, b.job_operation_json AS op FROM oracle_mesh_dispatch AS d "
                "JOIN queue_background_dispatch AS b ON b.dispatch_id=d.dispatch_id "
                "WHERE d.state='pending' AND json_extract(b.job_operation_json,'$.op')='output_page'").fetchall():
            row = dict(row)
            if row["dispatch_id"] in answered:
                continue
            answered.add(row["dispatch_id"])
            page = json.loads(row["op"])
            at, total = page["offset"], len(output or b"")
            raw = (b"PADIEM_DETACHED_PART_GAP" if output is not None and at > total else
                   PART_PREFIX + b"%d:%d:" % (at, total)
                   + base64.b64encode((output or b"")[at:at + page["length"]]))
            nonce = "a" * 64
            assert await loop.authority.claim_oracle_mesh_dispatch(
                dispatch_id=row["dispatch_id"], nonce_sha256=hashlib.sha256(nonce.encode()).hexdigest())
            await _page_result(history, row, {
                "dispatch_id": row["dispatch_id"], "nonce": nonce, "termination": "exited", "exit_code": 0,
                "content_bytes": len(raw), "content_sha256": hashlib.sha256(raw).hexdigest()},
                raw, "first", page)
        await asyncio.sleep(0.02)


#: name -> (what the job has printed so far, offset, length)
READS = {
    "from-the-start": (TEXT, 0, 4096),
    "a-short-page": (TEXT, 0, 5),
    "cut-inside-a-character": (TEXT, 1, 9),
    "less-than-one-character": (TEXT, 0, 2),
    "the-last-bytes": (TEXT, len(TEXT) - 4, 4096),
    "at-the-end": (TEXT, len(TEXT), 4096),
    "past-the-end": (TEXT, len(TEXT) + 1, 4096),
    "nothing-printed-yet": (b"", 0, 4096),
    "nothing-printed-yet-and-an-offset": (b"", 5, 4096),
    "not-text": (b"\xff\xfe\x00abc", 0, 4096),
    "an-unfinished-character-at-the-end": (TEXT + "끝".encode("utf-8")[:2], len(TEXT), 4096),
}


@pytest.mark.parametrize("name", READS)
def test_both_ways_read_the_same_page_and_only_the_old_one_asks_the_pc(make_loop, name):
    output, offset, length = READS[name]

    async def run():
        loop = make_loop()
        job, console = await both_jobs(loop, stdout=output, stderr="오류 출력".encode("utf-8"))
        direct = await read(loop, job, offset, length)
        assert loop.queue_db.execute(PAGES).fetchone()[0] == 0
        pc = asyncio.create_task(a_pc(loop, output))
        try:
            old = await read(loop, console, offset, length)
        finally:
            pc.cancel()
        assert loop.queue_db.execute(PAGES).fetchone()[0] == 1
        assert direct == old
        await loop.client.aclose()

    _run(run())


def test_following_next_offset_reads_every_byte_once(make_loop):
    async def run():
        loop = make_loop()
        _key, job, _seq = await helper_job(loop, stdout=TEXT)
        text, offset = "", 0
        while offset < len(TEXT):
            page = await read(loop, job, offset, 5)
            assert page["offset"] == offset and page["committed_bytes"] == len(TEXT)
            text, offset = text + page["output"], page["next_offset"]
        assert text.encode("utf-8") == TEXT
        await loop.client.aclose()

    _run(run())


def test_output_that_arrives_while_the_read_waits_is_returned(make_loop):
    async def run():
        loop = make_loop()
        key, job, seq = await helper_job(loop, stdout=b"one")
        waiting = asyncio.create_task(read(loop, job, 4, 10, wait=10))
        await asyncio.sleep(0.05)
        await loop.report(key, job, seq, {"kind": "stdout", "data": base64.b64encode(b"-two").decode()})
        page = await waiting
        assert (page["output"], page["offset"], page["next_offset"]) == ("two", 4, 7)
        await loop.client.aclose()

    _run(run())


def test_a_job_waiting_for_its_helper_is_not_asked_about_on_the_pc(make_loop):
    async def run():
        loop = make_loop()
        await loop.take(await loop.enrolled())
        job = await stage(loop, 1)
        assert loop.helper_row(job)[0] == "assigned"
        page = await read(loop, job, 0, 10)
        assert (page["output"], page["committed_bytes"], page["eof"]) == ("", 0, False)
        assert loop.queue_db.execute(PAGES).fetchone()[0] == 0
        await loop.client.aclose()

    _run(run())


def test_reported_output_past_its_keeping_time_reads_like_a_missing_file_on_the_pc(make_loop):
    async def run():
        loop = make_loop()
        job, console = await both_jobs(loop, stdout=TEXT)
        loop.queue_db.execute("UPDATE queue_helper_report_inbox SET last_at='2026-01-01T00:00:00.000Z'")
        await loop.queue.state.pc_helper_report_store.prune(force=True)
        pc = asyncio.create_task(a_pc(loop, None))
        try:
            for offset in (0, 6):
                assert await read(loop, job, offset, 10) == await read(loop, console, offset, 10)
        finally:
            pc.cancel()
        await loop.client.aclose()

    _run(run())


def test_another_account_reads_nothing_and_an_ended_job_leaves_the_running_read(make_loop):
    async def run():
        loop = make_loop()
        job, console = await both_jobs(loop, stdout=TEXT)
        assert await read(loop, job, 0, 10, user=OTHER) is None
        # Stopped or finished, on either way: the stored result answers, as before.
        for state, termination in (("failed", "cancelled"), ("done", "exited")):
            loop.queue_db.execute("UPDATE oracle_mesh_dispatch SET state=?, termination=?", (state, termination))
            assert await read(loop, job, 0, 10) is None and await read(loop, console, 0, 10) is None
        assert loop.queue_db.execute(PAGES).fetchone()[0] == 0
        await loop.client.aclose()

    _run(run())


def test_a_job_the_helper_gave_back_is_read_on_the_pc_again(make_loop):
    async def run():
        loop = make_loop()
        await loop.take(await loop.enrolled())
        job = await stage(loop, 1)
        loop.queue_db.execute("UPDATE queue_helper_jobs SET state='ended' WHERE dispatch_id=?", (job,))
        assert await loop.authority.claim_oracle_mesh_dispatch(
            dispatch_id=job, nonce_sha256=hashlib.sha256(b"executor").hexdigest())
        pc = asyncio.create_task(a_pc(loop, TEXT))
        try:
            assert (await read(loop, job, 0, 4096))["output"] == TEXT.decode("utf-8")
        finally:
            pc.cancel()
        assert loop.queue_db.execute(PAGES).fetchone()[0] == 1
        await loop.client.aclose()

    _run(run())

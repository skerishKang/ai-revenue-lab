"""The jobs door counts the asks that leave with nothing, not the ones that leave with a job.

The queue, the Chat door and their RPC are the real ones (the ``Loop`` of
test_9124_helper_commands.py). Nothing here reaches a server or a PC.
"""
from __future__ import annotations

import asyncio
from datetime import timedelta
import hashlib
import json
from pathlib import Path
import secrets
import sys

import pytest

QUEUE = Path(__file__).resolve().parents[1]
for _path in (QUEUE, QUEUE.with_name("padiem-chat")):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from app.pc_device_key_wire import jobs_message  # noqa: E402
from app.pc_helper_jobs import PC_HELPER_JOBS_TAKE_PATH  # noqa: E402
import pc_helper_job_store  # noqa: E402
from pc_helper_door_store import BUDGET_WINDOW_SECONDS, Knock, PcHelperDoorStore  # noqa: E402
from pc_helper_job_store import TAKES_PER_WINDOW  # noqa: E402
from test_9124_helper_commands import (  # noqa: E402,F401  (make_loop is the fixture)
    DOOR_HOST, DOOR_PORT, NODE, _new_run, _run, make_loop,
)

WAIT = {"X-Padiem-Device-Cancel": "1", "X-Padiem-Device-Wait": "20"}


def signed(loop, key, headers=None):
    body = json.dumps({"node": NODE}).encode("utf-8")
    sent_at, nonce = str(int(loop.now.timestamp())), secrets.token_hex(16)
    text = jobs_message(sent_at, nonce, hashlib.sha256(body).hexdigest())
    return body, {**loop._proof(key, text, nonce, sent_at), "Content-Type": "application/json",
                  "CF-Connecting-IP": "203.0.113.7", **(headers or {})}


async def send(loop, body, headers):
    return await loop._post(loop.door, f"https://{DOOR_HOST}:{DOOR_PORT}", PC_HELPER_JOBS_TAKE_PATH,
                            peer="127.0.0.1", headers=headers, content=body)


async def ask(loop, key, headers=None):
    return await send(loop, *signed(loop, key, headers))


def counted(loop):
    door = loop.queue.state.pc_helper_door_store
    return sum(len(knocks) for (kind, _link), knocks in door._connects.items() if kind == "take")


async def job_ready(loop):
    """One job for the PC, with the console line free of the ones before it."""
    loop.queue_db.execute("UPDATE oracle_mesh_dispatch SET state='done' WHERE state='pending'")
    dispatch_id = await loop.stage(run=_new_run())
    assert loop.helper_row(dispatch_id)[0] == "assigned"
    return dispatch_id


async def held(loop, key):
    waiting = loop.queue.state.pc_helper_job_store.waiting
    task = asyncio.create_task(ask(loop, key, WAIT))
    for _ in range(400):
        if len(waiting):
            break
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.05)
    assert len(waiting) == 1 and not task.done()
    return task


def test_asks_that_leave_with_a_job_never_reach_the_limit(make_loop):
    async def run():
        loop = make_loop()
        key = await loop.enrolled()
        assert (await ask(loop, key)).json()["job"] is None
        for _ in range(TAKES_PER_WINDOW + 5):                # all within the same second
            dispatch_id = await job_ready(loop)
            answer = await ask(loop, key)
            assert answer.status_code == 200 and answer.json()["job"]["dispatch_id"] == dispatch_id
        assert counted(loop) == 1
        await loop.client.aclose()

    _run(run())


def test_empty_answers_count_as_before_and_the_limit_is_the_same(make_loop):
    async def run():
        loop = make_loop()
        key = await loop.enrolled()
        for _ in range(TAKES_PER_WINDOW):
            assert (await ask(loop, key)).status_code == 200
        dispatch_id = await job_ready(loop)
        refused = await ask(loop, key)
        assert refused.status_code == 429 and refused.headers["retry-after"] == str(BUDGET_WINDOW_SECONDS)
        assert loop.helper_row(dispatch_id)[:2] == ("assigned", 0) and counted(loop) == TAKES_PER_WINDOW
        loop.now += timedelta(seconds=BUDGET_WINDOW_SECONDS)
        assert (await ask(loop, key)).status_code == 200
        await loop.client.aclose()

    _run(run())


def test_a_job_given_to_a_waiting_ask_takes_only_that_ask_off_the_count(make_loop):
    async def run():
        loop = make_loop()
        key = await loop.enrolled()
        await ask(loop, key)
        task = await held(loop, key)
        # Another ask of the same PC, without the wait, comes and goes empty in between.
        assert (await ask(loop, key)).json()["job"] is None
        assert counted(loop) == 3
        dispatch_id = await job_ready(loop)
        assert (await asyncio.wait_for(task, 1)).json()["job"]["dispatch_id"] == dispatch_id
        assert counted(loop) == 2
        await loop.client.aclose()

    _run(run())


@pytest.mark.parametrize("takes_it", [True, False], ids=["takes-the-job", "finds-nothing"])
def test_an_ask_told_to_come_back_for_a_job_does_not_hold_the_pc_up(make_loop, monkeypatch, takes_it):
    async def run():
        monkeypatch.setattr(pc_helper_job_store, "fresh_seconds", lambda takes: -1)
        loop = make_loop()
        key = await loop.enrolled()
        for _ in range(TAKES_PER_WINDOW - 1):
            await ask(loop, key)
        task = await held(loop, key)                          # the last place of this minute
        dispatch_id = await job_ready(loop)
        told = (await asyncio.wait_for(task, 1)).json()
        assert told["job"] is None and told["ask_again"] is True
        assert counted(loop) == TAKES_PER_WINDOW
        if not takes_it:
            loop.queue_db.execute("UPDATE oracle_mesh_dispatch SET state='done'")
        answer = await ask(loop, key)
        assert answer.status_code == 200
        if takes_it:
            assert answer.json()["job"]["dispatch_id"] == dispatch_id
            assert counted(loop) == TAKES_PER_WINDOW - 1      # neither of the two is counted
        else:
            assert answer.json()["job"] is None
            assert counted(loop) == TAKES_PER_WINDOW + 1      # both are, and the place was lent once
        assert (await ask(loop, key)).status_code == (200 if takes_it else 429)
        await loop.client.aclose()

    _run(run())


def test_a_request_sent_again_and_a_wrong_signature_are_refused_and_get_no_job(make_loop):
    async def run():
        loop = make_loop()
        key = await loop.enrolled()
        await ask(loop, key)
        await job_ready(loop)
        body, headers = signed(loop, key)
        assert (await send(loop, body, headers)).json()["job"] is not None
        waiting = await job_ready(loop)
        wrong = {**signed(loop, key)[1], "X-Padiem-Device-Proof": "0" * 128}
        for again in (headers, wrong):
            assert (await send(loop, body, again)).status_code == 404
        assert loop.helper_row(waiting)[:2] == ("assigned", 0) and counted(loop) == 1
        await loop.client.aclose()

    _run(run())


def test_the_count_takes_off_only_the_very_knock_and_never_goes_below_what_is_left():
    door, key = PcHelperDoorStore(None), ("take", "link")
    first, second, third = Knock(), Knock(), Knock()
    for knock in (first, second, third):
        assert door._admit(key, 1000, 3, knock) == 0
    door.uncount(*key, second)
    door.uncount(*key, second)                                # twice, as if two answers crossed
    assert list(door._connects[key]) == [first, third]
    assert door._admit(key, 1059, 3, second) == 0 and door._admit(key, 1059, 3, Knock()) == 1
    # The minute is over: the old knocks are gone, and taking one off changes nothing.
    assert door._admit(key, 1060, 3, Knock()) == 0
    door.uncount(*key, first)
    assert len(door._connects[key]) == 2
    door.uncount("take", "never-seen", Knock())
    # Told to come back, but more than a minute ago: no place is lent for it.
    door.send_back(*key, first)
    assert door._admit(key, 1060, 2, Knock()) == 59

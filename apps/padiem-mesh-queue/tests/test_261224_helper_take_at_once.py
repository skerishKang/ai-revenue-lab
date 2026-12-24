"""A PC helper that waits at the jobs door is answered when its job is assigned.

The queue, the Chat door and their RPC are the real ones (the ``Loop`` of
test_9124_helper_commands.py). Nothing here reaches a server or a PC.
"""
from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
import sys

import pytest

QUEUE = Path(__file__).resolve().parents[1]
for _path in (QUEUE, QUEUE.with_name("padiem-chat")):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))
# The helper's package goes last, so it can never shadow a queue or Chat module.
if str(QUEUE.with_name("claw-connect")) not in sys.path:
    sys.path.append(str(QUEUE.with_name("claw-connect")))

from app import held_request, pc_helper_jobs, stop_notice  # noqa: E402
from app.queue_store_proxy import QueueUnavailable  # noqa: E402
import pc_helper_job_store  # noqa: E402
import pc_helper_waiting  # noqa: E402
from pc_helper_door_store import BUDGET_WINDOW_SECONDS  # noqa: E402
from test_9124_helper_commands import (  # noqa: E402,F401  (make_loop is the fixture)
    BROWSER, OTHER, SECOND_NODE, _new_run, _run, make_loop, stage_step,
)

WAIT = {"X-Padiem-Device-Cancel": "1", "X-Padiem-Device-Wait": "20"}


def held(loop):
    return len(loop.queue.state.pc_helper_job_store.waiting)


async def until(check, what):
    for _ in range(400):
        if check():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("never: " + what)


async def waiting_take(loop, key, **options):
    """A take that is held right now."""
    before = held(loop)
    task = asyncio.create_task(loop.take(key, headers=options.pop("headers", WAIT), **options))
    await until(lambda: held(loop) > before, "the request is held")
    await asyncio.sleep(0.05)
    assert not task.done()
    return task


@pytest.fixture
def aged(monkeypatch):
    """Every held request counts as one that has been open for long."""
    monkeypatch.setattr(pc_helper_job_store, "fresh_seconds", lambda takes: -1)


def test_a_waiting_helper_gets_its_job_the_moment_it_is_assigned(make_loop):
    async def run():
        loop = make_loop()
        key = await loop.enrolled()
        task = await waiting_take(loop, key)
        dispatch_id = await loop.stage()
        job = await asyncio.wait_for(task, 1)
        assert (job["dispatch_id"], job["attempt"]) == (dispatch_id, 1)
        assert loop.helper_row(dispatch_id)[:2] == ("leased", 1) and held(loop) == 0
        await loop.client.aclose()

    _run(run())


def test_nothing_reads_the_database_while_helpers_wait(make_loop):
    async def run():
        loop = make_loop()
        task = await waiting_take(loop, await loop.enrolled())
        said = []
        loop.queue_db.set_trace_callback(said.append)
        await asyncio.sleep(2.2)
        loop.queue_db.set_trace_callback(None)
        assert said == [] and not task.done()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await until(lambda: held(loop) == 0, "the caller who left is let go")
        await loop.client.aclose()

    _run(run())


def test_without_the_word_the_answer_is_immediate_and_unchanged(make_loop):
    async def run():
        loop = make_loop()
        key = await loop.enrolled()
        for headers in ({}, {"X-Padiem-Device-Wait": "0"}, {"X-Padiem-Device-Wait": "soon"},
                        {"X-Padiem-Device-Wait": "-5"}, {"X-Padiem-Device-Wait": "99999"}):
            assert await asyncio.wait_for(loop.take(key, headers=headers), 1) is None
            assert held(loop) == 0
        await loop.client.aclose()

    _run(run())


def test_a_request_open_for_long_is_told_to_ask_again_and_never_given_the_job(make_loop, aged):
    async def run():
        loop = make_loop()
        key = await loop.enrolled()
        task = await waiting_take(loop, key)
        dispatch_id = await loop.stage()
        assert await asyncio.wait_for(task, 1) is None
        # Were that PC asleep, its job is untouched and its next ask takes it.
        assert loop.helper_row(dispatch_id)[:2] == ("assigned", 0)
        assert (await loop.take(key, headers=WAIT))["dispatch_id"] == dispatch_id
        await loop.client.aclose()

    _run(run())


def test_a_caller_who_left_takes_no_job_with_it(make_loop):
    async def run():
        loop = make_loop()
        key = await loop.enrolled()
        task = await waiting_take(loop, key)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await until(lambda: held(loop) == 0, "the request is let go")
        dispatch_id = await loop.stage()
        assert loop.helper_row(dispatch_id)[:2] == ("assigned", 0)
        assert (await loop.take(key, headers=WAIT))["attempt"] == 1
        # Taken once: neither way runs it again.
        assert await loop.authority.oldest_pending_oracle_mesh_dispatch() is None
        await loop.client.aclose()

    _run(run())


def test_a_second_request_of_the_same_pc_ends_the_first_and_only_it_gets_the_job(make_loop):
    async def run():
        loop = make_loop()
        key = await loop.enrolled()
        other = await loop.enrolled(owner=OTHER, node=SECOND_NODE)
        elsewhere = await waiting_take(loop, other, node=SECOND_NODE)
        first = await waiting_take(loop, key)
        second = asyncio.create_task(loop.take(key, headers=WAIT))
        assert await asyncio.wait_for(first, 1) is None
        await asyncio.sleep(0.05)
        assert held(loop) == 2 and not second.done()
        dispatch_id = await loop.stage()
        assert (await asyncio.wait_for(second, 1))["dispatch_id"] == dispatch_id
        assert not elsewhere.done()
        elsewhere.cancel()
        await asyncio.gather(elsewhere, return_exceptions=True)
        await loop.client.aclose()

    _run(run())


async def answers(loop, key, headers):
    """The door's whole answer to one take."""
    said = []
    real = loop._post

    async def post(*args, **kwargs):
        answer = await real(*args, **kwargs)
        said.append(answer.json())
        return answer

    loop._post = post
    try:
        await loop.take(key, headers=headers)
    finally:
        loop._post = real
    return said[-1]


def test_only_a_helper_that_should_ask_at_once_is_told_so(make_loop, monkeypatch):
    async def run():
        loop = make_loop()
        key = await loop.enrolled()
        monkeypatch.setattr(pc_helper_job_store, "HOLD_SECONDS", 0.1)
        ended = await answers(loop, key, WAIT)
        assert ended["ask_again"] is True and ended["job"] is None
        monkeypatch.setattr(pc_helper_job_store, "HOLD_SECONDS", 20)
        replaced = asyncio.create_task(answers(loop, key, WAIT))
        await until(lambda: held(loop) == 1, "held")
        newer = asyncio.create_task(loop.take(key, headers=WAIT))
        assert set(await asyncio.wait_for(replaced, 1)) == {"ok", "job", "server_time"}
        newer.cancel()
        await asyncio.gather(newer, return_exceptions=True)
        assert set(await answers(loop, key, {})) == {"ok", "job", "server_time"}
        await loop.client.aclose()

    _run(run())


@pytest.mark.parametrize("where", ["queue", "chat"])
def test_a_server_told_to_stop_lets_the_waiting_go_at_once(make_loop, monkeypatch, where):
    async def run():
        loop = make_loop()
        key = await loop.enrolled()
        waiting = asyncio.create_task(answers(loop, key, WAIT))
        await until(lambda: held(loop) == 1, "held")
        monkeypatch.setattr(pc_helper_job_store if where == "queue" else held_request,
                            "server_stopping", lambda: True)
        said = await asyncio.wait_for(waiting, 2.5)
        assert (said["job"], "ask_again" in said) == (None, False)
        await until(lambda: held(loop) == 0, "let go")
        await loop.client.aclose()

    assert stop_notice.server_stopping() is False
    _run(run())


def test_a_link_paused_while_its_helper_waits_gets_nothing(make_loop):
    async def run():
        loop = make_loop()
        key = await loop.enrolled()
        store = loop.queue.state.pc_helper_job_store
        link = loop.queue_db.execute("SELECT link_id FROM pc_device_links").fetchone()[0]
        public = key.public_key().public_bytes_raw().hex()
        waiting = store.waiting.enter(link)
        looking = asyncio.create_task(store._held(link, waiting, "node", public, 5))
        await loop.take(key)
        dispatch_id = await loop.stage()
        loop.queue_db.execute("UPDATE pc_device_links SET paused_at='2026-01-01T00:00:00Z'")
        assert await asyncio.wait_for(looking, 1) is None
        assert loop.helper_row(dispatch_id)[1] == 0
        await loop.client.aclose()

    _run(run())


def test_a_browser_step_waiting_for_the_console_line_is_handed_over_when_it_is_free(make_loop):
    async def run():
        loop = make_loop(cancel_poll=True, browser=True)
        key = await loop.enrolled()
        console = await loop.stage(run=_new_run())            # before any ask: the executor's
        assert await loop.authority.claim_oracle_mesh_dispatch(
            dispatch_id=console, nonce_sha256=hashlib.sha256(b"executor").hexdigest())
        task = await waiting_take(loop, key, headers={**BROWSER, **WAIT})
        step = await stage_step(loop, run=_new_run())
        assert loop.helper_row(step)[0] == "assigned"
        await asyncio.sleep(0.1)
        assert not task.done()                                # the PC's console is still busy
        loop.queue_db.execute("UPDATE oracle_mesh_dispatch SET state='done' WHERE dispatch_id=?", (console,))
        await loop.queue.state.pc_helper_job_store.wake_same_pc(console)
        assert (await asyncio.wait_for(task, 1))["dispatch_id"] == step
        await loop.client.aclose()

    _run(run())


def test_a_missed_wake_costs_the_wait_and_nothing_else(make_loop, monkeypatch):
    async def run():
        loop = make_loop()
        key = await loop.enrolled()
        monkeypatch.setattr(pc_helper_job_store, "HOLD_SECONDS", 0.3)
        monkeypatch.setattr(loop.queue.state.pc_helper_job_store.waiting, "wake", lambda link_id: None)
        task = asyncio.create_task(loop.take(key, headers=WAIT))
        await until(lambda: held(loop) == 1, "held")
        dispatch_id = await loop.stage()
        assert await asyncio.wait_for(task, 2) is None
        assert (await loop.take(key, headers=WAIT))["dispatch_id"] == dispatch_id
        await loop.client.aclose()

    _run(run())


@pytest.mark.parametrize("spent", [False, True], ids=["unknown-word", "nonce-already-spent"])
def test_a_queue_from_before_the_wait_is_asked_plainly(make_loop, monkeypatch, spent):
    async def run():
        loop = make_loop()
        key = await loop.enrolled()
        real, asked = loop.client.call, []

        async def older(method, **arguments):
            if method == "take_pc_helper_job":
                asked.append("wait" in arguments)
                if "wait" in arguments:
                    if spent:
                        await real(method, **{k: v for k, v in arguments.items() if k != "wait"})
                    raise QueueUnavailable("refused", status_code=502)
            return await real(method, **arguments)

        monkeypatch.setattr(loop.client, "call", older)
        if spent:
            with pytest.raises(AssertionError, match="pc_helper_door_unavailable"):
                await loop.take(key, headers=WAIT)
        else:
            assert await loop.take(key, headers=WAIT) is None
            dispatch_id = await loop.stage()
            assert (await loop.take(key, headers=WAIT))["dispatch_id"] == dispatch_id
        assert asked[:2] == [True, False]
        await loop.client.aclose()

    _run(run())


def test_the_numbers_fit_each_other():
    from claw_connect import helper_direct_jobs as helper
    from claw_connect.enrollment_http import DEFAULT_TIMEOUT_SECONDS

    hold, budget = pc_helper_waiting.HOLD_SECONDS, pc_helper_job_store.TAKES_PER_WINDOW
    fresh = pc_helper_waiting.fresh_seconds(budget)
    assert helper.WAIT_HEADER == pc_helper_jobs.WAIT_HEADER
    # The helper hears the longest answer, and one lost ask still leaves it present for the next.
    assert hold <= helper.HELD_TAKE and helper.HELD_TAKE + DEFAULT_TIMEOUT_SECONDS < pc_helper_job_store.ORACLE_MESH_CLAIM_LEASE_SECONDS
    # Jobs that cost two asks each are too far apart to use up the minute's budget.
    assert BUDGET_WINDOW_SECONDS / fresh * 2 <= budget and BUDGET_WINDOW_SECONDS / hold < budget

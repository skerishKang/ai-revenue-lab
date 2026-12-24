"""A command the PC's helper runs itself does not wait for the other path's console (#9124).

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
for _path in (QUEUE, QUEUE.with_name("padiem-chat"), Path(__file__).resolve().parent / "_support"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from background_history import MAX_ACTIVE_PER_DEVICE  # noqa: E402
from padiem_ai_core import pc_file_op_wire as wire  # noqa: E402
from queue_helper_file_rig import Rig  # noqa: E402
from test_261224_helper_take_at_once import WAIT, waiting_take  # noqa: E402
from test_261224_helper_file_writes import led  # noqa: E402
from test_9124_helper_commands import (  # noqa: E402,F401  (make_loop is the fixture)
    BROWSER, OWNER, _new_run, _run, make_loop, stage_step,
)

LAPSED = "2026-01-01T00:00:00.000Z"


def nonce_of(dispatch_id):
    return "executor-" + dispatch_id


async def executor_claims(loop, dispatch_id):
    return await loop.authority.claim_oracle_mesh_dispatch(
        dispatch_id=dispatch_id, nonce_sha256=hashlib.sha256(nonce_of(dispatch_id).encode()).hexdigest())


async def console_busy(loop, **options):
    """A command of the other path, running on the PC (staged before the helper ever asked)."""
    dispatch_id = await loop.stage(run=_new_run(), **options)
    assert loop.helper_row(dispatch_id) is None
    assert await executor_claims(loop, dispatch_id)
    return dispatch_id


def test_a_waiting_helper_gets_its_command_while_the_other_path_runs_one(make_loop):
    async def run():
        loop = make_loop()
        key = await loop.enrolled()
        await console_busy(loop)
        task = await waiting_take(loop, key)
        direct = await loop.stage(run=_new_run())
        job = await asyncio.wait_for(task, 1)
        assert (job["dispatch_id"], job["attempt"]) == (direct, 1)
        # Handed out once: neither side gets it again.
        assert await loop.take(key) is None
        assert not await executor_claims(loop, direct)
        await loop.client.aclose()

    _run(run())


def test_direct_commands_leave_in_the_order_they_came(make_loop):
    async def run():
        loop = make_loop()
        key = await loop.enrolled()
        await console_busy(loop)
        await loop.take(key)
        staged = [await loop.stage(run=_new_run()) for _ in range(3)]
        assert [(await loop.take(key))["dispatch_id"] for _ in staged] == staged
        await loop.client.aclose()

    _run(run())


def test_the_other_path_is_not_held_back_by_a_direct_command(make_loop):
    async def run():
        loop = make_loop()
        key = await loop.enrolled()
        await loop.take(key)
        running, waiting = await loop.stage(run=_new_run()), await loop.stage(run=_new_run())
        assert (await loop.take(key))["dispatch_id"] == running
        system = await loop.stage(run=_new_run(), user_mode=False)
        assert loop.helper_row(waiting)[0] == "assigned" and loop.helper_row(system) is None
        assert (await loop.authority.oldest_pending_oracle_mesh_dispatch())["dispatch_id"] == system
        assert await executor_claims(loop, system)
        # ... and that one, now on the console, does not hold back the helper's next.
        assert (await loop.take(key))["dispatch_id"] == waiting
        await loop.client.aclose()

    _run(run())


def test_while_the_helper_does_not_release_the_console_its_commands_wait(make_loop):
    async def run():
        loop = make_loop()
        key = await loop.enrolled()
        await console_busy(loop)
        await loop.take(key)
        loop.queue.state.pc_helper_job_store.release_console = False
        direct = await loop.stage(run=_new_run())
        assert await loop.take(key) is None and loop.helper_row(direct)[0] == "assigned"
        await loop.client.aclose()

    _run(run())


def test_a_browser_step_still_waits_and_the_command_behind_it_keeps_its_place(make_loop):
    async def run():
        loop = make_loop(cancel_poll=True, browser=True)
        key = await loop.enrolled()
        console = await console_busy(loop)
        await loop.take(key, headers=BROWSER)
        step = await stage_step(loop, run=_new_run())
        behind = await loop.stage(run=_new_run())
        assert await loop.take(key, headers=BROWSER) is None
        loop.queue_db.execute("UPDATE oracle_mesh_dispatch SET state='done' WHERE dispatch_id=?", (console,))
        assert (await loop.take(key, headers=BROWSER))["dispatch_id"] == step
        # The helper's own step is one at a time with what comes after it, as before.
        assert await loop.take(key, headers=BROWSER) is None
        loop.queue_db.execute("UPDATE oracle_mesh_dispatch SET state='done' WHERE dispatch_id=?", (step,))
        assert (await loop.take(key, headers=BROWSER))["dispatch_id"] == behind
        await loop.client.aclose()

    _run(run())


def test_a_file_change_still_waits_for_the_console(tmp_path, monkeypatch):
    monkeypatch.setenv(wire.WRITE_SWITCH_ENV, "on")

    async def run():
        rig = Rig(tmp_path, writes=True)
        link = rig.link()
        console = await rig.stage("Get-Date", read_only=False)
        assert await rig.executor_can_claim(console)
        rig.asked(link, files=4)
        change = await rig.stage(led(), read_only=False)
        assert rig.helper_row(change) == ("assigned", 0)
        assert (await rig.take(level=4))["outcome"] == "empty"
        rig.db.execute("UPDATE oracle_mesh_dispatch SET state='done' WHERE dispatch_id=?", (console,))
        assert (await rig.take(level=4))["job"]["dispatch_id"] == change

    _run(run())


def test_the_number_of_jobs_one_pc_runs_at_once_still_counts_both_paths(make_loop):
    async def run():
        loop = make_loop()
        key = await loop.enrolled()
        running = [await console_busy(loop, read_only=True, user_mode=False)
                   for _ in range(MAX_ACTIVE_PER_DEVICE)]
        await loop.take(key)
        direct = await loop.stage(run=_new_run())
        assert await loop.take(key) is None
        loop.queue_db.execute("UPDATE oracle_mesh_dispatch SET state='done' WHERE dispatch_id=?", running[:1])
        assert (await loop.take(key))["dispatch_id"] == direct
        await loop.client.aclose()

    _run(run())


async def result_comes_in(loop, console):
    assert await loop.authority.consume_oracle_mesh_dispatch(dispatch_id=console, nonce=nonce_of(console))


async def console_let_go(loop, console):
    loop.queue_db.execute(
        "UPDATE queue_background_dispatch SET background=1, job_operation_json=? WHERE dispatch_id=?",
        ('{"detached":true,"op":"shell"}', console))
    assert await loop.authority.renew_oracle_mesh_claim(
        dispatch_id=console, console_released=True,
        nonce_sha256=hashlib.sha256(nonce_of(console).encode()).hexdigest())


async def lease_runs_out(loop, console):
    loop.queue_db.execute("UPDATE oracle_mesh_dispatch SET claimed_until=? WHERE dispatch_id=?", (LAPSED, console))
    await loop.authority.oldest_pending_oracle_mesh_dispatch()


@pytest.mark.parametrize("frees", [result_comes_in, console_let_go, lease_runs_out])
def test_a_step_waiting_for_the_console_leaves_the_moment_it_is_free(make_loop, frees):
    async def run():
        loop = make_loop(cancel_poll=True, browser=True)
        key = await loop.enrolled()
        console = await console_busy(loop)
        task = await waiting_take(loop, key, headers={**BROWSER, **WAIT})
        step = await stage_step(loop, run=_new_run())
        await asyncio.sleep(0.1)
        assert not task.done()
        await frees(loop, console)
        assert (await asyncio.wait_for(task, 1))["dispatch_id"] == step
        await loop.client.aclose()

    _run(run())


def test_a_command_leaves_at_once_when_the_step_before_it_is_stopped(make_loop):
    async def run():
        loop = make_loop(cancel_poll=True, browser=True)
        key = await loop.enrolled()
        await console_busy(loop)
        task = await waiting_take(loop, key, headers={**BROWSER, **WAIT})
        stopped = _new_run()
        await stage_step(loop, run=stopped)
        behind = await loop.stage(run=_new_run())
        await asyncio.sleep(0.1)
        assert not task.done()
        assert await loop.authority.cancel_oracle_mesh_dispatches_for_run(user_id=OWNER, run_id=stopped) == 1
        assert (await asyncio.wait_for(task, 1))["dispatch_id"] == behind
        await loop.client.aclose()

    _run(run())

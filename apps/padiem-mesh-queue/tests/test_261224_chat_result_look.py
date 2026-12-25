"""#9124 - results a stopped Chat host and a PC that is off left in the queue are stored without the executor.

The queue, the Chat routes and both databases are the real ones (test_9124_helper_commands). "The PC is
off" means that no report comes any more; "the host starts again" is a fresh state and its own first look.
No executor runs in this file unless a test says so.
"""
from __future__ import annotations

import asyncio
import collections
from datetime import datetime, timedelta, timezone
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.applications import Starlette

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "claw-connect"))
from app import pc_helper_result_store as direct  # noqa: E402
from app.lifespan_hooks import LifespanHooks, lifespan_hooks  # noqa: E402
from app.queue_store_proxy import QueueUnavailable  # noqa: E402
import pc_helper_command_store as store  # noqa: E402
from test_9124_helper_commands import OUTPUT, _run, make_loop  # noqa: E402,F401
from test_261224_chat_direct_result import (  # noqa: E402
    STEPS, WORDS, _connector_run, _executor, _inbox, _job, _receipts, _start, _switch, _told)

PAST = "2020-01-01T00:00:00Z"


def _later(loop, seconds=61):
    # A report is stamped by the real clock, which may have run on since this one was set.
    loop.now = max(loop.now, datetime.now(timezone.utc)) + timedelta(seconds=seconds)


async def _look(loop):
    return await direct._look_once(loop.chat, loop.chat.state.pc_helper_results)


async def _left_behind(loop, key, count, *, start=0):
    """Whole results in the queue that no host has touched and no PC speaks of again."""
    _switch(loop, False)
    jobs = []
    for index in range(start, start + count):
        job = await _job(loop, key)
        await loop.run_job(key, job, stdout=b"left-%03d " % index + OUTPUT)
        loop.queue_db.execute("UPDATE oracle_mesh_dispatch SET claimed_until=? WHERE dispatch_id=?", (PAST, job))
        jobs.append(job)
    _switch(loop, True)
    return jobs


# -- the host dies after every step, and the PC is off --------------------------------------------
@pytest.mark.parametrize("queue_too", [False, True], ids=["chat", "chat_and_queue"])
@pytest.mark.parametrize("step", ["accept_helper_report", *STEPS, "helper_result_followed"])
def test_a_host_that_starts_again_finishes_what_it_left_with_the_pc_off_and_no_executor(make_loop, step, queue_too):
    async def run():
        loop, key = await _start(make_loop)
        run_id, status = await _connector_run(loop)
        dispatch_id = await _job(loop, key, run=run_id)
        cut, asked, finals = [], [], []

        def dying(real, name):
            async def call(*given, **named):
                result = await real(*given, **named)
                last = name != "accept_helper_report" or isinstance(result.get("result_of"), dict)
                if name == step and last and not cut:
                    cut.append(name)
                    raise asyncio.CancelledError
                return result
            return call

        remote = loop.client.call

        async def call(method, **arguments):
            asked.append(method)
            return await dying(lambda **named: remote(method, **named), method)(**arguments)

        loop.client.call = call
        for name in STEPS:
            if name.startswith(("store_", "append_", "seal_")):
                setattr(loop.history, name, dying(getattr(loop.history, name), name))
        try:
            finals, *_ = await loop.run_job(key, dispatch_id)
        except (asyncio.CancelledError, RuntimeError):
            pass                                                # the host died before it could answer
        assert cut == [step] and not (finals and finals[-1].json().get("released"))
        _switch(loop, True)
        if queue_too:
            loop.commands._offered.clear(), loop.commands._host_read.clear(), loop.commands._handed.clear()
        _later(loop, 0)
        pause = await _look(loop)
        if step != "helper_result_followed":
            assert 0 < pause <= 60 and _inbox(loop) == 1         # it is left alone for one lease first
            await loop.queue.state.pc_helper_report_store.prune(force=True)
            assert _inbox(loop) == 1
            _later(loop)
            assert await _look(loop) is None
        assert loop.dispatch(dispatch_id)[:2] == ("done", "exited") and status() == "completed"
        assert _receipts(loop) == [(dispatch_id, "result", 1)] and _told(loop) == 1
        assert _inbox(loop) == 0 and not list(loop.queue.state.pc_helper_report_store.directory.iterdir())
        asked.clear()
        assert await _look(loop) is None and asked == ["waiting_helper_results"]
        await loop.client.aclose()

    _run(run())


def test_a_stopped_job_left_behind_is_ended_too(make_loop):
    async def run():
        loop, key = await _start(make_loop, on=False)
        dispatch_id = await _job(loop, key, run="run_" + "7" * 32)
        await loop.authority.cancel_oracle_mesh_dispatches_for_run(
            user_id=(await loop.commands.result_of(dispatch_id))["user_id"], run_id="run_" + "7" * 32)
        await loop.run_job(key, dispatch_id, status="cancelled", exit_code=None)
        _switch(loop, True)
        _later(loop)
        assert await _look(loop) is None
        assert _receipts(loop) == [(dispatch_id, "cancel_ack", 1)] and _inbox(loop) == 0
        await loop.client.aclose()

    _run(run())


# -- many of them, several processes --------------------------------------------------------------
def test_many_left_results_are_all_stored_once_by_three_processes_side_by_side(make_loop):
    async def run():
        loop, key = await _start(make_loop)
        jobs = await _left_behind(loop, key, 50)
        _later(loop)
        processes = []
        for _ in range(3):
            app = SimpleNamespace(state=SimpleNamespace(
                queue_client=loop.client, history_store=loop.chat.state.history_store))
            direct.install_pc_helper_results(app, {direct.HELPER_RESULTS_ENV: "on"})
            processes.append(app)
        read, inside, peak, real = collections.Counter(), set(), [0], loop.client.call

        async def call(method, **arguments):
            if method == "read_helper_result" and "stream" not in arguments:
                read[arguments["dispatch_id"]] += 1
                inside.add(arguments["dispatch_id"])
                peak[0] = max(peak[0], len(inside))
            result = await real(method, **arguments)
            if method == "helper_result_followed":
                inside.discard(arguments["dispatch_id"])
            return result

        loop.client.call = call
        assert await asyncio.gather(*(direct._look_once(app, app.state.pc_helper_results) for app in processes)) \
            == [None] * 3 or await _look(loop) is None
        assert read == dict.fromkeys(jobs, 1)                    # each was read by one process, once
        assert peak[0] <= 3 * direct.AT_ONCE
        assert sorted(_receipts(loop)) == sorted((job, "result", 1) for job in jobs)
        assert [_told(loop, "left-%03d " % index) for index in range(50)] == [1] * 50 and _inbox(loop) == 0
        await loop.client.aclose()

    _run(run())


def test_the_search_beside_the_executor_still_leaves_one_of_everything(make_loop):
    async def run():
        loop, key = await _start(make_loop)
        jobs = await _left_behind(loop, key, 8)
        _later(loop)

        async def carry():
            for _ in range(10):
                await _executor(loop)

        await asyncio.gather(_look(loop), carry(), carry())
        for _ in range(4):
            _later(loop, 130)
            await _look(loop)
        assert sorted(_receipts(loop)) == sorted((job, "result", 1) for job in jobs)
        assert [_told(loop, "left-%03d " % index) for index in range(8)] == [1] * 8
        await loop.client.aclose()

    _run(run())


# -- one that cannot be stored ----------------------------------------------------------------------
def test_results_that_cannot_be_stored_hold_nobody_up_are_named_and_never_lost(make_loop, caplog):
    async def run():
        loop, key = await _start(make_loop)
        jobs = await _left_behind(loop, key, 20)
        bad, tried, broken = set(jobs[:17]), collections.Counter(), [True]      # more than one handout, in front
        real = loop.history.store_oracle_mesh_command_result

        async def refuse(**fields):
            if broken[0] and fields["dispatch_id"] in bad:
                tried[fields["dispatch_id"]] += 1
                raise RuntimeError("no room for this one")
            return await real(**fields)

        loop.history.store_oracle_mesh_command_result = refuse
        _later(loop)
        pauses = [await _look(loop)]
        assert {job for job, _, done in _receipts(loop) if done} == set(jobs) - bad
        for _ in range(8):
            _later(loop, pauses[-1])
            pauses.append(await _look(loop))
        # One, two, five, ten and then every thirty minutes; and all of them stay.
        assert pauses == [60, 120, 300, 600, 1800, 1800, 1800, 1800, 1800] and set(tried.values()) == {9}
        _later(loop, 3 * 86400)
        await loop.queue.state.pc_helper_report_store.prune(force=True)
        assert _inbox(loop) == 17 and await loop.commands.next_final() is None
        broken[0] = False
        assert await _look(loop) is None
        assert sorted(_receipts(loop)) == sorted((job, "result", 1) for job in jobs)
        assert sum(_told(loop, "left-%03d " % index) for index in range(20)) == 20 and _inbox(loop) == 0
        await loop.client.aclose()
        return bad

    bad = _run(run())
    lines = [record.getMessage() for record in caplog.records if record.getMessage().startswith("pc_helper_result=left")]
    assert "pc_helper_result=left tries=0 reason=oracle_mesh_original_unavailable" in lines
    assert "pc_helper_result=left tries=5 reason=oracle_mesh_original_unavailable" in lines
    assert not any(job in line for job in bad for line in lines)


# -- how seldom it asks ------------------------------------------------------------------------------
def _host(answers):
    """A host whose queue answers the look from a list, the last answer for ever."""
    app = Starlette(lifespan=LifespanHooks())
    asked = []

    async def call(method, **arguments):
        asked.append(method)
        answer = answers.pop(0) if len(answers) > 1 else answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer

    app.state.queue_client = SimpleNamespace(call=call)
    return app, asked


def test_with_nothing_waiting_a_host_asks_once_when_it_starts_and_then_only_when_told():
    async def run():
        app, asked = _host([{"results": [], "again_in": None}])
        assert direct.install_pc_helper_results(app, {direct.HELPER_RESULTS_ENV: "on"})
        direct.keep_looking(app)
        async with app.router.lifespan_context(app):
            await asyncio.sleep(0.3)
            assert asked == ["waiting_helper_results"]
            direct.look_again(app)
            await asyncio.sleep(0.1)
            assert len(asked) == 2
        assert app.state.pc_helper_results.looker.cancelled() or app.state.pc_helper_results.looker.cancelling()

    asyncio.run(run())


def test_with_the_switch_off_nothing_is_registered_and_nothing_is_asked():
    app, asked = _host([{"results": [], "again_in": None}])
    assert not direct.install_pc_helper_results(app, {})
    direct.keep_looking(app)
    direct.look_again(app)
    assert not lifespan_hooks(app).on_startup and not lifespan_hooks(app).on_shutdown and asked == []


def test_a_queue_that_is_away_is_asked_again_and_an_older_one_is_not(monkeypatch):
    async def run():
        away, nothing = QueueUnavailable("away", status_code=503), {"results": [], "again_in": None}
        app, asked = _host([away, away, nothing])
        direct.install_pc_helper_results(app, {direct.HELPER_RESULTS_ENV: "on"})
        state = app.state.pc_helper_results
        assert await direct._look_once(app, state) == direct.QUEUE_AWAY == 20
        monkeypatch.setattr(direct, "QUEUE_AWAY", 0.05)
        looker = asyncio.create_task(direct._look(app, state))
        await asyncio.sleep(0.4)
        looker.cancel()
        assert len(asked) == 3                                   # away twice, then answered: nothing more
        app, _ = _host([QueueUnavailable("unknown", status_code=400)])
        assert await direct._look_once(app, state) is None

    asyncio.run(run())


def test_a_queue_that_goes_away_in_the_middle_loses_nothing(make_loop):
    async def run():
        loop, key = await _start(make_loop)
        jobs = await _left_behind(loop, key, 6)
        _later(loop)
        real, calls, gone = loop.client.call, [0], [True]

        async def call(method, **arguments):
            calls[0] += 1
            if gone[0] and calls[0] > 14:
                raise QueueUnavailable("away", unanswered=True)
            return await real(method, **arguments)

        loop.client.call = call
        assert await _look(loop) == direct.QUEUE_AWAY
        gone[0] = False
        _switch(loop, True)
        for _ in range(3):
            _later(loop, 130)
            await _look(loop)
        assert sorted(_receipts(loop)) == sorted((job, "result", 1) for job in jobs)
        assert [_told(loop, "left-%03d " % index) for index in range(6)] == [1] * 6 and _inbox(loop) == 0
        await loop.client.aclose()

    _run(run())


def test_a_final_whose_answer_the_host_never_heard_makes_it_look(make_loop):
    async def run():
        loop, key = await _start(make_loop)
        dispatch_id = await _job(loop, key)
        real = loop.client.call

        async def call(method, **arguments):
            result = await real(method, **arguments)
            if method == "accept_helper_report" and isinstance(result.get("result_of"), dict):
                raise QueueUnavailable("no answer", unanswered=True)
            return result

        loop.client.call = call
        answers, *_ = await loop.run_job(key, dispatch_id)
        assert answers[-1].status_code == 503 and loop.chat.state.pc_helper_results.wake.is_set()
        _later(loop)
        assert await _look(loop) is None and _told(loop) == 1
        await loop.client.aclose()

    _run(run())


def test_a_sort_of_result_the_host_does_not_know_is_not_handed_to_it(make_loop, monkeypatch):
    async def run():
        loop, key = await _start(make_loop)
        await _left_behind(loop, key, 1)
        _later(loop)
        monkeypatch.setattr(store, "final_kind", lambda row: {"kind": "desktop"})
        assert await loop.client.call("waiting_helper_results") == {"results": [], "again_in": None}
        await loop.client.aclose()

    _run(run())


def test_only_the_job_that_was_stored_can_be_let_go(make_loop):
    async def run():
        loop, key = await _start(make_loop)
        job, = await _left_behind(loop, key, 1)
        names = {name: value for name, value in (await loop.commands.result_of(job)).items() if name != "tool_call_ref"}
        assert await loop.client.call("helper_result_followed", dispatch_id=job, **names) is False
        await loop.commands.reports.mark_stored(job)             # the mark alone is not the end
        assert await loop.client.call("helper_result_followed", dispatch_id=job, **names) is False
        assert _inbox(loop) == 1
        _later(loop)
        assert await _look(loop) is None and _told(loop, WORDS) == 1
        await loop.client.aclose()

    _run(run())


def test_the_real_host_looks_when_it_starts():
    source = (Path(direct.__file__).with_name("local_cpython.py")).read_text("utf-8")
    assert source.index("install_pc_helper_jobs(app, os.environ)") < source.index("keep_looking(app)")
    assert json.dumps(store._LEFT_ALONE) == "[1, 1, 2, 5, 10, 30]"

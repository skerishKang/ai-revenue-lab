"""One PC whose helper runs screen steps, and the real server around it (#9124 desktop).

The helper's code is the real one (take, strict stop read, the marks, the step, its reports) and so are the
Chat routes, the direct door, the queue and the executor that carries the finished step to the result
route. Only the thin Windows layer is a stand-in: no screen is looked at and no key or button is pressed.
"""
from __future__ import annotations

import asyncio
import contextlib
from functools import partial
from pathlib import Path
import secrets
import sys
import threading

_CLAW_TESTS = Path(__file__).resolve().parents[3] / "claw-connect" / "tests"
if str(_CLAW_TESTS) not in sys.path:
    sys.path.append(str(_CLAW_TESTS))

import test_9124_helper_commands as commands  # noqa: E402
from test_9124_helper_commands import CONV, FUTURE, NODE, OWNER, RUN  # noqa: E402
from test_9124_helper_direct_e2e import SECRET, Bridge  # noqa: E402

from app.desktop_typed_text import deposit_typed_text, type_marker_op  # noqa: E402
from claw_connect import helper_direct_jobs as helper  # noqa: E402
from claw_connect.helper_desktop_step import StartMarks, serve_desktop_step  # noqa: E402
from claw_connect.helper_device_key import DeviceKey  # noqa: E402
from claw_connect.helper_door_client import HelperDoorClient  # noqa: E402
from desktop_stand_in import StandIn  # noqa: E402

PAST = "2020-01-01T00:00:00.000Z"
SWITCH = "MESH_QUEUE_PC_HELPER_DESKTOP"


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=90))


class DesktopPc:
    """``queue_on`` and ``chat_on`` are the two halves of the switch."""

    def __init__(self, make_loop, tmp_path, monkeypatch, *, queue_on=True, chat_on=True, **flags):
        self.make_app, self.built = commands.create_app, {}

        def create_app(**asked):
            self.built = {**asked, "pc_helper_desktop": queue_on}
            return self.make_app(**self.built)

        monkeypatch.setattr(commands, "create_app", create_app)
        if chat_on:
            monkeypatch.setitem(commands.SWITCHES, SWITCH, "on")
        monkeypatch.setattr(helper, "HELD_TAKE", 1)          # so a helper that ends does not wait long at the door
        self.loop = make_loop(**{"cancel_poll": True, **flags})
        self.win, self.marks, self.private = StandIn(), tmp_path / "표시", None
        self.steps = 0
        self.jobs_seen: list[dict] = []
        #: What a test hangs into the way: each may raise to cut the line at that very place.
        self.after_take = lambda job: None
        self.before_step = lambda: None
        self.before_report = lambda body: None
        self.after_report = lambda job, body, answer: None

    # -- the server --------------------------------------------------------------
    def restart_queue(self, **changed):
        """The queue process ends and starts again on the same file; what it held in memory is gone."""
        loop = self.loop
        loop.queue = self.make_app(**{**self.built, **changed})
        state = loop.queue.state
        state.pc_device_pairing_store.device_keys._now = lambda: loop.now
        state.pc_helper_door_store._now = lambda: loop.now
        loop.commands, loop.authority = state.pc_helper_command_store, state.history_store
        if loop.commands is not None:
            loop.commands._now = lambda: loop.now

    @property
    def jobs(self):
        return self.loop.queue.state.pc_helper_job_store

    async def stage(self, op, *, run_id=RUN, owner=OWNER, node=NODE):
        loop = self.loop
        if run_id not in loop.recorded:
            await loop.history.record_claw_run(owner, run_id, "test", "desktop_task", "Test", "running",
                                               conversation_id=CONV)
            loop.recorded.add(run_id)
        self.steps += 1
        tag, step = secrets.token_hex(8), "desktop-step-%d" % self.steps
        row = await loop.authority.create_oracle_mesh_dispatch(
            user_id=owner, run_id=run_id, command_id="cmd-" + tag, request_id="request-" + tag,
            tool_request_ref=step, revision_ref="revision-" + tag, evidence_ref=None,
            request_fingerprint="fixture-" + tag, account_ref=owner, workspace_ref="workspace",
            device_id=node, binding_ref=None, node_ref=node, root_ref="mesh_terminal", path_relative="command",
            file_path="command", expires_at=FUTURE, kind="desktop", command_text=op, tool_call_ref=step,
            read_only=False)
        return row["dispatch_id"]

    async def stage_text(self, text, **more):
        ref = await deposit_typed_text(self.loop.client, text)
        return await self.stage(type_marker_op(text, ref), **more)

    def state(self, job):
        return self.loop.dispatch(job)[:2]

    def lapse(self, job):
        """The lease of a taken step ran out: its helper said nothing for that long."""
        self.loop.queue_db.execute("UPDATE oracle_mesh_dispatch SET claimed_until=? WHERE dispatch_id=?", (PAST, job))
        self.loop.queue_db.execute("UPDATE queue_helper_jobs SET lease_until=? WHERE dispatch_id=?", (PAST, job))

    async def for_the_executor(self):
        """The step the executor would be given next on the old path."""
        row = await self.loop.authority.oldest_pending_oracle_mesh_dispatch()
        return None if row is None else row["dispatch_id"]

    async def until(self, check, what):
        for _ in range(400):
            if check():
                return
            await asyncio.sleep(0.05)
        raise AssertionError("never: " + what)

    def final_there(self, job):
        return self.loop.queue_db.execute(
            "SELECT 1 FROM queue_helper_report_inbox WHERE dispatch_id=? AND final_json IS NOT NULL",
            (job,)).fetchone() is not None

    async def landed(self, job, ends):
        if self.loop.by_chat:
            await self.until(lambda: self.state(job)[0] != "pending", "the host stored it")
        else:
            await self.until(lambda: self.final_there(job) or self.state(job)[0] != "pending",
                             "the helper's answer or queue refusal")
            if self.final_there(job):
                report = await asyncio.to_thread(self.loop.executor(asyncio.get_running_loop()).run_once)
                assert report["ok"] is True, report
        assert self.state(job) == ends

    async def look(self, **more):
        job = await self.stage("desktop:capture", **more)
        await self.landed(job, ("done", "captured"))
        return job

    # -- the PC ------------------------------------------------------------------
    @contextlib.asynccontextmanager
    async def helper(self, *, desktop=True, desktop_actions=True):
        """One life of the helper: leaving the block is the end of its process, marks stay on the disk."""
        loop, aloop = self.loop, asyncio.get_running_loop()
        if self.private is None:
            self.private = await loop.enrolled()
        key, bridge = DeviceKey(node=NODE, seed=self.private.private_bytes_raw()), Bridge(loop, aloop)
        door = HelperDoorClient(key=key, post=bridge.door, clock=lambda: loop.now.timestamp(), spread=lambda: 0.0)

        def take(path, headers, body):
            answer = bridge.door(path, headers, body)
            job = (helper._json(answer.body) or {}).get("job")
            if job is not None:
                self.jobs_seen.append(job)
                self.after_take(job)
            return answer

        def report(path, headers, body):
            if path != helper.REPORT_PATH:
                return bridge.front(path, headers, body)
            self.before_report(body)
            answer = bridge.front(path, headers, body)
            self.after_report(headers[helper.DISPATCH_HEADER], body, answer)
            return answer

        serve = partial(serve_desktop_step, win=self.win,
                        marks=StartMarks(self.marks, now=lambda: loop.now.timestamp()))

        def execute(request, sink, **how):
            self.before_step()
            serve(request, sink, **how)

        doors = helper.JobsDoor(door=door, key=key, take_post=take, report_post=report, desktop=desktop,
                                desktop_actions=desktop_actions)
        stop = threading.Event()
        direct = helper.DirectHelper(door=door, jobs=doors, secret=SECRET, limit=2, execute=helper._refuse,
                                     desktop_execute=execute if desktop else None,
                                     job_wait=lambda seconds: stop.wait(0.1))
        thread = threading.Thread(target=direct.run, args=(stop,),
                                  kwargs={"wait": lambda seconds: stop.wait(0.1)}, daemon=True)
        self.jobs._asked.clear()
        thread.start()
        try:
            await self.until(lambda: self.jobs._asked, "the helper asked")
            yield
        finally:
            stop.set()
            await asyncio.to_thread(thread.join, 15)

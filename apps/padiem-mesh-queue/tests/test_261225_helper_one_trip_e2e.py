"""#9124: today's helper and the real server, with the one-trip switch on: fewer requests, the same result.

The helper's code is the real one (claw_connect.helper_direct_jobs) and so are the Chat routes, the door, the
queue and both databases (test_9124_helper_commands); only the child is a stand-in, so what ran is counted.
One test goes through several jobs, because putting the server together is what takes the time.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import json
from pathlib import Path
import secrets
import sys
import threading

sys.path.append(str(Path(__file__).resolve().parents[2] / "claw-connect"))
from app.oracle_mesh_helper_report import BODY_BYTES, ORACLE_MESH_HELPER_REPORT_PATH  # noqa: E402
from claw_connect import helper_direct_jobs as helper  # noqa: E402
from claw_connect import helper_one_trip as words  # noqa: E402
from claw_connect.helper_device_key import DeviceKey  # noqa: E402
from claw_connect.helper_door_client import HelperDoorClient  # noqa: E402
from test_9124_helper_commands import NODE, OUTPUT, OWNER, make_loop  # noqa: E402,F401
from test_9124_helper_direct_e2e import SECRET, Bridge, _run  # noqa: E402


class Pc:
    """One PC with the real helper on it; what it asks the server and what it ran are written down."""

    def __init__(self, make_loop, *, on=True):  # noqa: F811
        self.loop = make_loop(cancel_poll=True, results=True, one_trip=on)
        self.asked, self.ran, self.stdout = [], [], OUTPUT
        self.on_report = lambda body, answer: answer
        #: Cleared, the command goes on only when a test says so.
        self.goes_on = threading.Event()
        self.goes_on.set()

    def execute(self, request, sink):
        self.ran.append(1)
        sink.send({"status": "started"})
        assert self.goes_on.wait(20)
        for at in range(0, len(self.stdout), 100_000):
            sink.send({"status": "stdout", "data_b64": base64.b64encode(self.stdout[at:at + 100_000]).decode()})
        sink.send({"status": "ok", "exit_code": 0})

    @contextlib.asynccontextmanager
    async def helper(self):
        loop, aloop = self.loop, asyncio.get_running_loop()
        key = DeviceKey(node=NODE, seed=(await loop.enrolled()).private_bytes_raw())
        bridge = Bridge(loop, aloop)

        def front(path, headers, body):
            self.asked.append((path, body))
            answer = bridge.front(path, headers, body)
            return self.on_report(body, answer) if path == helper.REPORT_PATH else answer

        door = HelperDoorClient(key=key, post=bridge.door, clock=lambda: loop.now.timestamp(), spread=lambda: 0.0)
        jobs = helper.JobsDoor(door=door, key=key, take_post=bridge.door, report_post=front)
        stop = threading.Event()
        direct = helper.DirectHelper(door=door, jobs=jobs, secret=SECRET, limit=2, execute=self.execute,
                                     job_wait=lambda seconds: stop.wait(0.05))
        thread = threading.Thread(target=direct.run, args=(stop,), kwargs={"wait": lambda _: stop.wait(0.05)}, daemon=True)
        thread.start()
        try:
            await self.until(lambda: loop.queue.state.pc_helper_job_store._asked, "the helper asked")
            yield
        finally:
            stop.set()
            await asyncio.to_thread(thread.join, 30)

    async def until(self, check, what):
        for _ in range(600):
            if check():
                return
            await asyncio.sleep(0.02)
        raise AssertionError("never: " + what)

    async def job(self, *, ends="exited", messages=1):
        """One command from its row to its stored result: how it ended, once, and what the helper asked for it."""
        loop, told, ran = self.loop, len(self.loop.messages()), len(self.ran)
        self.asked.clear()
        self.run = "run_" + secrets.token_hex(16)
        job = await loop.stage(run=self.run)
        await self.until(lambda: loop.queue_db.execute(
            "SELECT 1 FROM oracle_mesh_result_attempts WHERE dispatch_id=? AND finished_at IS NOT NULL", (job,)).fetchone(),
            "the stored result")
        await self.until(lambda: not [name for name in threading.enumerate() if name.name == "padiem-helper-job-report"],
                         "the helper let it go")
        size, = loop.queue_db.execute(                           # one receipt, over every byte
            "SELECT result_bytes FROM oracle_mesh_result_attempts WHERE dispatch_id=?", (job,)).fetchall()
        assert size[0] == (len(self.stdout) if ends == "exited" else 0) and loop.dispatch(job)[1] == ends
        assert messages is None or len(loop.messages()) == told + messages
        reads = sum(path != ORACLE_MESH_HELPER_REPORT_PATH for path, _ in self.asked)
        kinds = [json.loads(body)["kind"] for path, body in self.asked if path == ORACLE_MESH_HELPER_REPORT_PATH]
        assert max(len(body) for _, body in self.asked) <= BODY_BYTES
        return len(self.ran) - ran, reads, kinds


def test_with_the_switch_on_a_short_command_needs_fewer_requests_and_every_mishap_ends_the_same(make_loop, monkeypatch):  # noqa: F811
    monkeypatch.setattr(helper, "HELD_TAKE", 1)              # so a helper that ends does not wait long at the door

    async def run():
        pc = Pc(make_loop)
        loop = pc.loop
        async with pc.helper():
            ran, reads, kinds = await pc.job()
            assert (ran, reads) == (1, 0) and set(kinds) == {"bundle"} and len(kinds) <= 3

            # The answer to every first bundle is lost: the same is sent again, run once, stored once.
            lost = []

            def lose(body, answer):
                if body not in lost:
                    lost.append(body)
                    raise OSError("the answer is gone")
                return answer

            pc.on_report = lose
            assert (await pc.job())[0] == 1 and lost
            pc.on_report = lambda body, answer: answer

            # More than one request holds.
            pc.stdout = OUTPUT * (700_000 // len(OUTPUT))
            ran, reads, kinds = await pc.job(messages=None)
            assert (ran, reads) == (1, 0) and len(kinds) >= 3
            pc.stdout = OUTPUT

            # The stop comes in the moment the job is handed over: nothing runs, and nobody asked again.
            claim = loop.authority.claim_for_helper_link

            async def stopped_right_after(**asked):
                lease = await claim(**asked)
                await loop.authority.cancel_oracle_mesh_dispatches_for_run(user_id=OWNER, run_id=pc.run)
                return lease

            loop.authority.claim_for_helper_link = stopped_right_after
            assert await pc.job(ends="cancelled") == (0, 0, ["bundle"])
            loop.authority.claim_for_helper_link = claim

            # The PC slept on the answer: the server is asked before the start, as ever.
            with monkeypatch.context() as patch:
                patch.setattr(words.Since, "seconds", lambda self: 3600)
                ran, reads, kinds = await pc.job()
                assert (ran, reads) == (1, 1) and set(kinds) == {"bundle"}

            # The queue's switch goes off while the helper has the job: one by one, the very same reports.
            reports, taken = loop.queue.state.pc_helper_report_store, []

            def off_after_the_first(body, answer):
                taken.append(json.loads(body)["kind"])
                reports.bundles = False
                pc.goes_on.set()
                return answer

            pc.goes_on.clear()

            pc.on_report = off_after_the_first
            assert (await pc.job())[0] == 1
            assert taken[:2] == ["bundle", "bundle"] and taken[2:4] == ["stdout", "final"]
        await loop.client.aclose()

    _run(run())


def test_the_helpers_words_are_the_servers():
    from app import pc_helper_one_trip_door as door

    assert (words.ONE_TRIP_HEADER, words.ONE_TRIP_FIELD) == (door.ONE_TRIP_OPT_IN_HEADER, "one_trip")
    assert door.one_trip_field({words.ONE_TRIP_FIELD: {"good_for": 5, "cancelled": False}}) != {}
    assert helper.TOGETHER_BYTES < BODY_BYTES


def test_with_the_switch_off_the_same_helper_does_as_it_always_did(make_loop, monkeypatch):  # noqa: F811
    monkeypatch.setattr(helper, "HELD_TAKE", 1)

    async def run():
        pc = Pc(make_loop, on=False)
        async with pc.helper():
            assert await pc.job() == (1, 1, ["started", "stdout", "final"])
        await pc.loop.client.aclose()

    _run(run())

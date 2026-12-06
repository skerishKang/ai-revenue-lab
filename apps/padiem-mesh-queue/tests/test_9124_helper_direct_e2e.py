"""#9124 step six - the helper's own direct path against the real server, end to end.

The helper's code is the real one (``claw_connect.helper_direct_jobs``: the connect gate, the jobs
door client, the job runs and their reports); only its child process is a stand-in, because the
helper's runner starts Windows shells. The server is real: the Chat routes, the direct door, the
queue RPC and SQLite file, a Chat D1 file, and the Mesh executor's own ``run_once`` carrying each
finished job to the result route (the ``Loop`` of test_9124_helper_commands.py). Two commands for
one managed PC run side by side. Nothing here reaches a server, a PC or a secret.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from pathlib import Path
import secrets
import sys
import threading

import httpx
import pytest

QUEUE = Path(__file__).resolve().parents[1]
for _path in (QUEUE, QUEUE.with_name("padiem-chat")):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))
# The helper's package goes last, so it can never shadow a queue or Chat module.
if str(QUEUE.with_name("claw-connect")) not in sys.path:
    sys.path.append(str(QUEUE.with_name("claw-connect")))

from app import oracle_mesh_helper_report as inbox  # noqa: E402
from app import pc_device_key_wire as wire  # noqa: E402
from app.oracle_mesh_contract import ORACLE_MESH_HELPER_REPORT_PATH  # noqa: E402
from claw_connect import helper_direct_jobs as helper  # noqa: E402
from claw_connect.helper_device_key import DeviceKey  # noqa: E402
from claw_connect.helper_door_client import DoorAnswer, HelperDoorClient  # noqa: E402
from test_9124_helper_commands import (  # noqa: E402,F401  (make_loop is the fixture)
    DOOR_HOST, DOOR_PORT, NODE, OUTPUT, Loop, make_loop,
)

SECRET = b"e" * 64


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=90))


def test_the_helper_speaks_the_jobs_door_and_the_inbox_in_their_own_words():
    assert (helper.JOBS_TAKE_PATH, helper.JOBS_SIGNATURE_DOMAIN) == (wire.JOBS_TAKE_PATH, wire.JOBS_SIGNATURE_DOMAIN)
    assert helper.REPORT_PATH == ORACLE_MESH_HELPER_REPORT_PATH
    assert helper.REPORT_SIGNATURE_DOMAIN == wire.REPORT_SIGNATURE_DOMAIN
    assert (helper.DISPATCH_HEADER, helper.SEQ_HEADER, helper.REPORT_PROOF_HEADER) == (
        inbox.DISPATCH_HEADER, inbox.SEQ_HEADER, inbox.PROOF_HEADER)
    assert helper.REPORT_PIECE_BYTES == inbox.PIECE_BYTES
    for _ in range(8):
        at, nonce = str(1_765_000_000 + secrets.randbelow(10**6)), secrets.token_hex(16)
        digest = hashlib.sha256(secrets.token_bytes(24)).hexdigest()
        dispatch = "dsp_" + secrets.token_hex(16)
        assert helper.jobs_message(at, nonce, digest) == wire.jobs_message(at, nonce, digest)
        assert helper.report_message(dispatch, 3, at, nonce, digest) == wire.report_message(
            dispatch, 3, at, nonce, digest)


class Bridge:
    """The helper's two hosts, carried in process onto the test's event loop."""

    def __init__(self, loop: Loop, aloop):
        self.loop, self.aloop = loop, aloop

    def _send(self, app, base, peer, path, headers, body, extra=None):
        coro = self.loop._post(app, base, path, peer=peer, headers={**headers, **(extra or {})}, content=body)
        answer = asyncio.run_coroutine_threadsafe(coro, self.aloop).result(timeout=30)
        return DoorAnswer(answer.status_code, {k.lower(): v for k, v in answer.headers.items()}, answer.content)

    def door(self, path, headers, body):
        return self._send(self.loop.door, f"https://{DOOR_HOST}:{DOOR_PORT}", "127.0.0.1", path, headers,
                          body, {"CF-Connecting-IP": "203.0.113.7"})

    def front(self, path, headers, body):
        return self._send(self.loop.door, "https://chat.invalid", "192.0.2.9", path, headers, body)


def test_two_commands_for_one_managed_pc_run_side_by_side_and_both_results_land(make_loop, tmp_path):
    async def run():
        aloop = asyncio.get_running_loop()
        loop = make_loop()
        private = await loop.enrolled()
        key = DeviceKey(node=NODE, seed=private.private_bytes_raw())
        bridge = Bridge(loop, aloop)
        door = HelperDoorClient(key=key, post=bridge.door, clock=lambda: loop.now.timestamp(),
                                spread=lambda: 0.0)
        jobs = helper.JobsDoor(door=door, key=key, take_post=bridge.door, report_post=bridge.front)
        side_by_side = threading.Barrier(2, timeout=20)

        def execute(request, sink):
            sink.send({"status": "started"})
            sink.send({"status": "stdout", "data_b64": base64.b64encode(OUTPUT).decode("ascii")})
            side_by_side.wait()             # both jobs are running at this moment, or this times out
            sink.send({"status": "ok", "exit_code": 0})

        stop = threading.Event()
        status = tmp_path / "상태" / helper.STATUS_NAME
        direct = helper.DirectHelper(door=door, jobs=jobs, secret=SECRET, limit=2, execute=execute,
                                     status_path=status, job_wait=lambda seconds: stop.wait(0.2))
        thread = threading.Thread(target=direct.run, args=(stop,),
                                  kwargs={"wait": lambda seconds: stop.wait(0.1)}, daemon=True)
        thread.start()
        try:
            async def until(check, what):
                for _ in range(600):
                    if check():
                        return
                    await asyncio.sleep(0.05)
                raise AssertionError("never: " + what)

            # Connected and asking: the queue counts this helper as present.
            await until(lambda: loop.queue.state.pc_helper_job_store._asked, "the helper asked for jobs")
            first = await loop.stage()
            second = await loop.stage(run="run_" + "7" * 32)
            assert loop.helper_row(first)[0] == loop.helper_row(second)[0] == "assigned"

            def finals():
                rows = loop.queue_db.execute(
                    "SELECT COUNT(*) FROM queue_helper_report_inbox WHERE dispatch_id IN (?,?) "
                    "AND final_json IS NOT NULL", (first, second)).fetchone()
                return rows[0] == 2
            await until(finals, "both finals in the inbox")
            assert not side_by_side.broken
            executor = loop.executor(aloop)
            for _ in range(2):
                report = await asyncio.to_thread(executor.run_once)
                assert report["ok"] is True, report
            assert [loop.dispatch(job)[:2] for job in (first, second)] == [("done", "exited")] * 2
            assert sum(OUTPUT.decode("utf-8").strip() in message for message in loop.messages()) == 2
            # Each job's final, sent again, hears it may let go; the helper ends both.
            await until(lambda: direct.finished == 2, "both jobs let go")
            await until(lambda: not [t for t in threading.enumerate() if t.name == "padiem-helper-job-report"],
                        "the job workers wrote their last status")
            recorded = json.loads(status.read_text(encoding="utf-8"))
            assert (recorded["limit"], recorded["running"], recorded["taken"], recorded["finished"]) == (2, 0, 2, 2)
        finally:
            stop.set()
            await asyncio.to_thread(thread.join, 30)
            await loop.client.aclose()

    _run(run())

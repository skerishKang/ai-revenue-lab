"""One PC with a real helper on it and the real server around both, for the direct file tests (#9124 files).

The helper's code is the real one (take, stop read, the work, its reports) and so are the Chat routes,
the direct door, the queue and the executor that carries the finished job to the result route. The
files are real ones in a temporary folder. Nothing reaches a server or another PC.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
from datetime import date
import json
import secrets
import threading

from test_9124_helper_commands import NODE, OWNER
from test_9124_helper_direct_e2e import SECRET, Bridge

from app.oracle_mesh_pc_write import _pc_backup_dir
from claw_connect import helper_backup_store as backups
from claw_connect import helper_direct_jobs as helper
from claw_connect.helper_device_key import DeviceKey
from claw_connect.helper_door_client import HelperDoorClient
from claw_connect.helper_file_ops import serve_file_op
from claw_connect.helper_file_write import serve_file_write
from padiem_ai_core import pc_file_op_wire as wire

OLD = "처음\r\n".encode("utf-8")
PAST = "2020-01-01T00:00:00Z"


def run(coro):
    asyncio.run(asyncio.wait_for(coro, timeout=90))


class Pc:
    """One approved folder on this PC, a real helper on it, and the real server around both."""

    def __init__(self, make_loop, tmp_path, monkeypatch, *, files=False, sessions=None, results=False):
        self.root = tmp_path / "승인 폴더"
        self.root.mkdir()
        (self.root / "글.txt").write_bytes(OLD)
        self.folder = str(self.root).replace("\\", "/")
        self.day = _pc_backup_dir(self.folder, date.today().isoformat())
        self.loop = make_loop(cancel_poll=True, writes=True, files=files, sessions=sessions is not None, results=results)
        #: The helper's one session store, for the tests of sessions; None is a helper without them.
        self.sessions = sessions
        self.shown = threading.Event()
        self.changed = threading.Event()
        self.line_cut = False
        #: A test's own hand on the asks for a large write's bytes: (the real ask, what was asked) -> the answer.
        self.data_door = None
        self.printed: list[bytes] = []
        #: What runs a user command here, for the tests of commands; None is a helper without that word.
        self.execute = None
        monkeypatch.setattr(backups, "backup_place", lambda _root: tmp_path / "backup")
        monkeypatch.setenv(wire.WRITE_SWITCH_ENV, "on")
        # The door holds an ask for the next job as it really does, only not so long that a test's end waits for it.
        monkeypatch.setattr("pc_helper_job_store.HOLD_SECONDS", 1)
        monkeypatch.setenv("USERNAME", "member")

    def where(self, relative):
        return dict(root=self.folder, target=self.folder + "/" + relative, backup_dir=self.day)

    async def stage(self, command, operation=None):
        assert command.startswith(wire.HEADER_OPEN)
        job = await self.loop.stage(text=command, user_mode=False, read_only=False,
                                    background=operation is not None, operation=operation,
                                    tool_ref="step-" + secrets.token_hex(4))
        assert self.loop.helper_row(job)[0] in ("assigned", "leased")
        return job

    async def until(self, check, what):
        for _ in range(600):
            if check():
                return
            await asyncio.sleep(0.05)
        raise AssertionError("never: " + what)

    async def landed(self, job, ends=("done", "exited")):
        """Carry finished jobs to the result route, as the executor does, until this one is there."""
        executor = self.loop.executor(asyncio.get_running_loop())
        for _ in range(400):
            await asyncio.to_thread(executor.run_once)
            if self.loop.dispatch(job)[0] != "pending":
                break
            await asyncio.sleep(0.05)
        assert self.loop.dispatch(job)[:2] == ends, self.loop.dispatch(job)

    def accounts(self):
        """The account lines the helper printed (a long one is only previewed in the conversation)."""
        return [json.loads(base64.b64decode(line.strip().split(b"=", 1)[1]).decode("utf-8")) for line in self.printed]

    @contextlib.asynccontextmanager
    async def helper(self):
        loop, aloop = self.loop, asyncio.get_running_loop()
        private = await loop.enrolled()
        loop.queue_db.execute("UPDATE pc_device_links SET roots_json=? WHERE user_id=?", (json.dumps(
            [{"root_ref": "r0", "label": "승인 폴더", "path": self.folder, "state": "active",
              "approved_at": "2026-01-01T00:00:00Z", "revoked_at": None}], ensure_ascii=False), OWNER))
        key, bridge = DeviceKey(node=NODE, seed=private.private_bytes_raw()), Bridge(loop, aloop)
        door = HelperDoorClient(key=key, post=bridge.door, clock=lambda: loop.now.timestamp(), spread=lambda: 0.0)

        def knock(path, headers, body):
            if self.data_door is not None and b'"offset"' in body:
                return self.data_door(lambda: bridge.door(path, headers, body), json.loads(body))
            return bridge.door(path, headers, body)

        def report(path, headers, body):
            if self.line_cut and path == helper.REPORT_PATH and (self.changed.is_set() or self.shown.is_set()):
                raise OSError("the line is gone")
            return bridge.front(path, headers, body)

        class Heard:
            def __init__(self, sink):
                self.sink, self.stop = sink, sink.stop

            def send(_self, frame):
                if frame["status"] == "stdout":
                    self.printed.append(base64.b64decode(frame["data_b64"]))
                return _self.sink.send(frame)

        def change(request, sink):
            serve_file_write(request, Heard(sink))
            self.changed.set()

        def read(request, sink):
            serve_file_op(request, sink)
            self.shown.set()

        jobs = helper.JobsDoor(door=door, key=key, take_post=knock, report_post=report, files=True,
                               commands=self.execute is not None, sessions=self.sessions is not None)
        stop = threading.Event()
        direct = helper.DirectHelper(door=door, jobs=jobs, secret=SECRET, limit=4,
                                     execute=self.execute or helper._refuse,
                                     write_execute=change, file_execute=read, sessions=self.sessions,
                                     job_wait=lambda seconds: stop.wait(0.2))
        thread = threading.Thread(target=direct.run, args=(stop,),
                                  kwargs={"wait": lambda seconds: stop.wait(0.2)}, daemon=True)
        thread.start()
        try:
            await self.until(lambda: loop.queue.state.pc_helper_job_store._files, "the helper said its level")
            yield
        finally:
            stop.set()
            await asyncio.to_thread(thread.join, 10)

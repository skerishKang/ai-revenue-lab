"""#9124 files levels 3 and 4: approved changes from the server's builder to real files and back, end to end.

The helper's code is the real one (take, strict stop read, the change, its reports) and so are the
Chat routes, the direct door, the queue and the executor that carries the finished job to the result
route. The files are real ones in a temporary folder. Nothing reaches a server or another PC.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import json
import os
import secrets
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_9124_helper_direct_e2e import SECRET, Bridge  # noqa: E402
from test_9124_helper_commands import NODE, OWNER, make_loop  # noqa: E402,F401  (make_loop is the fixture)

from app.oracle_mesh_pc_attachment import attachment_chunks_at, chunk_base64  # noqa: E402
from app.oracle_mesh_pc_write import _pc_backup_dir, _pc_write_command  # noqa: E402
from app.pc_file_write_direct import led_attachment_chunk, led_attachment_commit, led_write_command  # noqa: E402
from claw_connect import helper_backup_store as backups  # noqa: E402
from claw_connect import helper_direct_jobs as helper  # noqa: E402
from claw_connect.helper_device_key import DeviceKey  # noqa: E402
from claw_connect.helper_door_client import HelperDoorClient  # noqa: E402
from claw_connect.helper_file_write import serve_file_write  # noqa: E402
from padiem_ai_core import pc_file_op_wire as wire  # noqa: E402
from padiem_ai_core.pc_action_verification import verify_pc_action  # noqa: E402

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="the helper changes files on a local Windows drive")
OLD, NEW = "처음\r\n".encode("utf-8"), "승인 받은 글 😀\r\n".encode("utf-8")
PAST = "2020-01-01T00:00:00Z"


class Pc:
    """One approved folder on this PC, a real helper on it, and the real server around both."""

    def __init__(self, make_loop, tmp_path, monkeypatch):  # noqa: F811
        self.root = tmp_path / "승인 폴더"
        self.root.mkdir()
        (self.root / "글.txt").write_bytes(OLD)
        self.folder = str(self.root).replace("\\", "/")
        self.day = _pc_backup_dir(self.folder, "2026-12-24")
        self.loop = make_loop(cancel_poll=True, writes=True)
        self.changed = threading.Event()
        self.line_cut = False
        self.printed: list[bytes] = []
        monkeypatch.setattr(backups, "backup_place", lambda _root: tmp_path / "backup")
        monkeypatch.setenv(wire.WRITE_SWITCH_ENV, "on")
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

    async def landed(self, job):
        """Carry finished jobs to the result route, as the executor does, until this one is there."""
        executor = self.loop.executor(asyncio.get_running_loop())
        for _ in range(200):
            await asyncio.to_thread(executor.run_once)
            if self.loop.dispatch(job)[0] != "pending":
                break
            await asyncio.sleep(0.05)
        assert self.loop.dispatch(job)[:2] == ("done", "exited")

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

        def report(path, headers, body):
            if self.line_cut and path == helper.REPORT_PATH and self.changed.is_set():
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

        jobs = helper.JobsDoor(door=door, key=key, take_post=bridge.door, report_post=report, files=True)
        stop = threading.Event()
        direct = helper.DirectHelper(door=door, jobs=jobs, secret=SECRET, limit=4, execute=helper._refuse,
                                     write_execute=change, job_wait=lambda seconds: stop.wait(0.2))
        thread = threading.Thread(target=direct.run, args=(stop,),
                                  kwargs={"wait": lambda seconds: stop.wait(0.2)}, daemon=True)
        thread.start()
        try:
            await self.until(lambda: loop.queue.state.pc_helper_job_store._files, "the helper said its level")
            yield
        finally:
            stop.set()
            await asyncio.to_thread(thread.join, 10)


@pytest.fixture()
def pc(make_loop, tmp_path, monkeypatch):  # noqa: F811
    return Pc(make_loop, tmp_path, monkeypatch)


def _run(coro):
    asyncio.run(asyncio.wait_for(coro, timeout=90))


def _append(pc):
    command = led_write_command(_pc_write_command, op="write", relative="글.txt", append=True,
                                content_b64=base64.b64encode(NEW).decode("ascii"), **pc.where("글.txt"))
    return command, {"op": "write", "path": "글.txt", "mode": "append", "expected_bytes": len(NEW),
                     "expected_sha256": hashlib.sha256(NEW).hexdigest()}


def test_an_approved_write_lands_once_and_is_verified(pc):
    async def go():
        async with pc.helper():
            command, approved = _append(pc)
            await pc.landed(await pc.stage(command, approved))
            assert (pc.root / "글.txt").read_bytes() == OLD + NEW
            account, = pc.accounts()
            verdict = verify_pc_action(operation="write", path="글.txt", extra={}, account=account, state="done",
                                       termination="exited", exit_code=0, expected_content=approved)
            assert verdict["status"] == "verified" and Path(account["backup"]).read_bytes() == OLD
    _run(go())


def test_a_lost_answer_is_never_written_again_by_anybody(pc):
    async def go():
        pc.line_cut = True
        async with pc.helper():
            job = await pc.stage(*_append(pc))
            await pc.until(pc.changed.is_set, "the change")
            assert (pc.root / "글.txt").read_bytes() == OLD + NEW
            pc.loop.queue_db.execute("UPDATE oracle_mesh_dispatch SET claimed_until=? WHERE dispatch_id=?", (PAST, job))
            pc.loop.queue_db.execute("UPDATE queue_helper_jobs SET lease_until=? WHERE dispatch_id=?", (PAST, job))
            assert await pc.loop.authority.oldest_pending_oracle_mesh_dispatch() is None
            assert pc.loop.dispatch(job)[:2] == ("failed", "no_reply")
            await asyncio.sleep(0.8)                       # the helper keeps asking; nobody hands it out again
            assert (pc.root / "글.txt").read_bytes() == OLD + NEW
    _run(go())


def test_a_move_and_a_delete_land_and_the_deleted_file_is_in_the_bin_only(pc):
    async def go():
        async with pc.helper():
            moved = "padiem-test-옮긴 글.txt"
            await pc.landed(await pc.stage(led_write_command(
                _pc_write_command, op="move", relative="글.txt", destination=pc.folder + "/" + moved, **pc.where("글.txt")),
                {"op": "move", "path": "글.txt", "destination": moved}))
            assert [path.name for path in pc.root.iterdir()] == [moved]
            await pc.landed(await pc.stage(led_write_command(
                _pc_write_command, op="delete", relative=moved, **pc.where(moved)), {"op": "delete", "path": moved}))
            assert list(pc.root.iterdir()) == []
            verdicts = [verify_pc_action(operation=account["op"], path="x", extra={}, account=account, state="done",
                                         termination="exited", exit_code=0) for account in pc.accounts()]
            assert [verdict["status"] for verdict in verdicts] == ["verified", "verified"]
            assert verdicts[1]["recycled"] is True and pc.accounts()[1]["backup"] is None
    _run(go())


def test_a_chat_attachment_staged_all_at_once_arrives_in_order_and_whole(pc):
    async def go():
        body, relative = os.urandom(150_000), "첨부 파일.bin"
        digest = hashlib.sha256(body).hexdigest()
        where, token = pc.where(relative), "0123456789abcdef"
        async with pc.helper():
            for offset, piece in attachment_chunks_at(body):
                await pc.stage(led_attachment_chunk(offset=offset, chunk_b64=chunk_base64(piece), token=token, **where))
            last = await pc.stage(
                led_attachment_commit(relative=relative, token=token, expected_bytes=len(body), expected_sha256=digest,
                                      **where),
                {"op": "write", "mode": "attachment", "attachment_id": "att_1", "path": relative,
                 "expected_bytes": len(body), "expected_sha256": digest})
            await pc.landed(last)
            assert (pc.root / relative).read_bytes() == body
            assert sorted(path.name for path in pc.root.iterdir()) == ["글.txt", relative]
            assert [account["ok"] for account in pc.accounts()] == [True] * 4
    _run(go())

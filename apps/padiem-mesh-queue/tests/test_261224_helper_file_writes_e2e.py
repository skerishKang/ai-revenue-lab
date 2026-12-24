"""#9124 files level 3: one approved write from the server's builder to a real file and back, end to end.

The helper's code is the real one (take, strict stop read, the change, its reports) and so are the
Chat routes, the direct door, the queue and the executor that carries the finished job to the result
route. The file is a real one in a temporary folder. Nothing reaches a server or another PC.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_9124_helper_direct_e2e import SECRET, Bridge  # noqa: E402
from test_9124_helper_commands import NODE, OWNER, make_loop  # noqa: E402,F401  (make_loop is the fixture)

from app.oracle_mesh_pc_write import _pc_backup_dir, _pc_write_command  # noqa: E402
from app.pc_file_write_direct import led_write_command  # noqa: E402
from claw_connect import helper_backup_store as backups  # noqa: E402
from claw_connect import helper_direct_jobs as helper  # noqa: E402
from claw_connect.helper_device_key import DeviceKey  # noqa: E402
from claw_connect.helper_door_client import HelperDoorClient  # noqa: E402
from claw_connect.helper_file_write import serve_file_write  # noqa: E402
from padiem_ai_core import pc_file_op_wire as wire  # noqa: E402
from padiem_ai_core.pc_action_verification import verify_pc_action  # noqa: E402

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="the helper changes files on a local Windows drive")
OLD, NEW = "처음\r\n".encode("utf-8"), "승인 받은 글 😀\r\n".encode("utf-8")


@pytest.mark.parametrize("ending", ["answered", "answer-lost"])
def test_an_approved_write_lands_once_and_a_lost_answer_is_never_written_again(
        make_loop, tmp_path, monkeypatch, ending):  # noqa: F811
    root = tmp_path / "승인 폴더"
    root.mkdir()
    (root / "글.txt").write_bytes(OLD)
    folder = str(root).replace("\\", "/")
    monkeypatch.setattr(backups, "backup_place", lambda _root: tmp_path / "backup")
    monkeypatch.setenv(wire.WRITE_SWITCH_ENV, "on")
    monkeypatch.setenv("USERNAME", "member")
    command = led_write_command(
        _pc_write_command, op="write", root=folder, target=folder + "/글.txt", relative="글.txt", append=True,
        backup_dir=_pc_backup_dir(folder, "2026-12-24"), content_b64=base64.b64encode(NEW).decode("ascii"))
    assert command.startswith(wire.HEADER_OPEN)
    approved = {"op": "write", "path": "글.txt", "mode": "append", "expected_bytes": len(NEW),
                "expected_sha256": hashlib.sha256(NEW).hexdigest()}

    async def run():
        aloop = asyncio.get_running_loop()
        loop = make_loop(cancel_poll=True, writes=True)
        private = await loop.enrolled()
        loop.queue_db.execute("UPDATE pc_device_links SET roots_json=? WHERE user_id=?", (json.dumps(
            [{"root_ref": "r0", "label": "승인 폴더", "path": folder, "state": "active",
              "approved_at": "2026-01-01T00:00:00Z", "revoked_at": None}], ensure_ascii=False), OWNER))
        key = DeviceKey(node=NODE, seed=private.private_bytes_raw())
        bridge = Bridge(loop, aloop)
        door = HelperDoorClient(key=key, post=bridge.door, clock=lambda: loop.now.timestamp(), spread=lambda: 0.0)
        written = threading.Event()

        def report(path, headers, body):
            if ending == "answer-lost" and path == helper.REPORT_PATH and written.is_set():
                raise OSError("the line is gone")
            return bridge.front(path, headers, body)

        def change(request, sink):
            serve_file_write(request, sink)
            written.set()

        jobs = helper.JobsDoor(door=door, key=key, take_post=bridge.door, report_post=report, files=True)
        stop = threading.Event()
        direct = helper.DirectHelper(door=door, jobs=jobs, secret=SECRET, limit=2, execute=helper._refuse,
                                     write_execute=change, job_wait=lambda seconds: stop.wait(0.2))
        thread = threading.Thread(target=direct.run, args=(stop,),
                                  kwargs={"wait": lambda seconds: stop.wait(0.05)}, daemon=True)
        thread.start()

        async def until(check, what):
            for _ in range(600):
                if check():
                    return
                await asyncio.sleep(0.05)
            raise AssertionError("never: " + what)

        try:
            await until(lambda: loop.queue.state.pc_helper_job_store._files, "the helper said its level")
            job = await loop.stage(text=command, user_mode=False, read_only=False, background=True, operation=approved)
            assert loop.helper_row(job)[0] in ("assigned", "leased")
            await until(written.is_set, "the change")
            assert (root / "글.txt").read_bytes() == OLD + NEW
            if ending == "answer-lost":
                past = "2020-01-01T00:00:00Z"
                loop.queue_db.execute("UPDATE oracle_mesh_dispatch SET claimed_until=? WHERE dispatch_id=?", (past, job))
                loop.queue_db.execute("UPDATE queue_helper_jobs SET lease_until=? WHERE dispatch_id=?", (past, job))
                assert await loop.authority.oldest_pending_oracle_mesh_dispatch() is None
                assert loop.dispatch(job)[:2] == ("failed", "no_reply")
                await asyncio.sleep(0.5)                       # the helper keeps asking; nobody hands it out again
                assert (root / "글.txt").read_bytes() == OLD + NEW
                return
            await until(lambda: loop.queue_db.execute(
                "SELECT final_json FROM queue_helper_report_inbox WHERE dispatch_id=?", (job,)).fetchone()[0], "a final")
            answer = await asyncio.to_thread(loop.executor(aloop).run_once)
            assert answer["ok"] is True, answer
            assert loop.dispatch(job)[:2] == ("done", "exited")
            line = next(word for message in loop.messages() for word in message.split()
                        if word.startswith("PADIEM_PC_ACCOUNT="))
            account = json.loads(base64.b64decode(line.split("=", 1)[1]).decode("utf-8"))
            verdict = verify_pc_action(operation="write", path="글.txt", extra={}, account=account, state="done",
                                       termination="exited", exit_code=0, expected_content=approved)
            assert verdict["status"] == "verified"
            assert Path(account["backup"]).read_bytes() == OLD
        finally:
            stop.set()
            await asyncio.to_thread(thread.join, 10)

    asyncio.run(asyncio.wait_for(run(), timeout=90))

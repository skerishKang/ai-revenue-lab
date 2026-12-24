"""#9124 files levels 3 and 4: approved changes from the server's builder to real files and back, end to end.

The helper's code is the real one (take, strict stop read, the change, its reports) and so are the
Chat routes, the direct door, the queue and the executor that carries the finished job to the result
route. The files are real ones in a temporary folder. Nothing reaches a server or another PC.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "_support"))

from test_9124_helper_commands import make_loop  # noqa: E402,F401  (make_loop is the fixture)
from queue_helper_pc import OLD, PAST, Pc, run as _run  # noqa: E402

from app.oracle_mesh_pc_attachment import attachment_chunks_at, chunk_base64  # noqa: E402
from app.oracle_mesh_pc_write import _pc_write_command  # noqa: E402
from app.pc_file_write_direct import led_attachment_chunk, led_attachment_commit, led_write_command  # noqa: E402
from padiem_ai_core.pc_action_verification import verify_pc_action  # noqa: E402

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="the helper changes files on a local Windows drive")
NEW = "승인 받은 글 😀\r\n".encode("utf-8")


@pytest.fixture()
def pc(make_loop, tmp_path, monkeypatch):  # noqa: F811
    return Pc(make_loop, tmp_path, monkeypatch)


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

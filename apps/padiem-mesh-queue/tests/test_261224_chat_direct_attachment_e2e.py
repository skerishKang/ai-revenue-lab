"""#9124 - a chat attachment's save is told in the conversation even when the host dies right after its end.

A real helper writes a real file (queue_helper_pc). The host is cut between the moment the queue ends the
last step and the moment the host closes the save's run: on both ways a result comes, what follows the end
is done when the same result is heard of again.
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "_support"))

from test_9124_helper_commands import CONV, OWNER, make_loop  # noqa: E402,F401
from queue_helper_pc import Pc, run as _run  # noqa: E402

from app import pc_helper_result_store as direct  # noqa: E402
from app.chat_attachment_pc_result import saved_answer  # noqa: E402
from kagent.local_agent_oracle_mesh_executor import RESULT_PATH  # noqa: E402
from app.oracle_mesh_pc_attachment import attachment_chunks_at, chunk_base64  # noqa: E402
from app.pc_file_write_direct import led_attachment_chunk, led_attachment_commit  # noqa: E402

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="the helper changes files on a local Windows drive")
SAVE = "run_" + "8" * 32


@pytest.mark.parametrize("cut", [False, True], ids=["whole", "cut_after_the_end"])
@pytest.mark.parametrize("by_chat", [False, True], ids=["executor", "chat"])
def test_the_save_is_told_once_and_its_run_ends(make_loop, tmp_path, monkeypatch, by_chat, cut):  # noqa: F811
    async def go():
        pc = Pc(make_loop, tmp_path, monkeypatch)
        loop, body, relative = pc.loop, os.urandom(90_000), "첨부 파일.bin"
        if by_chat:
            assert direct.install_pc_helper_results(loop.chat, {direct.HELPER_RESULTS_ENV: "on"})
        digest, target, token = hashlib.sha256(body).hexdigest(), pc.folder + "/" + relative, "0123456789abcdef"
        await loop.history.record_claw_run(OWNER, SAVE, "chat", "pc_files_query", "PC 파일 저장: " + relative, "running",
                                           conversation_id=CONV)
        loop.recorded.add(SAVE)
        remote, dead, last = loop.client.call, [], []

        async def call(method, **arguments):
            result = await remote(method, **arguments)
            if (cut and not dead and last and method == "finish_oracle_mesh_dispatch"
                    and arguments["dispatch_id"] == last[0]):
                dead.append(1)
                raise asyncio.CancelledError                     # past every handler, as a stopped process is
            return result

        loop.client.call = call

        async def stage(command, part, operation=None):
            return await loop.stage(text=command, user_mode=False, background=operation is not None,
                                    operation=operation, run=SAVE,
                                    tool_ref="call:attachment:chat-%s:%s" % (token, part))

        async with pc.helper():
            for number, (offset, piece) in enumerate(attachment_chunks_at(body)):
                await stage(led_attachment_chunk(
                    offset=offset, chunk_b64=chunk_base64(piece), token=token, **pc.where(relative)), "part%d" % number)
            last.append(await stage(
                led_attachment_commit(relative=relative, token=token, expected_bytes=len(body),
                                      expected_sha256=digest, **pc.where(relative)), "commit",
                {"op": "write", "mode": "attachment", "attachment_id": "att_1", "path": relative,
                 "expected_bytes": len(body), "expected_sha256": digest,
                 "chat_save": {"name": relative, "target_path": target}}))
            executor = loop.executor(asyncio.get_running_loop())

            def status():
                return loop.chat_db.execute("SELECT status FROM claw_run_history WHERE run_id=?", (SAVE,)).fetchone()[0]

            for _ in range(400):
                if status() != "running":
                    break
                if not by_chat:
                    await asyncio.to_thread(executor.run_once)
                await asyncio.sleep(0.05)
        assert (pc.root / relative).read_bytes() == body and dead == ([1] if cut else [])
        assert status() == "completed" and loop.dispatch(last[0])[:2] == ("done", "exited")
        assert loop.messages().count(saved_answer(target, len(body))) == 1
        if by_chat:
            assert RESULT_PATH not in loop.asked

    _run(go())

"""#9124 files level 5: one whole file read by the helper arrives like one the executor fetched, end to end.

Real helper, real door, real queue, real executor, real result route and result store (see
queue_helper_pc). Every file is read both ways: the same staged row once by the helper and once by the
executor's own read, and everything the server keeps of the two must be the same.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import os
import secrets
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "_support"))

from test_9124_helper_commands import CONV, FUTURE, NODE, OWNER, RUN, make_loop  # noqa: E402,F401
from queue_helper_pc import PAST, Pc, run  # noqa: E402

from app.oracle_mesh_pc_paths import _PC_FILES_READ_ROOT_REF  # noqa: E402
from claw_connect import helper_file_whole as whole  # noqa: E402
from kagent.local_agent_meshcentral_private_reader import MeshCentralReadTooLarge  # noqa: E402
from padiem_ai_core import pc_file_op_wire as wire  # noqa: E402

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="the helper reads files on a local Windows drive")
#: What belongs to one staging or one claim and so differs between two reads of the same file.
_OWN = {"dispatch_id", "command_id", "request_id", "tool_request_ref", "tool_call_ref", "revision_ref",
        "request_fingerprint", "nonce_sha256", "claimed_until", "created_at", "expires_at"}


def _png(width, height):
    from PIL import Image

    out = io.BytesIO()
    Image.effect_noise((width, height), 90).convert("RGB").save(out, format="PNG")
    return out.getvalue()


FILES = {
    "글.md": "# 제목\r\n한글 😀\n".encode("utf-8"), "bom.txt": b"\xef\xbb\xbf" + "한글".encode("utf-8"),
    "utf16.ini": "[구역]\r\n값=1\r\n".encode("utf-16"), "cp949.txt": "한글".encode("cp949"),
    "큰 글.txt": "가나다라마바사아자차\n".encode("utf-8") * 60_000,       # eight report pieces
    "그림.png": _png(40, 30), "큰 그림.png": _png(900, 700), "문서.docx": b"PK\x03\x04" + bytes(range(256)) * 40,
    "빈 파일.txt": b"", "오류처럼.txt": b"PADIEM_PC_FILE_ERROR:not_found",
}


class ReadPort:
    """The executor's own file transfer, answered from the same disk."""

    def read_bytes(self, *, node_ref, file_path, timeout_seconds=30, max_bytes=None):
        data = Path(file_path).read_bytes()
        if max_bytes is not None and len(data) > max_bytes:
            raise MeshCentralReadTooLarge("the file is larger than the bound")
        return data


class Reader(Pc):
    #: The read of one file the deployment names (Claw's TXT read) instead of the file lane's own.
    named = False

    async def read(self, relative, *, background=False):
        """Stage one whole-file read the way the file lane does."""
        loop, tag = self.loop, secrets.token_hex(8)
        # A named file is its run's only dispatch, so each such read has a run of its own.
        run_id = "run_" + secrets.token_hex(16) if self.named else RUN
        if run_id not in loop.recorded:
            await loop.history.record_claw_run(OWNER, run_id, "test", "terminal", "Test", "running", conversation_id=CONV)
            loop.recorded.add(run_id)
        ref = RUN + ":read_file:" + tag
        row = await loop.authority.create_oracle_mesh_dispatch(
            user_id=OWNER, run_id=run_id, command_id="cmd-" + tag, tool_request_ref=ref, request_id="req-" + tag,
            revision_ref="rev-" + tag, evidence_ref=None, request_fingerprint="print-" + tag, account_ref=OWNER,
            workspace_ref="workspace", device_id=NODE, binding_ref=None, node_ref=NODE,
            path_relative=relative, expires_at=FUTURE,
            **(dict(root_ref="documents", file_path=str(self.root / relative)) if self.named else dict(
                root_ref=_PC_FILES_READ_ROOT_REF, file_path=self.folder + "/" + relative, kind="read",
                tool_call_ref=ref, read_only=True)),
            **({"background": True, "job_operation": {"op": "read", "path": relative}} if background else {}))
        return row["dispatch_id"]

    async def by_helper(self, relative, **more):
        job = await self.read(relative, **more)
        assert self.loop.helper_row(job)[0] in ("assigned", "leased")
        await self.carried(job)
        assert self.loop.helper_row(job)[1] == 1
        return job

    async def by_executor(self, relative):
        self.loop.commands.files = False
        try:
            job = await self.read(relative)
        finally:
            self.loop.commands.files = True
        assert self.loop.helper_row(job) is None
        await self.carried(job)
        return job

    async def carried(self, job):
        executor = self.loop.executor(asyncio.get_running_loop())
        executor._read_port = ReadPort()
        for _ in range(400):
            await asyncio.to_thread(executor.run_once)
            if self.loop.dispatch(job)[0] not in ("pending", "received"):
                return
            await asyncio.sleep(0.02)
        raise AssertionError("never carried: %r" % (self.loop.dispatch(job),))

    async def kept(self, job):
        """Everything the server holds about one read: the row, the stored original, the conversation line."""
        cursor = self.loop.queue_db.execute("SELECT * FROM oracle_mesh_dispatch WHERE dispatch_id=?", (job,))
        names = [column[0] for column in cursor.description]
        own_names = _OWN | {"run_id"} if self.named else _OWN
        row = {name: value for name, value in zip(names, cursor.fetchone()) if name not in own_names}
        own = dict(zip(("command", "revision"), self.loop.queue_db.execute(
            "SELECT command_id, revision_ref FROM oracle_mesh_dispatch WHERE dispatch_id=?", (job,)).fetchone()))
        from app.claw_local_task_result_projection import result_message_id

        message = result_message_id(conversation_id=CONV, command_id=own["command"], revision_ref=own["revision"])
        stored = await self.loop.chat.state.history_store.read_oracle_mesh_original(
            user_id=OWNER, dispatch_id=job, conversation_id=CONV, message_id=message)
        lines = [content.replace(own["command"], "<command>").replace(message, "<message>").replace(job, "<job>") for (content,) in self.loop.chat_db.execute(
            "SELECT content FROM messages WHERE conversation_id=? AND id LIKE ? ORDER BY sequence_number",
            (CONV, message + "%"))]
        return row, stored, lines


@pytest.fixture()
def pc(make_loop, tmp_path, monkeypatch):  # noqa: F811
    reader = Reader(make_loop, tmp_path, monkeypatch, files=True)
    for name, data in FILES.items():
        (reader.root / name).write_bytes(data)
    return reader


def test_every_kind_of_file_leaves_the_same_result_either_way(pc):
    async def go():
        async with pc.helper():
            seen = {}
            for name in (*FILES, "없음.txt"):
                mine, theirs = await pc.kept(await pc.by_helper(name)), await pc.kept(await pc.by_executor(name))
                assert mine == theirs, name
                seen[name] = mine[0]
            assert seen["그림.png"]["content_is_image"] == seen["큰 그림.png"]["content_is_image"] == 1
            assert seen["글.md"]["content_is_image"] == 0 and seen["글.md"]["state"] == "done"
            assert seen["큰 글.txt"]["result_sha256"] == hashlib.sha256(FILES["큰 글.txt"]).hexdigest()
            assert [seen[name]["state"] for name in ("문서.docx", "cp949.txt", "없음.txt")] == ["failed"] * 3
            assert seen["오류처럼.txt"]["state"] == "done"            # a file that reads like a refusal is a file
    run(go())


def test_the_read_of_a_named_file_leaves_the_same_result_either_way(pc):
    pc.named = True

    async def go():
        async with pc.helper():
            for name in ("글.md", "bom.txt", "utf16.ini", "cp949.txt", "큰 글.txt", "빈 파일.txt", "없음.txt"):
                mine, theirs = await pc.kept(await pc.by_helper(name)), await pc.kept(await pc.by_executor(name))
                assert mine == theirs and mine[0]["root_ref"] == "documents", name
    run(go())


def test_a_file_near_the_bound_goes_in_pieces_and_is_kept_whole(pc):
    data = ("가나다라마바사아자차카타파하 0123456789\n" * 340_000).encode("utf-8")
    (pc.root / "아주 큰 글.txt").write_bytes(data)

    async def go():
        async with pc.helper():
            mine = await pc.kept(await pc.by_helper("아주 큰 글.txt"))
            assert 17_000_000 < len(data) < 20_000_000 and mine[0]["result_sha256"] == hashlib.sha256(data).hexdigest()
            assert mine == await pc.kept(await pc.by_executor("아주 큰 글.txt"))
    run(go())


def test_a_background_read_and_a_file_over_the_bound(pc, monkeypatch):
    import pc_helper_file_jobs as queue_side

    async def go():
        async with pc.helper():
            row, stored, _ = await pc.kept(await pc.by_helper("글.md", background=True))
            assert row["state"] == "done" and stored[0] == FILES["글.md"]
            monkeypatch.setattr(queue_side, "_oracle_mesh_poll_max_bytes", lambda _row: 10)
            row, stored, _ = await pc.kept(await pc.by_helper("글.md"))
            assert row["state"] == "failed" and stored[0] == b"PADIEM_PC_FILE_ERROR:too_large"
    run(go())


def test_a_file_saved_while_it_is_read_is_said_and_not_handed_over(pc, monkeypatch):
    face, target = whole._face, pc.root / "글.md"

    def and_somebody_saves(status):
        seen = face(status)
        target.write_bytes(FILES["글.md"] + b"more")
        return seen

    monkeypatch.setattr(whole, "_face", and_somebody_saves)

    async def go():
        async with pc.helper():
            row, stored, _ = await pc.kept(await pc.by_helper("글.md"))
            assert row["state"] == "failed" and stored[0] == b"PADIEM_PC_FILE_ERROR:changed_during_read"
    run(go())


def test_a_file_the_member_may_not_read_is_said_and_never_read_with_other_rights(pc, monkeypatch):
    target, user = pc.root / "글.md", os.environ.get("USERNAME", "")
    who = subprocess.run(["whoami"], capture_output=True, text=True).stdout.strip()
    if subprocess.run(["icacls", str(target), "/deny", who + ":(RD)"], capture_output=True).returncode:
        pytest.skip("this account cannot deny itself a file")
    monkeypatch.setattr(ReadPort, "read_bytes", lambda *_a, **_k: pytest.fail("read again over the old way"))

    async def go():
        async with pc.helper():
            job = await pc.by_helper("글.md")
            row, stored, _ = await pc.kept(job)
            assert row["state"] == "failed" and stored[0] == b"PADIEM_PC_FILE_ERROR:access_denied"
            assert pc.loop.helper_row(job)[:2] in (("ended", 1), ("leased", 1))
    try:
        run(go())
    finally:
        subprocess.run(["icacls", str(target), "/remove:d", who], capture_output=True)
        assert user


def test_a_helper_that_never_says_the_fifth_level_leaves_the_read_to_the_executor(pc, monkeypatch):
    from claw_connect import helper_direct_jobs as helper

    monkeypatch.setattr(helper, "FILES_LEVEL", wire.LEVEL_MOVE)

    async def go():
        async with pc.helper():
            job = await pc.read("글.md")
            assert pc.loop.helper_row(job) is None
            await pc.carried(job)
            assert (await pc.kept(job))[1][0] == FILES["글.md"] and not pc.shown.is_set()
    run(go())


def test_a_read_whose_helper_went_silent_is_read_again_and_recorded_once(pc):
    async def go():
        pc.line_cut = True
        async with pc.helper():
            job = await pc.read("글.md")
            await pc.until(pc.shown.is_set, "the read")
            for table, column in (("oracle_mesh_dispatch", "claimed_until"), ("queue_helper_jobs", "lease_until")):
                pc.loop.queue_db.execute(f"UPDATE {table} SET {column}=? WHERE dispatch_id=?", (PAST, job))
            pc.line_cut = False
            await pc.carried(job)
            row, stored, lines = await pc.kept(job)
            assert row["state"] == "done" and stored[0] == FILES["글.md"] and len(lines) == 1
    run(go())


def test_switched_off_the_read_is_the_executors_and_nothing_is_assigned(make_loop, tmp_path, monkeypatch):  # noqa: F811
    off = Reader(make_loop, tmp_path, monkeypatch, files=False)

    async def go():
        async with off.helper():
            job = await off.read("글.txt")
            assert off.loop.helper_row(job) is None
            await off.carried(job)
            assert (await off.kept(job))[0]["state"] == "done"
    run(go())

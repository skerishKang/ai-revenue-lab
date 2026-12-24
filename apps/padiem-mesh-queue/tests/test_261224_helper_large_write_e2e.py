"""#9124 files level 7: a write too long for one answer, end to end, and cut off at every place it can be.

Real helper, real door, real queue, real executor, real result route (see queue_helper_pc).
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "_support"))

from test_9124_helper_commands import make_loop  # noqa: E402,F401
from queue_helper_pc import OLD, PAST, Pc, run  # noqa: E402

from app.oracle_mesh_pc_write import _pc_write_command  # noqa: E402
from app.pc_file_write_direct import led_write_command, staged_write  # noqa: E402
from claw_connect import helper_direct_jobs as helper  # noqa: E402
from claw_connect.helper_door_client import DoorAnswer  # noqa: E402
from padiem_ai_core import pc_file_op_wire as wire  # noqa: E402
from padiem_ai_core.pc_action_verification import verify_pc_action  # noqa: E402

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="the helper changes files on a local Windows drive")
BIG = "가나다라 마바사 0123456789\r\n".encode("utf-8") * 34_000            # about 1.2 million bytes


@pytest.fixture()
def pc(make_loop, tmp_path, monkeypatch):  # noqa: F811
    return Pc(make_loop, tmp_path, monkeypatch)


def written(pc, relative, content, **more):
    command = led_write_command(_pc_write_command, op="write", relative=relative,
                                content_b64=base64.b64encode(content).decode("ascii"), **more, **pc.where(relative))
    return command, {"op": "write", "path": relative, **({"mode": "append"} if more.get("append") else {}),
                     "expected_bytes": len(content), "expected_sha256": hashlib.sha256(content).hexdigest()}


def untouched(pc, tmp_path):
    """Exactly what was there before: no folder made, nothing beside the file, no backup taken."""
    kept = [path for path in (tmp_path / "backup").rglob("*") if path.is_file()] if (tmp_path / "backup").exists() else []
    return sorted(path.name for path in pc.root.rglob("*")) == ["글.txt"] and not kept and (
        pc.root / "글.txt").read_bytes() == OLD


CASES = {
    "new": ("새 큰 글.txt", {}, BIG), "over": ("글.txt", {}, BIG), "append": ("글.txt", {"append": True}, OLD + BIG),
    "new-folders": ("없던/폴더/큰 글.txt", {"allow_create_parents": True}, BIG)}


@pytest.mark.parametrize("name", sorted(CASES))
def test_a_large_write_lands_whole_and_is_verified_like_a_small_one(pc, name):
    relative, more, expected = CASES[name]

    async def go():
        async with pc.helper():
            command, approved = written(pc, relative, BIG, **more)
            assert staged_write(command)[0]["op"] == "write_large" and len(command) > wire.READ_LENGTH_MAX
            await pc.landed(await pc.stage(command, approved))
            assert (pc.root / relative).read_bytes() == expected
            account, = pc.accounts()
            verdict = verify_pc_action(operation="write", path=relative, extra={}, account=account, state="done",
                                       termination="exited", exit_code=0, expected_content=approved)
            assert verdict["status"] == "verified" and account["op"] == "write"
            if relative == "글.txt":
                assert Path(account["backup"]).read_bytes() == OLD
            else:
                assert account["backup"] is None
            if "/" in relative:
                assert account["created_dirs"] == ["없던", "없던/폴더"]
            assert not [path for path in pc.root.rglob("*") if ".padiem-write-" in path.name]
    run(go())


def test_a_missing_folder_is_still_the_same_word(pc, tmp_path):
    async def go():
        async with pc.helper():
            await pc.landed(await pc.stage(*written(pc, "없는 폴더/큰 글.txt", BIG)))
            account, = pc.accounts()
            assert (account["ok"], account["reason"]) == (False, "parent_missing") and untouched(pc, tmp_path)
    run(go())


def _third(pc, answer):
    """Everything is real up to the third ask for bytes; from there on the test answers."""
    asked = []

    def door(real, body):
        asked.append(body["offset"])
        return real() if len(asked) < 3 else answer(real)

    pc.data_door = door
    return asked


def test_a_line_that_breaks_in_the_middle_changes_nothing_and_ends_unconfirmed(pc, tmp_path):
    def gone(_real):
        raise OSError("the line is gone")

    async def go():
        asked = _third(pc, gone)
        async with pc.helper():
            job = await pc.stage(*written(pc, "글.txt", BIG))
            await pc.until(lambda: len(asked) >= 3, "the third ask")
            for table, column in (("oracle_mesh_dispatch", "claimed_until"), ("queue_helper_jobs", "lease_until")):
                pc.loop.queue_db.execute(f"UPDATE {table} SET {column}=? WHERE dispatch_id=?", (PAST, job))
            assert await pc.loop.authority.oldest_pending_oracle_mesh_dispatch() is None
            assert pc.loop.dispatch(job)[:2] == ("failed", "no_reply")
            assert untouched(pc, tmp_path)
            # The line is back, the job is over: the door has no bytes for it any more, and nothing is written.
            pc.data_door = None
            await pc.until(pc.changed.is_set, "the helper giving up")
            assert untouched(pc, tmp_path)
    run(go())


def test_a_short_break_is_ridden_out(pc):
    async def go():
        left = [2]

        def shaky(real, _body):
            if left[0]:
                left[0] -= 1
                raise OSError("a moment without a line")
            return real()

        pc.data_door = shaky
        async with pc.helper():
            await pc.landed(await pc.stage(*written(pc, "글.txt", BIG)))
            assert (pc.root / "글.txt").read_bytes() == BIG
    run(go())


@pytest.mark.parametrize("wrong", ["other-bytes", "another-place", "nothing", "refused"])
def test_bytes_that_are_not_the_ones_named_are_never_written(pc, tmp_path, wrong):
    def answer(real):
        said = real()
        body = json.loads(said.body)
        if wrong == "refused":
            return DoorAnswer(404, {}, b"{}")
        if wrong == "other-bytes":
            content = base64.b64decode(body["piece"]["content"])
            body["piece"]["content"] = base64.b64encode(content[::-1]).decode("ascii")
        else:
            body["piece"].update({"another-place": {"offset": 0}, "nothing": {"content": ""}}[wrong])
        return DoorAnswer(said.status, said.headers, json.dumps(body).encode("utf-8"))

    async def go():
        _third(pc, answer)
        async with pc.helper():
            command, approved = written(pc, "글.txt", BIG)
            await pc.landed(await pc.stage(command, approved))
            account, = pc.accounts()
            assert (account["ok"], account["op"], account["reason"], account["backup"]) == (False, "write", "failed", None)
            verdict = verify_pc_action(operation="write", path="글.txt", extra={}, account=account, state="done",
                                       termination="exited", exit_code=0, expected_content=approved)
            assert verdict["status"] == "failed" and untouched(pc, tmp_path)
    run(go())


def test_a_stop_before_the_last_piece_is_a_stop(pc, tmp_path, monkeypatch):
    async def go():
        async with pc.helper():
            job = None

            def stop(real):
                pc.loop.queue_db.execute(
                    "UPDATE oracle_mesh_dispatch SET termination='cancelled' WHERE dispatch_id=?", (job,))
                return real()

            asked = _third(pc, stop)
            job = await pc.stage(*written(pc, "글.txt", BIG))
            await pc.until(lambda: len(asked) >= 3, "the third ask")
            await pc.until(pc.changed.is_set, "the end of the run")
            assert untouched(pc, tmp_path)
    run(go())


def test_only_the_holding_attempt_gets_the_bytes(pc):
    async def go():
        async with pc.helper():
            seen = {}

            def door(real, body):
                seen.update(body)
                return real()

            pc.data_door = door
            job = await pc.stage(*written(pc, "글.txt", BIG))
            await pc.landed(job)
            jobs = pc.loop.queue.state.pc_helper_job_store
            link, = pc.loop.queue_db.execute("SELECT link_id FROM queue_helper_jobs").fetchone()

            async def verified(**_asked):
                return {"outcome": "verified", "link_id": link}

            jobs.door.device_keys.authorize_take = verified
            ask = dict(node=seen["node"], body_sha256="a" * 64, device_proof={"source_sha256": "b" * 64}, dispatch_id=job)
            for attempt, offset in ((1, 0), (2, 0), (1, 10**9), (0, 0), (1, -1), (True, 0)):       # the job is over
                assert (await jobs.read_pc_helper_job_data(**ask, attempt=attempt, offset=offset))["outcome"] == "unknown"
    run(go())


def test_a_helper_of_the_level_before_leaves_it_to_the_old_way(pc, monkeypatch):
    monkeypatch.setattr(helper, "FILES_LEVEL", wire.LEVEL_CONTENT)

    async def go():
        async with pc.helper():
            command, approved = written(pc, "글.txt", BIG)
            job = await pc.loop.stage(text=command, user_mode=False, background=True, operation=approved, tool_ref="step-1")
            assert pc.loop.helper_row(job) is None
            assert (await pc.loop.authority.oldest_pending_oracle_mesh_dispatch())["dispatch_id"] == job
    run(go())


def test_the_command_itself_is_the_one_it_always_was(pc, monkeypatch):
    led = written(pc, "글.txt", BIG)[0]
    small = written(pc, "글.txt", b"x")[0]
    assert staged_write(small)[0]["op"] == "write"
    monkeypatch.delenv(wire.WRITE_SWITCH_ENV)
    plain = written(pc, "글.txt", BIG)[0]
    assert not plain.startswith(wire.HEADER_OPEN) and led.endswith(plain)


def test_a_write_the_header_would_push_over_the_row_stays_the_command_it_was(pc):
    from app.history_mesh_original import MAX_MESH_ROW_BYTES

    sizes = {}
    for raw in range(1_440_000, 1_500_000, 6_000):
        command = written(pc, "글.txt", b"x" * raw)[0]
        sizes[raw] = (command.startswith(wire.HEADER_OPEN), len(command))
    led = [size for with_header, size in sizes.values() if with_header]
    assert led and max(led) < MAX_MESH_ROW_BYTES and not sizes[1_494_000][0]

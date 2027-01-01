"""#9124 files level 8: an edit too long for one answer, and a write with no room for a header, end to end.

Real helper, real door, real queue, real executor, real result route (see queue_helper_pc).
"""
from __future__ import annotations

import base64
import hashlib
import json
import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "_support"))

from test_9124_helper_commands import make_loop  # noqa: E402,F401
from queue_helper_pc import OLD, PAST, Pc, run  # noqa: E402

from app.oracle_mesh_pc_write import _pc_write_command  # noqa: E402
from app.pc_file_write_direct import _LED_ROOM, led_write_command, staged_write  # noqa: E402
from claw_connect import helper_direct_jobs as helper  # noqa: E402
from claw_connect.helper_door_client import DoorAnswer  # noqa: E402
from padiem_ai_core import pc_file_op_wire as wire  # noqa: E402
from padiem_ai_core.pc_action_verification import verify_pc_action  # noqa: E402

windows = pytest.mark.skipif(sys.platform != "win32", reason="the helper changes files on a local Windows drive")
LONG = "가나다라 마바사 0123456789\n" * 24_000                             # about 840,000 bytes
MARK = "여기를 바꾼다"


def _b64(text):
    return base64.b64encode(text.encode("utf-8") if isinstance(text, str) else text).decode("ascii")


@pytest.fixture()
def pc(make_loop, tmp_path, monkeypatch):  # noqa: F811
    made = Pc(make_loop, tmp_path, monkeypatch)
    (made.root / "글.txt").write_bytes(("앞\n" + MARK + "\n가운데\n" + MARK + " 둘\n").encode("utf-8"))
    return made


def edited(pc, old, new, relative="글.txt", **more):
    command = led_write_command(_pc_write_command, op="edit", relative=relative, old_text_b64=_b64(old),
                                new_text_b64=_b64(new), **more, **pc.where(relative))
    return command, {"op": "edit", "path": relative, "edit": True}


def near_the_bound(pc, relative="글.txt", **more):
    """A write whose own command still fits a row, and would not with a header in front."""
    content = b"x" * 1_490_000
    command = led_write_command(_pc_write_command, op="write", relative=relative, content_b64=_b64(content), **more,
                                **pc.where(relative))
    assert not command.startswith(wire.HEADER_OPEN) and _LED_ROOM < len(command)
    return content, command, {"op": "write", "path": relative, **({"mode": "append"} if more.get("append") else {}),
                              "expected_bytes": len(content), "expected_sha256": hashlib.sha256(content).hexdigest()}


CASES = {
    "one-place": (MARK + "\n가운데", LONG, {}, None),
    "every-place": (MARK, LONG, {"replace_all": True}, None),
    "not-there": ("없는 글" + LONG, "x", {}, "edit_not_found"),
    "several-places": (MARK, LONG, {}, "edit_not_unique"),
}


@windows
@pytest.mark.parametrize("name", sorted(CASES))
def test_a_large_edit_lands_like_a_small_one(pc, tmp_path, name):
    old, new, more, refusal = CASES[name]

    async def go():
        async with pc.helper():
            before = (pc.root / "글.txt").read_bytes()
            command, approved = edited(pc, old, new, **more)
            assert staged_write(command)[0]["op"] == "edit_large" and len(command) > wire.READ_LENGTH_MAX
            await pc.landed(await pc.stage(command, approved))
            account, = pc.accounts()
            assert (account["op"], account["reason"], account["ok"]) == ("edit", refusal, refusal is None)
            after = (pc.root / "글.txt").read_bytes()
            if refusal is None:
                assert after == before.decode("utf-8").replace(old, new).encode("utf-8")
                assert Path(account["backup"]).read_bytes() == before
                assert account["replacement_count"] == (2 if more else 1)
                verdict = verify_pc_action(operation="edit", path="글.txt", extra={}, account=account, state="done",
                                           termination="exited", exit_code=0)
                assert verdict["status"] == "verified"
            else:
                assert after == before and account["backup"] is None
            assert [path.name for path in pc.root.iterdir()] == ["글.txt"]
    run(go())


def _cut_at_the_second_ask(pc, answer):
    asked = []

    def door(real, body):
        asked.append(body["offset"])
        return real() if len(asked) < 2 else answer(real)

    pc.data_door = door
    return asked


@windows
@pytest.mark.parametrize("work", ["edit", "write"])
def test_a_line_that_breaks_in_the_middle_leaves_the_file_as_it_was(pc, tmp_path, work):
    def gone(_real):
        raise OSError("the line is gone")

    async def go():
        before = (pc.root / "글.txt").read_bytes()
        asked = _cut_at_the_second_ask(pc, gone)
        async with pc.helper():
            job = await pc_stage(pc, work)
            await pc.until(lambda: len(asked) >= 2, "the second ask")
            for table, column in (("oracle_mesh_dispatch", "claimed_until"), ("queue_helper_jobs", "lease_until")):
                pc.loop.queue_db.execute(f"UPDATE {table} SET {column}=? WHERE dispatch_id=?", (PAST, job))
            assert await pc.loop.authority.oldest_pending_oracle_mesh_dispatch() is None
            assert pc.loop.dispatch(job)[:2] == ("failed", "no_reply")
            pc.data_door = None
            await pc.until(pc.changed.is_set, "the helper giving up")
            assert (pc.root / "글.txt").read_bytes() == before and not (tmp_path / "backup").exists()
            assert [path.name for path in pc.root.iterdir()] == ["글.txt"]
    run(go())


async def pc_stage(pc, work):
    if work == "edit":
        return await pc.stage(*edited(pc, MARK + "\n가운데", LONG))
    _content, command, approved = near_the_bound(pc)
    job = await pc.loop.stage(text=command, user_mode=False, background=True, operation=approved, tool_ref="step-near")
    assert pc.loop.helper_row(job)[0] in ("assigned", "leased")
    return job


@windows
@pytest.mark.parametrize("wrong", ["swapped-texts", "refused", "stopped"])
def test_texts_that_are_not_the_ones_named_and_a_stop_change_nothing(pc, tmp_path, wrong):
    async def go():
        before, job = (pc.root / "글.txt").read_bytes(), None

        def answer(real):
            if wrong == "refused":
                return DoorAnswer(404, {}, b"{}")
            if wrong == "stopped":
                pc.loop.queue_db.execute(
                    "UPDATE oracle_mesh_dispatch SET termination='cancelled' WHERE dispatch_id=?", (job,))
                return real()
            said = real()
            body = json.loads(said.body)
            content = base64.b64decode(body["piece"]["content"])
            body["piece"]["content"] = base64.b64encode(content[1:] + content[:1]).decode("ascii")
            return DoorAnswer(said.status, said.headers, json.dumps(body).encode("utf-8"))

        _cut_at_the_second_ask(pc, answer)
        async with pc.helper():
            job = await pc.stage(*edited(pc, MARK + "\n가운데", LONG))
            if wrong == "stopped":
                await pc.until(pc.changed.is_set, "the end of the run")
            else:
                await pc.landed(job)
                account, = pc.accounts()
                assert (account["ok"], account["op"], account["reason"]) == (False, "edit", "failed")
            assert (pc.root / "글.txt").read_bytes() == before and not (tmp_path / "backup").exists()
    run(go())


@windows
@pytest.mark.parametrize("append", [False, True])
def test_a_write_with_no_room_for_a_header_goes_to_the_helper_as_it_is(pc, append):
    async def go():
        async with pc.helper():
            before = (pc.root / "글.txt").read_bytes()
            content, command, approved = near_the_bound(pc, append=append)
            job = await pc.loop.stage(text=command, user_mode=False, background=True, operation=approved, tool_ref="step-1")
            assert pc.loop.helper_row(job)[0] in ("assigned", "leased")
            await pc.landed(job)
            assert (pc.root / "글.txt").read_bytes() == (before if append else b"") + content
            account, = pc.accounts()
            assert account["ok"] is True and Path(account["backup"]).read_bytes() == before
    run(go())


@windows
@pytest.mark.parametrize("level,work", [(7, "edit"), (6, "write")])
def test_a_helper_of_a_level_below_leaves_it_to_the_old_way(pc, monkeypatch, level, work):
    monkeypatch.setattr(helper, "FILES_LEVEL", level)

    async def go():
        async with pc.helper():
            command, approved = edited(pc, MARK, LONG) if work == "edit" else near_the_bound(pc)[1:]
            job = await pc.loop.stage(text=command, user_mode=False, background=True, operation=approved, tool_ref="step-1")
            assert pc.loop.helper_row(job) is None
            assert (await pc.loop.authority.oldest_pending_oracle_mesh_dispatch())["dispatch_id"] == job
    run(go())


class Where:
    """A folder that is only named; nothing is read or written there."""

    @staticmethod
    def where(relative):
        return dict(root="D:/문서", target="D:/문서/" + relative,
                    backup_dir="D:\\.padiem-backup\\" + date.today().isoformat())


@pytest.mark.parametrize("relative", ["글.txt", "it's/a [b].txt", "plain.txt"])
@pytest.mark.parametrize("more", [{}, {"append": True}, {"allow_create_parents": True}])
def test_an_unled_command_is_read_back_only_when_it_is_the_builders_own(monkeypatch, relative, more):
    monkeypatch.setenv(wire.WRITE_SWITCH_ENV, "on")
    content, command, _ = near_the_bound(Where, relative, **more)
    operation, data = staged_write(command)
    assert (operation["op"], operation["root"], operation["relative"]) == ("write_large", "D:/문서", relative)
    assert operation["append"] is more.get("append", False) and base64.b64decode(data["content"]) == content
    for other in (command + " ", command.replace("$ok = $false", "$ok = $true", 1), "x" + command,
                  command.replace("'write'", "'erase'", 1), command.replace("$guardHit = $null;", "", 1)):
        assert len(other) > _LED_ROOM - 100 and staged_write(other) is None


def test_a_share_and_a_short_command_without_a_header_are_never_read_back(monkeypatch):
    monkeypatch.setenv(wire.WRITE_SWITCH_ENV, "on")
    share = dict(root="//server/share", target="//server/share/a.txt",
                 backup_dir="D:\\x\\" + date.today().isoformat())
    long = _pc_write_command(op="write", relative="a.txt", content_b64=_b64(b"x" * 1_490_000), **share)
    assert len(long) > _LED_ROOM and staged_write(long) is None
    small = _pc_write_command(op="write", relative="a.txt", content_b64=_b64(b"x"), **Where.where("a.txt"))
    assert staged_write(small) is None and OLD


def test_an_edit_near_the_bound_is_read_back_too(monkeypatch):
    monkeypatch.setenv(wire.WRITE_SWITCH_ENV, "on")
    for every in (False, True):
        command, _ = edited(Where, "찾을 글", "y" * 1_489_000, replace_all=every)
        assert not command.startswith(wire.HEADER_OPEN)
        operation, data = staged_write(command)
        assert (operation["op"], operation["replace_all"]) == ("edit_large", every)
        assert base64.b64decode(data["old"]).decode("utf-8") == "찾을 글"

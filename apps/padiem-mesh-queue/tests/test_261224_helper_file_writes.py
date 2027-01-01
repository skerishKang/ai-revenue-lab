"""#9124 files level 3: which staged changes the queue hands to a helper, and that one is made at most once.

The real queue app on a real SQLite file, as in the file-reads tests. Every command here is the one
this server's own builder makes, with the switch on. Nothing reaches a server or a PC.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import secrets
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

QUEUE = Path(__file__).resolve().parents[1]
for _path in (QUEUE, QUEUE.with_name("padiem-chat"), QUEUE.parents[1] / "packages" / "padiem-ai-core",
              Path(__file__).resolve().parent / "_support"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from queue_helper_file_rig import FOLDER, OTHER, Rig, run  # noqa: E402

from app.oracle_mesh_pc_write import _pc_backup_dir, _pc_write_command  # noqa: E402
from app.pc_file_write_direct import led_attachment_chunk, led_attachment_commit, led_write_command  # noqa: E402
from padiem_ai_core import pc_file_op_wire as wire  # noqa: E402
from pc_helper_file_jobs import file_read_job, file_write_job  # noqa: E402

TEXT = "가나다\r\n".encode("utf-8")
BACKUP_DAY = date.today().isoformat()


def _b64(raw):
    return base64.b64encode(raw).decode("ascii")


def parts(op="write", relative="하위/글.txt", root=FOLDER, **more):
    value = {"op": op, "root": root, "target": root + "/" + relative, "relative": relative,
             "backup_dir": _pc_backup_dir(root, BACKUP_DAY)}
    if op == "write":
        value.update(content_b64=_b64(TEXT), append=False, allow_create_parents=False)
    if op == "edit":
        value.update(old_text_b64=_b64(b"a"), new_text_b64=_b64(b"b"), replace_all=False)
    if op == "move":
        value.update(destination=root + "/옮긴 글.txt")
    return {**value, **more}


@pytest.fixture(autouse=True)
def switch(monkeypatch):
    monkeypatch.setenv(wire.WRITE_SWITCH_ENV, "on")


def led(**given):
    command = led_write_command(_pc_write_command, **parts(**given))
    assert command.startswith(wire.HEADER_OPEN)
    return command


def record(op="write", path="하위/글.txt", raw=TEXT, **more):
    value = {"op": op, "path": path}
    if op == "write":
        value.update(expected_bytes=len(raw), expected_sha256=hashlib.sha256(raw).hexdigest())
    if op == "edit":
        value["edit"] = True
    if op == "move":
        value["destination"] = "옮긴 글.txt"
    return {**value, **more}


def attachment(raw=TEXT, *, last=False):
    where = dict(root=FOLDER, target=FOLDER + "/첨부.bin", token="0123456789abcdef",
                 backup_dir=_pc_backup_dir(FOLDER, BACKUP_DAY))
    if not last:
        return led_attachment_chunk(offset=0, chunk_b64=_b64(raw), **where)
    return led_attachment_commit(relative="첨부.bin", expected_bytes=len(raw),
                                 expected_sha256=hashlib.sha256(raw).hexdigest(), **where)


def ready(tmp_path, *, level=4, **switches):
    rig = Rig(tmp_path, **{"writes": True, **switches})
    link = rig.link()
    rig.asked(link, files=level)
    return rig


# -- handed over --------------------------------------------------------------------------------------
@pytest.mark.parametrize("op", [*wire.WRITE_OPS, "move", "delete"])
@pytest.mark.parametrize("files", [True, False], ids=["reads-on", "reads-off"])
def test_a_change_goes_to_a_present_helper_of_its_level_with_its_bytes_and_no_command_text(tmp_path, op, files):
    async def go():
        rig = ready(tmp_path, files=files)
        dispatch_id = await rig.stage(led(op=op), read_only=False, operation=record(op))
        assert rig.helper_row(dispatch_id) == ("assigned", 0)
        assert not await rig.executor_can_claim(dispatch_id)
        job = (await rig.take(level=4))["job"]
        assert job["dispatch_id"] == dispatch_id and job["command_text"] is None and job["read_only"] is False
        assert job["file_op"]["op"] == op and job["file_op"]["root"] == FOLDER
        assert wire.checked_file_data(job["file_op"], job["file_data"]) is not None
        assert "browser_op" not in job
        assert rig.helper_row(dispatch_id) == ("leased", 1)
    run(go())


@pytest.mark.parametrize("last", [False, True], ids=["a-piece", "the-last-step"])
def test_a_chat_attachment_step_goes_to_the_helper_like_any_change(tmp_path, last):
    async def go():
        rig = ready(tmp_path)
        approved = {"op": "write", "mode": "attachment", "attachment_id": "att_1", "path": "첨부.bin",
                    "expected_bytes": len(TEXT), "expected_sha256": hashlib.sha256(TEXT).hexdigest(),
                    "chat_save": {"name": "첨부.bin", "target_path": FOLDER + "/첨부.bin"}}
        dispatch_id = await rig.stage(attachment(last=last), read_only=False, operation=approved if last else None)
        assert rig.helper_row(dispatch_id) == ("assigned", 0)
        job = (await rig.take(level=4))["job"]
        assert job["file_op"]["op"] == ("attachment_commit" if last else "attachment_chunk")
        assert set(job["file_data"]) == (set() if last else {"content"})
    run(go())


@pytest.mark.parametrize("op", ["move", "delete"])
def test_a_level_three_helper_is_never_given_a_level_four_change(tmp_path, op):
    async def go():
        rig = ready(tmp_path, level=3)
        dispatch_id = await rig.stage(led(op=op), read_only=False)
        assert rig.helper_row(dispatch_id) is None and await rig.executor_can_claim(dispatch_id)
        waiting = await rig.stage(led(), read_only=False)
        assert rig.helper_row(waiting) == ("assigned", 0)           # and it still gets the third level's
    run(go())


# -- made at most once ------------------------------------------------------------------------------------
def test_a_taken_change_whose_answer_stopped_ends_as_no_reply_and_is_offered_to_nobody(tmp_path):
    async def go():
        rig = ready(tmp_path)
        dispatch_id = await rig.stage(led(), read_only=False)
        assert (await rig.take(level=4))["job"]["attempt"] == 1
        # The lease runs out with no report: the same moment for the claim and the helper's row.
        past = (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat().replace("+00:00", "Z")
        rig.db.execute("UPDATE oracle_mesh_dispatch SET claimed_until=? WHERE dispatch_id=?", (past, dispatch_id))
        rig.db.execute("UPDATE queue_helper_jobs SET lease_until=? WHERE dispatch_id=?", (past, dispatch_id))
        assert not await rig.executor_can_claim(dispatch_id)
        assert (await rig.take(level=4))["outcome"] == "empty"
        row = rig.db.execute("SELECT state, termination FROM oracle_mesh_dispatch WHERE dispatch_id=?",
                             (dispatch_id,)).fetchone()
        assert tuple(row) == ("failed", "no_reply")
        assert rig.helper_row(dispatch_id) == ("ended", 1)
        assert not await rig.history.claim_oracle_mesh_dispatch(
            dispatch_id=dispatch_id, nonce_sha256=hashlib.sha256(b"executor").hexdigest())
    run(go())


def test_two_takes_and_a_second_assignment_give_a_change_to_one_helper_once(tmp_path):
    async def go():
        rig = ready(tmp_path)
        dispatch_id = await rig.stage(led(), read_only=False)
        answers = [await rig.take(level=4) for _ in range(3)]
        assert [answer["outcome"] for answer in answers] == ["taken", "empty", "empty"]
        again = await rig.jobs.assign_file_job(dispatch_id=dispatch_id, roots=[FOLDER], write=True)
        assert again == {"outcome": "unknown"} and rig.helper_row(dispatch_id) == ("leased", 1)
    run(go())


def test_changes_on_one_pc_are_taken_one_at_a_time_in_their_order(tmp_path):
    async def go():
        rig = ready(tmp_path)
        first = await rig.stage(led(), read_only=False)
        second = await rig.stage(led(relative="하위/둘.txt"), read_only=False)
        assert (await rig.take(level=4))["job"]["dispatch_id"] == first
        assert (await rig.take(level=4))["outcome"] == "empty"
        assert rig.helper_row(second) == ("assigned", 0)
    run(go())


@pytest.mark.parametrize("level", [0, 1, 2])
def test_a_change_nobody_took_goes_back_untouched_when_the_helper_stops_saying_it_makes_them(tmp_path, level):
    async def go():
        rig = ready(tmp_path)
        command = led()
        dispatch_id = await rig.stage(command, read_only=False)
        assert (await rig.take(files=level > 0, level=max(level, 1)))["outcome"] == "empty"
        assert rig.helper_row(dispatch_id) == ("ended", 0)
        waiting = await rig.history.oldest_pending_oracle_mesh_dispatch()
        assert waiting["command_text"] == command
        assert await rig.executor_can_claim(dispatch_id)
    run(go())


def test_a_waiting_browser_rule_does_not_hand_a_waiting_change_back(tmp_path):
    async def go():
        rig = ready(tmp_path, browser=True)
        dispatch_id = await rig.stage(led(), read_only=False)
        await rig.jobs.sweep()
        assert rig.helper_row(dispatch_id) == ("assigned", 0)
    run(go())


# -- why a change stayed on the old path -----------------------------------------------------------------
@pytest.mark.parametrize("setup,link,asked,reason", [
    ({"writes": False}, {}, 3, "file_writes_switch_off"), ({}, {}, 2, "helper_does_not_run_this"),
    ({}, {}, None, "helper_not_asking"), ({}, {"paused": True}, 3, "link_paused"),
    ({}, {"roots": ("E:/사진",)}, 3, "assignment_refused")])
def test_a_change_that_stays_leaves_one_line_with_its_reason_and_nothing_else(tmp_path, capsys, setup, link, asked, reason):
    async def go():
        rig = Rig(tmp_path, **{"writes": True, **setup})
        link_id = rig.link(**link)
        if asked is not None:
            rig.asked(link_id, files=asked)
        capsys.readouterr()
        dispatch_id = await rig.stage(led(), read_only=False)
        said = [line for line in capsys.readouterr().out.splitlines() if "pc_helper_offer" in line]
        assert said == ["pc_helper_offer result=old_path kind=file_write reason=" + reason]
        assert rig.helper_row(dispatch_id) is None
    run(go())


def test_a_pc_without_the_managed_mark_is_given_changes_too(tmp_path, capsys):
    async def go():
        rig = Rig(tmp_path, writes=True)
        rig.asked(rig.link(managed=False), files=3)
        assert rig.helper_row(await rig.stage(led(), read_only=False)) == ("assigned", 0)
        assert "pc_helper_offer" not in capsys.readouterr().out
    run(go())


# -- not handed over: the executor makes it exactly as before ---------------------------------------------------
def _altered(find, put):
    def change(command):
        assert find in command
        return command.replace(find, put, 1)
    return change


CASES = {
    "old-helper-level-two": ({}, {}, {"level": 2}),
    "old-helper-level-one": ({}, {}, {"level": 1}),
    "helper-says-nothing": ({}, {}, {"level": 0}),
    "writes-switch-off": ({}, {}, {"writes": False}),
    "commands-off": ({}, {}, {"commands": False}),
    "no-stop-read": ({}, {}, {"cancel_poll": False}),
    "read-only-row": ({}, {"read_only": True}, {}),
    "user-mode-row": ({}, {"user_mode": True}, {}),
    "another-account": ({}, {"owner": OTHER}, {}),
    "folder-not-approved": ({"root": "D:/비밀"}, {}, {}),
    "approved-parent-only": ({"root": "D:", "relative": "문서/글.txt"}, {}, {}),
    "other-content-approved": ({}, {"operation": record(raw="다른 글".encode("utf-8"))}, {}),
    "append-not-approved": ({"append": True}, {"operation": record()}, {}),
    "an-attachment-approved-not-this": ({}, {"operation": {**record(), "mode": "attachment", "attachment_id": "a"}}, {}),
    "other-operation-approved": ({}, {"operation": record("mkdir")}, {}),
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_a_change_the_queue_does_not_hand_over_stays_with_the_executor(tmp_path, name):
    async def go():
        given, staged, setup = CASES[name]
        rig = ready(tmp_path, **setup)
        dispatch_id = await rig.stage(led(**given), **{"read_only": False, **staged})
        assert rig.helper_row(dispatch_id) is None
        assert await rig.executor_can_claim(dispatch_id)
    run(go())


ALTERED = {
    "one-character-of-the-content": _altered(_b64(TEXT), _b64("가나라\r\n".encode("utf-8"))),
    "another-target": _altered("$op = 'write'; $target = ", "$op = 'write'; $target = 'D:/밖.txt'; $x = "),
    "one-more-statement": lambda command: command + "; Remove-Item D:/x",
    "a-space-before-the-header": lambda command: " " + command,
    "backup-somewhere-else": _altered(".padiem-backup", ".padiem-other"),
    "no-backup-rule": _altered("backup_failed", "backup_failee"),
}


@pytest.mark.parametrize("name", sorted(ALTERED))
def test_a_command_that_is_not_byte_for_byte_the_servers_own_is_never_handed_over(tmp_path, name):
    async def go():
        rig = ready(tmp_path)
        dispatch_id = await rig.stage(ALTERED[name](led()), read_only=False)
        assert rig.helper_row(dispatch_id) is None
    run(go())


def test_a_change_is_never_read_as_a_read_nor_a_read_as_a_change():
    listing = wire.file_op_header({"v": 1, "op": "list", "root": FOLDER, "relative": "", "offset": 0, "page_size": 5})
    for read_only in (True, False):
        assert file_read_job({"kind": "command", "read_only": read_only, "command_text": led()}, None) is None
        assert file_write_job({"kind": "command", "read_only": read_only, "command_text": listing + "x"}, None) is None

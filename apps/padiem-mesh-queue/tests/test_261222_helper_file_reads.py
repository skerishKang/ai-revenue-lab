"""#9124 files: which staged reads the queue hands to a helper, and that nothing else is.

The real queue app on a real SQLite file (stores, the jobs door's own take, the executor's own
poll and claim). Only the signed key check is replaced: the take is asked for a link that is
already verified, which is the part this change does not touch. Nothing reaches a server or a PC.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import secrets
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

QUEUE = Path(__file__).resolve().parents[1]
for _path in (QUEUE, QUEUE.with_name("padiem-chat"), QUEUE.parents[1] / "packages" / "padiem-ai-core"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from schema import open_queue  # noqa: E402
from service import create_app  # noqa: E402

from padiem_ai_core import pc_file_op_wire as wire  # noqa: E402
from pc_helper_file_jobs import file_read_job  # noqa: E402

OWNER, OTHER = "usr_" + "1" * 32, "usr_" + "4" * 32
NODE = "node//helper-direct-alpha"
STAMP, FUTURE = "2026-01-01T00:00:00Z", "2099-01-01T00:00:00Z"
FOLDER = "D:/문서"
LIST_OP = {"v": 1, "op": "list", "root": FOLDER, "relative": "하위", "offset": 0, "page_size": 50}
READ_OP = {"v": 1, "op": "read_chunk", "root": FOLDER, "relative": "하위/가나다.txt", "offset": 0, "length": 100}
LEGACY = "$folder='x';Get-ChildItem -LiteralPath $folder"
#: The job metadata the file lane records for each of the two reads.
JOB_OP = {"list": {"op": "list", "path": "하위"},
          "read_chunk": {"op": "read_chunk", "path": "하위/가나다.txt", "selectors": {"offset": 0, "length": 100}}}


def led(operation, rest=LEGACY):
    return wire.file_op_header(operation) + rest


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=60))


class Rig:
    def __init__(self, tmp_path, *, files=True, commands=True, cancel_poll=True, browser=False):
        self.db = open_queue(str(tmp_path / "queue.sqlite3"))[0]
        self.app = create_app(
            connection=self.db, legacy_map_lane=False, channel_secret=secrets.token_hex(32),
            service_secret=secrets.token_hex(32), pc_device_keys=True, pc_helper_door=True,
            pc_helper_jobs=True, helper_report=True, pc_helper_commands=commands,
            cancel_poll=cancel_poll, pc_helper_browser=browser, pc_helper_files=files,
            public_base_url="https://chat.invalid", background_jobs_directory=str(tmp_path / "jobs"),
            output_directory=str(tmp_path / "outputs"))
        state = self.app.state
        self.history, self.jobs, self.commands = (
            state.history_store, state.pc_helper_job_store, state.pc_helper_command_store)
        self.now = datetime.now(timezone.utc).replace(microsecond=0)
        self.jobs.door._now = lambda: self.now
        self.verified = {}

        async def authorize(*, node, body_sha256, device_proof):
            return {"outcome": "verified", "link_id": self.verified[node]}

        self.jobs.door.device_keys.authorize_take = authorize

    def link(self, *, owner=OWNER, node=NODE, roots=(FOLDER,), managed=True, state="active",
             paused=False, keys=True, disabled=0, root_state="active"):
        link_id = "pclink_" + secrets.token_hex(16)
        rows = [{"root_ref": "r%d" % index, "label": "문서%d" % index, "path": path, "state": root_state,
                 "approved_at": STAMP, "revoked_at": None} for index, path in enumerate(roots)]
        self.db.execute(
            "INSERT INTO pc_device_links(link_id,user_id,mesh_node_id,label,state,roots_json,created_at,"
            "updated_at,paused_at,managed_at,device_keys_disabled) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (link_id, owner, node, "사무실 PC", state, json.dumps(rows, ensure_ascii=False), STAMP, STAMP,
             STAMP if paused else None, STAMP if managed else None, disabled))
        if keys:
            self.db.execute("INSERT INTO pc_device_keys(link_id,current_sha256,paired_at) VALUES (?,?,?)",
                            (link_id, hashlib.sha256(link_id.encode()).hexdigest(), STAMP))
        self.verified[node] = link_id
        return link_id

    def asked(self, link_id, *, files=True, browser=False):
        self.jobs._note_asked(link_id, int(self.now.timestamp()), browser=browser, files=files)

    async def stage(self, command, *, owner=OWNER, node=NODE, read_only=True, user_mode=False,
                    background=False, operation=None):
        tag = secrets.token_hex(8)
        row = await self.history.create_oracle_mesh_dispatch(
            user_id=owner, run_id="run_" + secrets.token_hex(16), command_id="cmd-" + tag, request_id="request-" + tag,
            tool_request_ref="tool-" + tag, revision_ref="revision-1", evidence_ref=None,
            request_fingerprint="fixture-" + tag, account_ref=owner, workspace_ref="workspace",
            device_id=node, binding_ref=None, node_ref=node, root_ref="mesh_terminal",
            path_relative="command", file_path="command", expires_at=FUTURE, kind="command",
            command_text=command, user_mode=user_mode, read_only=read_only, background=background,
            job_operation=operation)
        return row["dispatch_id"]

    def helper_row(self, dispatch_id):
        row = self.db.execute("SELECT state, attempt FROM queue_helper_jobs WHERE dispatch_id=?",
                              (dispatch_id,)).fetchone()
        return None if row is None else tuple(row)

    async def take(self, *, files=True, cancel=True, node=NODE):
        answer = await self.jobs.take_pc_helper_job(
            node=node, body_sha256="a" * 64, device_proof={"source_sha256": "b" * 64},
            cancel_opt_in=cancel, files_opt_in=files)
        return answer

    async def executor_can_claim(self, dispatch_id) -> bool:
        waiting = await self.history.oldest_pending_oracle_mesh_dispatch()
        if waiting is None or waiting["dispatch_id"] != dispatch_id:
            return False
        return await self.history.claim_oracle_mesh_dispatch(
            dispatch_id=dispatch_id, nonce_sha256=hashlib.sha256(b"executor").hexdigest())


@pytest.fixture()
def rig(tmp_path):
    return Rig(tmp_path)


# -- handed over -----------------------------------------------------------------------------
@pytest.mark.parametrize("operation", [LIST_OP, READ_OP], ids=["list", "read_chunk"])
def test_a_header_led_read_goes_to_a_present_files_helper_and_is_taken_with_its_operation(rig, operation):
    async def run():
        link = rig.link()
        rig.asked(link)
        dispatch_id = await rig.stage(led(operation), operation=JOB_OP[operation["op"]])
        assert rig.helper_row(dispatch_id) == ("assigned", 0)
        # One owner: the executor can neither see it nor claim it while it is the helper's.
        assert await rig.history.oldest_pending_oracle_mesh_dispatch() is None
        assert not await rig.history.claim_oracle_mesh_dispatch(
            dispatch_id=dispatch_id, nonce_sha256=hashlib.sha256(b"executor").hexdigest())
        answer = await rig.take()
        job = answer["job"]
        assert answer["outcome"] == "taken"
        assert job["dispatch_id"] == dispatch_id and job["attempt"] == 1
        assert job["file_op"] == operation and job["read_only"] is True and job["kind"] == "command"
        assert job["command_text"] == led(operation)
        assert "browser_op" not in job
        assert rig.helper_row(dispatch_id) == ("leased", 1)
    _run(run())


def test_the_same_folder_in_another_spelling_is_still_that_approved_folder(rig):
    async def run():
        rig.asked(rig.link(roots=("D:\\문서",)))
        dispatch_id = await rig.stage(led({**LIST_OP, "root": "d:/문서"}))
        assert rig.helper_row(dispatch_id) == ("assigned", 0)
    _run(run())


def test_a_background_read_is_handed_over_like_a_foreground_one(rig):
    async def run():
        rig.asked(rig.link())
        dispatch_id = await rig.stage(led(LIST_OP), background=True, operation={"op": "list", "path": "하위"})
        assert rig.helper_row(dispatch_id) == ("assigned", 0)
    _run(run())


# -- not handed over: the executor reads it exactly as before ---------------------------------------
#: name -> (what is staged, what is wrong with the link or the helper). Each is a read the queue
#: must leave to the executor.
CASES = {
    "plain-read": (dict(command=LEGACY), {}),
    "header-tampered": (dict(command=led(LIST_OP).replace("A", "B", 1)), {}),
    "header-not-first": (dict(command=" " + led(LIST_OP)), {}),
    "operation-differs-from-the-job": (dict(command=led(LIST_OP), operation=JOB_OP["read_chunk"]), {}),
    "a-write": (dict(command=led(LIST_OP), read_only=False), {}),
    "a-user-mode-command": (dict(command=led(LIST_OP), user_mode=True), {}),
    "another-accounts-command": (dict(command=led(LIST_OP), owner=OTHER), {}),
    "folder-not-approved": (dict(command=led({**LIST_OP, "root": "D:/비밀"})), {}),
    "folder-is-an-approved-parent": (dict(command=led({**LIST_OP, "root": "D:"})), {}),
    "helper-never-asked": (dict(command=led(LIST_OP)), {"asked": False}),
    "helper-does-not-run-file-reads": (dict(command=led(LIST_OP)), {"files": False}),
    "helper-asked-a-lease-ago": (dict(command=led(LIST_OP)), {"stale": True}),
    "link-not-managed": (dict(command=led(LIST_OP)), {"managed": False}),
    "link-paused": (dict(command=led(LIST_OP)), {"paused": True}),
    "link-revoked": (dict(command=led(LIST_OP)), {"state": "revoked"}),
    "link-without-a-key": (dict(command=led(LIST_OP)), {"keys": False}),
    "link-keys-disabled": (dict(command=led(LIST_OP)), {"disabled": 1}),
    "folder-revoked": (dict(command=led(LIST_OP)), {"root_state": "revoked"}),
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_a_read_the_queue_does_not_hand_over_stays_with_the_executor(tmp_path, name):
    async def run():
        rig = Rig(tmp_path)
        staged, setup = CASES[name]
        link = rig.link(managed=setup.get("managed", True), paused=setup.get("paused", False),
                        state=setup.get("state", "active"), keys=setup.get("keys", True),
                        disabled=setup.get("disabled", 0), root_state=setup.get("root_state", "active"))
        if setup.get("asked", True):
            rig.asked(link, files=setup.get("files", True))
        if setup.get("stale"):
            rig.now += timedelta(seconds=120)
        dispatch_id = await rig.stage(**staged)
        assert rig.helper_row(dispatch_id) is None
        rig.now = datetime.now(timezone.utc).replace(microsecond=0)
        assert await rig.executor_can_claim(dispatch_id)
    _run(run())


def test_with_the_switch_off_nothing_is_handed_over_for_its_header(tmp_path):
    async def run():
        rig = Rig(tmp_path, files=False)
        rig.asked(rig.link())
        dispatch_id = await rig.stage(led(LIST_OP))
        assert rig.helper_row(dispatch_id) is None
        assert rig.commands.files is False and rig.jobs.file_jobs is False
        assert await rig.executor_can_claim(dispatch_id)
    _run(run())


@pytest.mark.parametrize("flags,reason", [({"commands": False}, "helper_commands_off"),
                                          ({"cancel_poll": False}, "cancel_poll_off")])
def test_the_files_switch_needs_the_commands_and_the_stop_read_and_says_so(tmp_path, capsys, flags, reason):
    rig = Rig(tmp_path, **flags)
    assert "pc_helper_files=off reason=%s" % reason in capsys.readouterr().out
    assert rig.jobs.file_jobs is False
    assert rig.commands is None or rig.commands.files is False


# -- a helper that stops saying it runs file reads --------------------------------------------------
def test_a_waiting_read_goes_back_untouched_when_its_helper_stops_saying_it_runs_them(rig):
    async def run():
        link = rig.link()
        rig.asked(link)
        dispatch_id = await rig.stage(led(LIST_OP))
        assert rig.helper_row(dispatch_id) == ("assigned", 0)
        rig.asked(link, files=False)
        await rig.jobs.sweep()
        assert rig.helper_row(dispatch_id) == ("ended", 0)
        assert await rig.executor_can_claim(dispatch_id)
    _run(run())


def test_a_helper_that_takes_without_the_files_word_is_given_nothing_and_the_read_goes_back(rig):
    async def run():
        link = rig.link()
        rig.asked(link)
        dispatch_id = await rig.stage(led(LIST_OP))
        assert (await rig.take(files=False))["outcome"] == "empty"
        assert rig.helper_row(dispatch_id) == ("ended", 0)
        assert await rig.executor_can_claim(dispatch_id)
    _run(run())


def test_a_files_word_without_the_stop_read_is_not_a_files_word(rig):
    async def run():
        link = rig.link()
        rig.asked(link)
        dispatch_id = await rig.stage(led(LIST_OP))
        assert (await rig.take(files=True, cancel=False))["outcome"] == "empty"
        assert rig.helper_row(dispatch_id) == ("ended", 0)
    _run(run())


def test_the_browser_sweep_leaves_a_waiting_file_read_alone(tmp_path):
    async def run():
        rig = Rig(tmp_path, browser=True)
        link = rig.link()
        rig.asked(link, files=True, browser=False)
        dispatch_id = await rig.stage(led(LIST_OP))
        assert rig.helper_row(dispatch_id) == ("assigned", 0)
        await rig.jobs.sweep()
        assert rig.helper_row(dispatch_id) == ("assigned", 0)
    _run(run())


# -- one owner at a time ---------------------------------------------------------------------------------
def test_a_row_is_assigned_once_and_a_cancelled_row_never(rig):
    async def run():
        link = rig.link()
        rig.asked(link)
        dispatch_id = await rig.stage(led(LIST_OP))
        assert (await rig.jobs.assign_file_job(dispatch_id=dispatch_id, roots=[FOLDER]))["outcome"] == "unknown"
        other = await rig.stage(led(LIST_OP))
        rig.db.execute("DELETE FROM queue_helper_jobs WHERE dispatch_id=?", (other,))
        rig.db.execute("UPDATE oracle_mesh_dispatch SET termination='cancelled' WHERE dispatch_id=?", (other,))
        assert (await rig.jobs.assign_file_job(dispatch_id=other, roots=[FOLDER]))["outcome"] == "unknown"
        assert rig.helper_row(other) is None
    _run(run())


def test_a_lease_that_ran_out_lets_the_executor_have_the_read_and_the_helpers_hold_ends(rig):
    async def run():
        link = rig.link()
        rig.asked(link)
        dispatch_id = await rig.stage(led(LIST_OP))
        assert (await rig.take())["outcome"] == "taken"
        past = (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat().replace("+00:00", "Z")
        rig.db.execute("UPDATE oracle_mesh_dispatch SET claimed_until=? WHERE dispatch_id=?", (past, dispatch_id))
        rig.db.execute("UPDATE queue_helper_jobs SET lease_until=? WHERE dispatch_id=?", (past, dispatch_id))
        assert await rig.executor_can_claim(dispatch_id)
        await rig.jobs.sweep()
        assert rig.helper_row(dispatch_id)[0] == "ended"
    _run(run())


def test_a_helper_whose_lease_ran_out_takes_its_own_read_again_as_the_next_attempt(rig):
    async def run():
        link = rig.link()
        rig.asked(link)
        dispatch_id = await rig.stage(led(READ_OP))
        first = (await rig.take())["job"]
        past = (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat().replace("+00:00", "Z")
        rig.db.execute("UPDATE oracle_mesh_dispatch SET claimed_until=? WHERE dispatch_id=?", (past, dispatch_id))
        rig.db.execute("UPDATE queue_helper_jobs SET lease_until=? WHERE dispatch_id=?", (past, dispatch_id))
        second = (await rig.take())["job"]
        assert (first["attempt"], second["attempt"]) == (1, 2)
        assert second["file_op"] == READ_OP
    _run(run())


# -- each guard holds on its own (the offer's checks and the INSERT's are not one another's) -------
@pytest.mark.parametrize("arguments", [
    {"kind": "command", "user_mode": False, "read_only": False, "command_text": led(LIST_OP)},
    {"kind": "command", "user_mode": True, "read_only": True, "command_text": led(LIST_OP)},
    {"kind": "read", "user_mode": False, "read_only": True, "command_text": led(LIST_OP)},
    {"kind": "command", "user_mode": False, "command_text": led(LIST_OP)},
    {"kind": "command", "user_mode": False, "read_only": True, "command_text": LEGACY},
], ids=["write", "user-mode", "kind-read", "read-only-missing", "no-header"])
def test_the_offer_predicate_alone_refuses_what_is_not_a_header_led_read(arguments):
    assert file_read_job(arguments, None) is None


def test_the_offer_predicate_takes_a_header_led_read_and_returns_its_operation():
    arguments = {"kind": "command", "user_mode": False, "read_only": True, "command_text": led(READ_OP)}
    assert file_read_job(arguments, None) == READ_OP
    assert file_read_job(arguments, JOB_OP["list"]) is None


@pytest.mark.parametrize("staged", [dict(owner=OTHER), dict(read_only=False), dict(user_mode=True)],
                         ids=["another-account", "a-write", "user-mode"])
def test_the_insert_alone_refuses_another_accounts_row_a_write_and_a_user_mode_command(rig, staged):
    async def run():
        rig.asked(rig.link())
        dispatch_id = await rig.stage(led(LIST_OP), **staged)
        assert rig.helper_row(dispatch_id) is None
        answer = await rig.jobs.assign_file_job(dispatch_id=dispatch_id, roots=[FOLDER])
        assert answer["outcome"] == "unknown" and rig.helper_row(dispatch_id) is None
    _run(run())


# -- the second slice: only a helper that says its level is given those reads -------------------------
BINDING = "b" * 64
LINES_OP = {"v": 1, "op": "read_lines", "root": FOLDER, "relative": "하위/가나다.txt", "start_line": 1, "line_count": 9}
DEEP_OP = {"v": 1, "op": "list_deep", "root": FOLDER, "relative": "", "depth": 2, "max_rows": 200}
NAMED_OP = {"v": 1, "op": "list_named", "root": FOLDER, "relative": "", "offset": 0, "page_size": 50, "term": "가"}
PAGE_OP = {"v": 1, "op": "search_page", "root": FOLDER, "relative": "", "query": "가", "page_size": 50,
           "cursor": None, "cancel": False, "binding": BINDING, "page_scan_cap": 4000, "total_scan_cap": 50_000,
           "max_results": 2000, "page_ms": 60_000, "session_ms": 600_000}


def walk_op(*roots, mode="name"):
    return {"v": 1, "op": "walk", "mode": mode, "query": "가" if mode == "name" else "",
            "depth": 1 if mode == "name" else 3, "page_size": 50, "cursor": None, "cancel": False,
            "roots": [{"label": "문서", "root": root, "relative": ""} for root in roots or (FOLDER,)],
            "binding": BINDING, "slice_ms": 20_000, "max_results": None, "total_scan_cap": None, "session_ms": None}


def job_operation(word):
    more = {"read_chunk": {"selectors": {"start_line": 1, "line_count": 9}}, "search": {"search_query": "가"}}
    return {"op": word, "path": ".", **more.get(word, {})}


#: Every read of the second slice with the word the file lane's job record uses for it.
SECOND = {"lines": (LINES_OP, "read_chunk"), "deep": (DEEP_OP, "list"), "named": (NAMED_OP, "list"),
          "page": (PAGE_OP, "search"), "walk": (walk_op(), "search"), "walk-list": (walk_op(mode="list"), "list")}


def second(test):
    return pytest.mark.parametrize("name", sorted(SECOND))(test)


async def _take_at(rig, level, node=NODE):
    more = {} if level is None else {"files_level": level}
    return await rig.jobs.take_pc_helper_job(
        node=node, body_sha256="a" * 64, device_proof={"source_sha256": "b" * 64},
        cancel_opt_in=True, files_opt_in=True, **more)


@second
def test_a_second_slice_read_goes_to_a_helper_that_says_it_runs_them(rig, name):
    operation, word = SECOND[name]

    async def run():
        rig.asked(rig.link(), files=2)
        dispatch_id = await rig.stage(led(operation), operation=job_operation(word))
        assert rig.helper_row(dispatch_id) == ("assigned", 0)
        assert (await _take_at(rig, 2))["job"]["file_op"] == operation
    _run(run())


@second
def test_a_helper_of_the_first_slice_is_never_given_a_second_slice_read(rig, name):
    operation, _ = SECOND[name]

    async def run():
        rig.asked(rig.link(), files=1)
        dispatch_id = await rig.stage(led(operation))
        assert rig.helper_row(dispatch_id) is None
        assert (await _take_at(rig, None))["outcome"] == "empty"
        assert await rig.executor_can_claim(dispatch_id)
        first = await rig.stage(led(LIST_OP))                       # and it still gets the first slice's
        assert rig.helper_row(first) == ("assigned", 0)
    _run(run())


def test_a_waiting_second_slice_read_goes_back_when_the_helper_says_the_first_level_only(rig):
    async def run():
        rig.asked(rig.link(), files=2)
        second_slice, first_slice = await rig.stage(led(PAGE_OP)), await rig.stage(led(LIST_OP))
        answer = await _take_at(rig, None)
        assert answer["job"]["dispatch_id"] == first_slice
        assert rig.helper_row(second_slice) == ("ended", 0)
        assert await rig.executor_can_claim(second_slice)
    _run(run())


def test_a_taken_read_whose_lease_ran_out_is_not_given_again_to_an_older_helper(rig):
    async def run():
        rig.asked(rig.link(), files=2)
        dispatch_id = await rig.stage(led(PAGE_OP))
        assert (await _take_at(rig, 2))["outcome"] == "taken"
        past = (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat().replace("+00:00", "Z")
        rig.db.execute("UPDATE oracle_mesh_dispatch SET claimed_until=? WHERE dispatch_id=?", (past, dispatch_id))
        rig.db.execute("UPDATE queue_helper_jobs SET lease_until=? WHERE dispatch_id=?", (past, dispatch_id))
        assert (await _take_at(rig, None))["outcome"] == "empty"
        again = (await _take_at(rig, 2))["job"]
        assert again["dispatch_id"] == dispatch_id and again["attempt"] == 2 and again["file_op"] == PAGE_OP
    _run(run())


def test_an_older_helper_may_leave_it_to_the_executor(rig):
    async def run():
        rig.asked(rig.link(), files=2)
        dispatch_id = await rig.stage(led(PAGE_OP))
        assert (await _take_at(rig, 2))["outcome"] == "taken"
        past = (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat().replace("+00:00", "Z")
        rig.db.execute("UPDATE oracle_mesh_dispatch SET claimed_until=? WHERE dispatch_id=?", (past, dispatch_id))
        rig.db.execute("UPDATE queue_helper_jobs SET lease_until=? WHERE dispatch_id=?", (past, dispatch_id))
        assert (await _take_at(rig, 1))["outcome"] == "empty"
        assert await rig.executor_can_claim(dispatch_id)
    _run(run())


@pytest.mark.parametrize("level", [0, -1, True, "2", None])
def test_a_level_that_is_not_a_number_is_no_take(rig, level):
    async def run():
        rig.link()
        answer = await rig.jobs.take_pc_helper_job(
            node=NODE, body_sha256="a" * 64, device_proof={"source_sha256": "b" * 64}, cancel_opt_in=True,
            files_opt_in=True, files_level=level)
        assert answer == {"outcome": "unknown"}
    _run(run())


@pytest.mark.parametrize("approved,asked,handed", [
    ((FOLDER, "E:/사진"), (FOLDER, "E:/사진"), True), ((FOLDER, "E:/사진"), ("e:/사진", FOLDER), True),
    ((FOLDER,), (FOLDER, "E:/사진"), False), ((FOLDER,), ("E:/사진", FOLDER), False), (("E:/사진",), (FOLDER,), False),
])
def test_a_search_over_several_folders_needs_every_one_of_them_approved(rig, approved, asked, handed):
    async def run():
        rig.asked(rig.link(roots=approved), files=2)
        dispatch_id = await rig.stage(led(walk_op(*asked)))
        assert rig.helper_row(dispatch_id) == (("assigned", 0) if handed else None)
    _run(run())


def test_the_insert_alone_refuses_a_folder_that_is_not_approved_and_an_empty_list(rig):
    async def run():
        dispatch_id = await rig.stage(led(walk_op()))
        rig.link()
        for roots in (["E:/사진"], [FOLDER, "E:/사진"], [], FOLDER, [None]):
            assert (await rig.jobs.assign_file_job(dispatch_id=dispatch_id, roots=roots))["outcome"] == "unknown"
        assert (await rig.jobs.assign_file_job(dispatch_id=dispatch_id, roots=[FOLDER]))["outcome"] == "assigned"
    _run(run())


@second
def test_the_job_record_must_name_the_same_kind_of_read(name):
    operation, word = SECOND[name]
    arguments = {"kind": "command", "user_mode": False, "read_only": True, "command_text": led(operation)}
    assert file_read_job(arguments, {"op": word}) == operation
    assert file_read_job(arguments, {"op": "write"}) is None

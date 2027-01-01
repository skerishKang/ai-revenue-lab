"""#9124 files level 5: which whole-file reads the queue hands to a helper, and that the rest stay put."""
from __future__ import annotations

from datetime import date

import hashlib
import secrets
import sys
from pathlib import Path

import pytest

QUEUE = Path(__file__).resolve().parents[1]
for _path in (QUEUE, QUEUE.with_name("padiem-chat"), QUEUE.parents[1] / "packages" / "padiem-ai-core",
              Path(__file__).resolve().parent / "_support"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from queue_helper_file_rig import FOLDER, FUTURE, NODE, OTHER, OWNER, Rig, run  # noqa: E402

from padiem_ai_core import pc_file_op_wire as wire  # noqa: E402


async def stage(rig, *, relative="하위/글.md", root=FOLDER, owner=OWNER, root_ref="pc_files_read", operation=None,
                file_path=None):
    tag = secrets.token_hex(8)
    row = await rig.history.create_oracle_mesh_dispatch(
        user_id=owner, run_id="run_" + secrets.token_hex(16), command_id="cmd-" + tag, request_id="req-" + tag,
        tool_request_ref="run:read_file:" + tag, revision_ref="rev", evidence_ref=None, request_fingerprint=tag,
        account_ref=owner, workspace_ref="workspace", device_id=NODE, binding_ref=None, node_ref=NODE,
        root_ref=root_ref, path_relative=relative, file_path=file_path or root + "/" + relative, expires_at=FUTURE,
        kind="read", read_only=True, tool_call_ref="run:read_file:" + tag,
        **({"background": True, "job_operation": operation} if operation else {}))
    return row["dispatch_id"]


def ready(tmp_path, *, level=5, **switches):
    rig = Rig(tmp_path, **switches)
    rig.asked(rig.link(), files=level)
    return rig


@pytest.mark.parametrize("writes", [True, False])
@pytest.mark.parametrize("background", [True, False])
def test_a_read_row_is_handed_over_as_the_whole_file_it_names(tmp_path, writes, background):
    async def go():
        rig = ready(tmp_path, writes=writes)
        dispatch_id = await stage(rig, operation={"op": "read", "path": "하위/글.md"} if background else None)
        assert rig.helper_row(dispatch_id) == ("assigned", 0)
        assert await rig.history.oldest_pending_oracle_mesh_dispatch() is None
        job = (await rig.take(level=5))["job"]
        assert (job["dispatch_id"], job["kind"], job["command_text"], job["read_only"]) == (dispatch_id, "read", None, True)
        assert job["file_op"] == {"v": 1, "op": "read_file", "root": FOLDER, "relative": "하위/글.md",
                                  "max_bytes": 20_000_000}
        assert "file_data" not in job and wire.checked_file_op(job["file_op"]) is not None
    run(go())


CASES = {
    "level-four": ({}, {"level": 4}, "helper_does_not_run_this"),
    "level-two": ({}, {"level": 2}, "helper_does_not_run_this"),
    "reads-switch-off": ({}, {"files": False}, "files_switch_off"),
    "only-the-changes-switch-on": ({}, {"files": False, "writes": True}, "files_switch_off"),
    "another-account": ({"owner": OTHER}, {}, "no_active_link"),
    "folder-not-approved": ({"root": "D:/비밀"}, {}, "assignment_refused"),
    "a-share": ({"root": "//server/share"}, {}, "not_a_direct_command"),
    "a-named-file-outside-the-folders": ({"root_ref": "another_root", "root": "D:/비밀"}, {}, "assignment_refused"),
    "a-path-that-is-not-below-its-folder": ({"file_path": "D:/비밀/다른.md"}, {}, "not_a_direct_command"),
    "a-path-out-of-the-folder": ({"relative": "../비밀/글.md"}, {}, "not_a_direct_command"),
    "a-name-windows-trims": ({"relative": "하위/글.md."}, {}, "not_a_direct_command"),
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_a_read_that_is_not_handed_over_stays_with_the_executor_and_says_why(tmp_path, capsys, name):
    async def go():
        staged, setup, reason = CASES[name]
        rig = ready(tmp_path, **setup)
        capsys.readouterr()
        dispatch_id = await stage(rig, **staged)
        said = [line for line in capsys.readouterr().out.splitlines() if "pc_helper_offer" in line]
        assert len(said) == 1 and said[0].endswith("reason=" + reason)
        assert rig.helper_row(dispatch_id) is None and await rig.executor_can_claim(dispatch_id)
    run(go())


def test_a_waiting_read_goes_back_when_the_helper_says_a_lower_level(tmp_path):
    async def go():
        rig = ready(tmp_path)
        dispatch_id = await stage(rig)
        assert (await rig.take(level=4))["outcome"] == "empty"
        assert rig.helper_row(dispatch_id) == ("ended", 0) and await rig.executor_can_claim(dispatch_id)
    run(go())


def test_the_fifth_level_does_not_open_the_changes_while_their_switch_is_off(tmp_path):
    async def go():
        rig = ready(tmp_path, writes=False)
        assert rig.commands.file_writes is False and rig.jobs._files_said(5) == 5
        rig.jobs.file_jobs, rig.jobs.file_writes = False, True
        assert rig.jobs._files_said(5) == 4
    run(go())


def test_a_waiting_change_goes_back_once_its_own_switch_is_off(tmp_path, monkeypatch):
    from app.oracle_mesh_pc_write import _pc_backup_dir, _pc_write_command
    from app.pc_file_write_direct import led_write_command

    monkeypatch.setenv(wire.WRITE_SWITCH_ENV, "on")
    command = led_write_command(
        _pc_write_command, op="delete", root=FOLDER, target=FOLDER + "/글.md", relative="글.md",
        backup_dir=_pc_backup_dir(FOLDER, date.today().isoformat()))

    async def go():
        rig = ready(tmp_path, writes=True)
        dispatch_id = await rig.stage(command, read_only=False)
        assert rig.helper_row(dispatch_id) == ("assigned", 0)
        rig.jobs.file_writes = False
        assert (await rig.take(level=5))["outcome"] == "empty"
        assert rig.helper_row(dispatch_id) == ("ended", 0) and await rig.executor_can_claim(dispatch_id)
    run(go())


def test_a_command_whose_header_claims_a_whole_file_is_no_read_of_that_kind(tmp_path):
    async def go():
        rig = ready(tmp_path)
        op = {"v": 1, "op": "read_file", "root": FOLDER, "relative": "글.md", "max_bytes": 5}
        assert rig.helper_row(await rig.stage(wire.file_op_header(op) + "x")) is None
    run(go())


def test_an_executors_own_read_is_never_reported_by_a_helper(tmp_path):
    async def go():
        rig = ready(tmp_path, files=False)
        dispatch_id = await stage(rig)
        assert await rig.history.claim_oracle_mesh_dispatch(
            dispatch_id=dispatch_id, nonce_sha256=hashlib.sha256(b"executor").hexdigest())
        answer = await rig.app.state.pc_helper_report_store._accept(dispatch_id, 1, "a" * 64, "started", b"", None)
        assert answer == {"outcome": "unknown"}
    run(go())


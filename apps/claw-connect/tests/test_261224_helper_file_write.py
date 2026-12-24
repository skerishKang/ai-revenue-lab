"""#9124 files level 3: the helper's own changes - refusals, cuts, rights, once only, and its wire copy."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import subprocess
import sys
import threading
import time
from datetime import date, timedelta
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[1]
for _path in (str(APP), str(APP.parents[1] / "packages" / "padiem-ai-core")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from claw_connect import helper_backup_store as backups  # noqa: E402
from claw_connect import helper_direct_jobs as direct  # noqa: E402
from claw_connect import helper_file_wire as mine  # noqa: E402
from claw_connect import helper_file_write as changes  # noqa: E402
from claw_connect.helper_file_ops import FileOpRefused  # noqa: E402
from padiem_ai_core import pc_file_op_wire as wire  # noqa: E402

OLD, NEW = "처음 글\r\n".encode("utf-8"), "바뀐 글\r\n".encode("utf-8")
windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows rights and names")


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _measured(prefix, raw):
    return {prefix + "bytes": len(raw), prefix + "sha256": hashlib.sha256(raw).hexdigest()}


def _op(root, relative, op="write", **more):
    value = {"v": 1, "op": op, "root": str(root).replace("\\", "/"), "relative": relative,
             "backup_day": date.today().isoformat(), "backup_keep_days": 7}
    if op == "write":
        value.update(append=False, create_parents=False, **_measured("", NEW))
    if op == "edit":
        value.update(replace_all=False, preview_bytes=2048, **_measured("old_", "처음".encode()),
                     **_measured("new_", "바뀐".encode()))
    return {**value, **more}


def _data(op="write"):
    return {"write": {"content": NEW}, "edit": {"old": "처음".encode(), "new": "바뀐".encode()}, "mkdir": {}}[op]


def _account(output: bytes) -> dict:
    text = output.decode("ascii").strip()
    assert text.startswith(changes.ACCOUNT_PREFIX)
    return json.loads(base64.b64decode(text[len(changes.ACCOUNT_PREFIX):]).decode("utf-8"))


@pytest.fixture()
def root(tmp_path, monkeypatch):
    folder = tmp_path / "승인 폴더"
    folder.mkdir()
    (folder / "글.txt").write_bytes(OLD)
    monkeypatch.setattr(backups, "backup_place", lambda _root: tmp_path / "backup")
    return folder


def _names(folder: Path) -> list[str]:
    return sorted(entry.name for entry in folder.iterdir())


# -- the wire is a copy of the server's --------------------------------------------------------------
def test_the_two_copies_of_the_change_rules_judge_the_same(root):
    good = [_op(root, "글.txt"), _op(root, "글.txt", "edit"), _op(root, "새 폴더", "mkdir")]
    bad = [{**good[0], **change} for change in (
        {"relative": ""}, {"relative": "../밖.txt"}, {"relative": "안/../../밖.txt"}, {"relative": "글.txt."},
        {"relative": "글.txt "}, {"relative": "폴더 /글.txt"}, {"relative": "글.txt:몰래"}, {"relative": "C:/밖.txt"},
        {"relative": "/글.txt"}, {"relative": "안\\글.txt"}, {"relative": "글*.txt"}, {"relative": "NUL"},
        {"relative": "안/con.txt"}, {"relative": "com1 .txt"}, {"root": "//server/share"}, {"root": "문서"},
        {"root": "D:/문서/.."}, {"bytes": -1}, {"bytes": wire.READ_LENGTH_MAX + 1}, {"sha256": "A" * 64},
        {"append": 1}, {"create_parents": None}, {"backup_day": "2026-1-1"}, {"backup_day": "../../x"},
        {"backup_keep_days": 0}, {"op": "move"}, {"op": "delete"}, {"v": 2}, {"extra": 1})]
    bad += [{**good[1], "old_bytes": 0}, {**good[1], "replace_all": "yes"}, {**good[1], "preview_bytes": 0}]
    for value in good:
        assert mine.checked_op(value) == wire.checked_file_op(value) == value
        assert wire.op_level(value) == wire.LEVEL_WRITE <= mine.FILES_LEVEL
    for value in bad:
        assert mine.checked_op(value) is None and wire.checked_file_op(value) is None, value
    assert mine.WRITE_OPS == wire.WRITE_OPS and mine._KEYS == wire._KEYS
    for data in ({"content": _b64(NEW)}, {"content": _b64(NEW + b" ")}, {"content": _b64(OLD)}, {}, None,
                 {"content": "%%"}, {"content": _b64(NEW), "more": ""}):
        assert mine.checked_file_data(good[0], data) == wire.checked_file_data(good[0], data)


# -- what never starts ----------------------------------------------------------------------------------
def _job(op, data, **more):
    return {"kind": "command", "read_only": False, "command_text": None, "file_op": op,
            "file_data": {name: _b64(raw) for name, raw in data.items()}, **more}


def test_only_the_exact_bytes_the_operation_names_are_a_request(root):
    op = _op(root, "글.txt")
    assert changes.write_request(_job(op, _data())) == {"op": op, "data": _data()}
    for job in (_job(op, {"content": NEW.replace("바".encode(), "비".encode())}), _job(op, {"content": NEW + b"\n"}),
                _job(op, {}), _job(op, _data(), read_only=True), _job(op, _data(), command_text="Remove-Item x"),
                _job(op, _data(), kind="read"), _job({**op, "relative": "../글.txt"}, _data())):
        assert changes.write_request(job) is None
    with pytest.raises(FileOpRefused):
        changes.run_file_write(op, {"content": OLD})
    assert (root / "글.txt").read_bytes() == OLD


@windows
def test_the_machine_account_never_changes_a_file(root):
    with pytest.raises(FileOpRefused) as refused:
        changes.run_file_write(_op(root, "글.txt"), _data(), env={"USERNAME": "SYSTEM"})
    assert refused.value.code == "file_op_not_user_session" and (root / "글.txt").read_bytes() == OLD


# -- a cut leaves the old file or the new one --------------------------------------------------------------
@pytest.mark.parametrize("step", ["fsync", "replace"])
def test_a_process_that_dies_while_writing_leaves_the_original_whole(root, tmp_path, step):
    code = (
        "import json,os,sys\nfrom pathlib import Path\nsys.path.insert(0, sys.argv[1])\n"
        "from claw_connect import helper_file_write as c\n"
        "c.helper_backup_store.backup_place = lambda root: Path(sys.argv[2])\n"
        f"os.{step} = lambda *a: os._exit(9)\n"
        "c.run_file_write(json.loads(sys.argv[3]), {'content': bytes.fromhex(sys.argv[4])})\n")
    run = subprocess.run([sys.executable, "-c", code, str(APP), str(tmp_path / "backup"),
                          json.dumps(_op(root, "글.txt")), NEW.hex()], timeout=60)
    assert run.returncode == 9
    assert (root / "글.txt").read_bytes() == OLD
    # The next change is not in the way of what the dead one left.
    assert _account(changes.run_file_write(_op(root, "글.txt"), _data()))["ok"] is True
    assert (root / "글.txt").read_bytes() == NEW


def test_a_failed_swap_leaves_no_half_file_and_no_leftover(root, monkeypatch):
    def broken(*_):
        raise OSError(28, "no space")

    monkeypatch.setattr(changes.os, "replace", broken)
    told = _account(changes.run_file_write(_op(root, "글.txt"), _data()))
    assert (told["ok"], told["reason"], told["bytes"]) == (False, "path_invalid", 0)
    assert (root / "글.txt").read_bytes() == OLD and _names(root) == ["글.txt"]
    assert Path(told["backup"]).read_bytes() == OLD


@pytest.mark.parametrize("op", ["write", "edit"])
def test_a_stop_before_the_swap_changes_nothing(root, monkeypatch, op):
    stop = threading.Event()
    monkeypatch.setattr(changes.os, "fsync", lambda _handle: stop.set())
    with pytest.raises(FileOpRefused) as refused:
        changes.run_file_write(_op(root, "글.txt", op), _data(op), stop=stop)
    assert refused.value.code == "file_op_stopped"
    assert (root / "글.txt").read_bytes() == OLD and _names(root) == ["글.txt"]


def test_folders_made_for_a_write_that_fails_are_taken_back(root, monkeypatch):
    monkeypatch.setattr(changes._Change, "_replace", lambda *_: (_ for _ in ()).throw(OSError(28, "no space")))
    told = _account(changes.run_file_write(_op(root, "새/깊은/글.txt", create_parents=True), _data()))
    assert (told["ok"], told["created_dirs"], told["rolled_back"]) == (False, ["새", "새/깊은"], True)
    assert _names(root) == ["글.txt"]


def test_an_original_that_cannot_be_kept_stops_the_change(root, monkeypatch):
    monkeypatch.setattr(backups.shutil, "copy2", lambda *_: (_ for _ in ()).throw(OSError(28, "no space")))
    told = _account(changes.run_file_write(_op(root, "글.txt"), _data()))
    assert (told["ok"], told["reason"], told["backup"]) == (False, "backup_failed", None)
    assert (root / "글.txt").read_bytes() == OLD


def test_a_file_that_changed_since_it_was_read_is_a_conflict(root, monkeypatch):
    keep = changes._Change.keep_original

    def and_somebody_saves(self):
        keep(self)
        (root / "글.txt").write_bytes("다른 사람".encode("utf-8"))

    monkeypatch.setattr(changes._Change, "keep_original", and_somebody_saves)
    told = _account(changes.run_file_write(_op(root, "글.txt", "edit"), _data("edit")))
    assert (told["ok"], told["reason"]) == (False, "edit_conflict")
    assert (root / "글.txt").read_bytes() == "다른 사람".encode("utf-8") and _names(root) == ["글.txt"]


# -- shortcuts and rights --------------------------------------------------------------------------------
@windows
def test_a_folder_that_turns_into_a_junction_before_the_swap_is_refused(root, tmp_path, monkeypatch):
    outside = tmp_path / "밖"
    outside.mkdir()
    (root / "안").mkdir()
    judged, looks = changes._Change.guard, []

    def turned(self):
        looks.append(1)
        if len(looks) == 2:                       # the new bytes are written, the swap is next
            os.rename(root / "안", root / "옮김")
            if subprocess.run(["cmd", "/c", "mklink", "/J", str(root / "안"), str(outside)],
                              capture_output=True).returncode:
                pytest.skip("this account cannot make a junction")
        judged(self)

    monkeypatch.setattr(changes._Change, "guard", turned)
    try:
        told = _account(changes.run_file_write(_op(root, "안/글.txt"), _data()))
        assert (told["ok"], told["reason"]) == (False, changes.LINK_MESSAGE)
        assert _names(outside) == []
    finally:
        os.rmdir(root / "안")


@windows
@pytest.mark.parametrize("op", ["write", "edit", "mkdir"])
def test_a_place_this_user_may_not_write_is_said_plainly_and_left_alone(root, op):
    from padiem_ai_core.pc_action_verification import PC_ACCESS_DENIED_ANSWER, mutation_observation, verify_pc_action

    closed = root / "잠긴 폴더"
    closed.mkdir()
    (closed / "글.txt").write_bytes(OLD)
    user = os.environ.get("USERNAME", "")
    if subprocess.run(["icacls", str(closed), "/deny", user + ":(OI)(CI)(WD,AD,DC,DE)"], capture_output=True).returncode:
        pytest.skip("this account cannot deny itself a folder")
    try:
        if op == "mkdir":
            try:
                os.mkdir(closed / "시험")
                os.rmdir(closed / "시험")
                pytest.skip("this account makes folders past a deny (it holds restore rights)")
            except PermissionError:
                pass
        relative = "잠긴 폴더/" + ("새 폴더" if op == "mkdir" else "글.txt")
        told = _account(changes.run_file_write(_op(root, relative, op), _data(op)))
        assert (told["ok"], told["reason"]) == (False, "access_denied")
        assert (closed / "글.txt").read_bytes() == OLD and _names(closed) == ["글.txt"]
        verdict = verify_pc_action(operation=op, path=relative, extra={}, account=told, state="done",
                                   termination="exited", exit_code=0)
        assert (verdict["status"], verdict["reason"]) == ("failed", "access_denied")
        assert mutation_observation(verification=verdict, account=told)["answer"] == PC_ACCESS_DENIED_ANSWER
    finally:
        subprocess.run(["icacls", str(closed), "/remove:d", user], capture_output=True)


# -- the originals: whose they are and how long they stay ------------------------------------------------
def _day(back: int) -> str:
    return (date.today() - timedelta(days=back)).isoformat()


def _store(tmp_path) -> Path:
    return next(entry for entry in (tmp_path / "backup").iterdir() if entry.name.startswith("u-"))


@windows
def test_only_this_user_and_administrators_are_named_on_the_originals(root, tmp_path):
    from claw_connect.user_helper_provisioning import ADMINISTRATORS_SID, WindowsSecurity, descriptor_facts

    told = _account(changes.run_file_write(_op(root, "글.txt"), _data()))
    assert Path(told["backup"]).read_bytes() == OLD
    security = WindowsSecurity()
    me = security.current_user_sid()
    assert me not in told["backup"]                          # the path is reported; the SID is not in it
    owner, cut, entries = descriptor_facts(security.describe(str(_store(tmp_path))))
    assert cut and security.owner_sid(str(_store(tmp_path))) == me and len(entries) == 2
    assert descriptor_facts(security.canonical(backups._sddl(me)))[2] == entries
    for path in (Path(told["backup"]).parent, Path(told["backup"])):
        text = security.describe(str(path))
        named = {part.rsplit(";", 1)[-1] for part in text.split("D:", 1)[1].replace(")", "").split("(") if ";" in part}
        assert named <= {me, "BA", ADMINISTRATORS_SID, "LA"} and len(named) == 2, text


@windows
def test_a_folder_somebody_else_prepared_is_not_trusted_with_an_original(root, tmp_path):
    from claw_connect.user_helper_provisioning import WindowsSecurity

    (tmp_path / "backup" / backups._own_name(WindowsSecurity().current_user_sid())).mkdir(parents=True)
    told = _account(changes.run_file_write(_op(root, "글.txt"), _data()))
    assert (told["ok"], told["reason"]) == (False, "backup_failed") and (root / "글.txt").read_bytes() == OLD


def test_old_days_of_the_own_store_leave_once_a_day_and_a_change_leaves_the_old_lanes_days_alone(
        root, tmp_path, monkeypatch):
    sent = []
    monkeypatch.setattr(backups, "recycle", lambda path: sent.append(os.path.basename(path)))
    legacy = tmp_path / "backup" / _day(30)
    legacy.mkdir(parents=True)
    (legacy / "옛 백업.txt").write_bytes(b"old lane")
    assert _account(changes.run_file_write(_op(root, "글.txt"), _data()))["backup_prune"]["status"] == "ok"
    store = _store(tmp_path)
    for name in (_day(7), _day(6), "내 폴더", "2026-99-99"):
        (store / name).mkdir()
    again = _account(changes.run_file_write(_op(root, "글.txt"), _data()))
    assert again["backup_prune"] == {"status": "not_due", "removed": 0, "failed": 0} and sent == []
    (store / backups.PRUNE_MARKER).write_text(_day(1), encoding="ascii")
    due = _account(changes.run_file_write(_op(root, "글.txt"), _data()))
    assert due["backup_prune"] == {"status": "ok", "removed": 1, "failed": 0} and sent == [_day(7)]
    assert (legacy / "옛 백업.txt").read_bytes() == b"old lane"


@windows
def test_the_running_helper_cleans_old_days_without_any_change(root, tmp_path, monkeypatch):
    sent = []
    monkeypatch.setattr(backups, "recycle", lambda path: sent.append(os.path.basename(path)))
    legacy = tmp_path / "backup" / _day(30)
    legacy.mkdir(parents=True)
    changes.run_file_write(_op(root, "글.txt"), _data())
    store = _store(tmp_path)
    (store / _day(8)).mkdir()
    (store / backups.PRUNE_MARKER).write_text(_day(1), encoding="ascii")
    cleaned = threading.Event()

    def clean():
        backups.clean_all([tmp_path / "backup", tmp_path / "없는 드라이브"])
        cleaned.set()

    helper = direct.DirectHelper(door=Door(), jobs=Jobs(), secret=b"s", limit=1, execute=direct._refuse,
                                 clean_backups=clean)
    helper._clean_once_a_day()
    assert cleaned.wait(30) and sent == [_day(8), _day(30)]   # its own, then the old command's
    cleaned.clear()
    helper._clean_once_a_day()                               # the same day: not again
    assert not cleaned.wait(0.2)


# -- the direct path starts a change once, and only after a confirmed "not stopped" ---------------------------
class Jobs:
    def __init__(self, state="running"):
        self.state, self.reports = state, []

    def cancel_state(self, job):
        return self.state

    def cancel(self, job):
        return False

    def report(self, dispatch_id, seq, body):
        report = json.loads(body)
        self.reports.append(report)
        return ("released" if report["kind"] == "final" else "accepted"), None, None


class Door:
    def now(self):
        return int(time.time())


def _taken(op, data):
    return {**_job(op, data), "dispatch_id": "dsp_" + "a" * 32, "attempt": 1, "lease_until": int(time.time()) + 60,
            "operation": None, "expires_at": "2099-01-01T00:00:00Z", "cancel_poll_url": "https://x.invalid/c",
            "cancel_token": "b" * 64}


def _drive(helper, job):
    helper._start(job, threading.Event())
    deadline = time.monotonic() + 30
    while helper.running() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not helper.running()


def _helper(jobs, execute=changes.serve_file_write):
    return direct.DirectHelper(door=Door(), jobs=jobs, secret=b"s", limit=2, execute=direct._refuse,
                               write_execute=execute)


@pytest.fixture()
def member(monkeypatch):
    monkeypatch.setenv("USERNAME", "member")


def test_a_taken_change_is_made_once_and_never_a_second_time(root, member):
    jobs = Jobs()
    helper = _helper(jobs)
    job = _taken(_op(root, "글.txt", append=True), _data())
    _drive(helper, job)
    assert (root / "글.txt").read_bytes() == OLD + NEW
    assert [report["kind"] for report in jobs.reports] == ["started", "stdout", "final"]
    assert jobs.reports[-1]["status"] == "ok" and jobs.reports[-1]["exit_code"] == 0
    assert _account(base64.b64decode(jobs.reports[1]["data"]))["verification"]["append_bytes"] == len(NEW)
    _drive(helper, job)
    assert (root / "글.txt").read_bytes() == OLD + NEW and jobs.reports[-1]["status"] == "error"


def test_only_while_a_change_is_being_let_go_the_helper_asks_again_soon(root, member):
    helper = _helper(Jobs())
    assert helper._pause() == direct.IDLE_TAKE
    run = direct.JobRun(_taken(_op(root, "글.txt"), _data()), jobs=helper.jobs, execute=direct._refuse, request=None,
                        wait=lambda _seconds: True, clock=helper.door.now)
    helper._runs[run.dispatch_id] = run
    assert helper._pause() == direct.SOON_TAKE < direct.IDLE_TAKE


@pytest.mark.parametrize("state,ends", [("cancelled", "cancelled"), ("unconfirmed", "error")])
def test_a_change_starts_only_after_a_confirmed_not_stopped(root, member, state, ends):
    jobs = Jobs(state)
    _drive(_helper(jobs), _taken(_op(root, "글.txt"), _data()))
    assert (root / "글.txt").read_bytes() == OLD and jobs.reports[-1]["status"] == ends
    assert not [report for report in jobs.reports if report["kind"] == "stdout"]


def test_a_change_with_other_bytes_or_no_runner_is_refused(root, member):
    for helper, data in ((_helper(Jobs()), {"content": OLD}), (_helper(Jobs(), None), _data())):
        _drive(helper, _taken(_op(root, "글.txt"), data))
        assert (root / "글.txt").read_bytes() == OLD and helper.jobs.reports[-1]["status"] == "error"

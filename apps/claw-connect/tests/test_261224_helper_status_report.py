"""The helper's own report of its state: what it says, when it says it and what it keeps to itself (#9124).

The server's half (key, refusals, storage) is apps/padiem-mesh-queue/tests/test_261224_helper_status_door.py
and the whole round is test_261224_helper_status_e2e.py beside it.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys

import pytest

from claw_connect import helper_direct_jobs as direct
from claw_connect import helper_status_report as report
from claw_connect.helper_device_key import DeviceKey
from claw_connect.helper_door_client import DoorAnswer, HelperDoorClient

NODE = "node//fixtureNodeAbcdef$@123456"
NOW = 1_765_000_000
SHA = "a" * 64
INSTALL_ID = "0123456789abcdef0123456789abcdef"
RECORD = {"status": "installed", "sha256": SHA.upper(), "version": "0.3.0-rc15", "device_id": INSTALL_ID,
          "user": "홍길동", "task": "PadiemUserSessionHelper", "reason": "C:/Users/홍길동/secret.txt",
          "auto_update": True, "update_result": "current", "update_target_sha256": "b" * 64,
          "update_failed_error": "개인 오류 글", "parser_sha256": "c" * 64}


class Server:
    """A status door that records what it was sent and answers what a test needs."""

    def __init__(self):
        self.said, self.answers = [], []

    def __call__(self, path, headers, body):
        assert path == report.STATUS_PATH and len(body) <= 8192
        self.said.append(json.loads(body))
        status = self.answers.pop(0) if self.answers else 200
        if status is None:
            raise OSError("the door was not heard")
        return DoorAnswer(status, {}, b"{}")


@pytest.fixture
def pc(tmp_path):
    """A PC's own folders, with a report whose thread is run in place."""
    windows, data = tmp_path / "Windows", tmp_path / "ProgramData"
    (windows / "System32" / "Tasks" / "Padiem").mkdir(parents=True)
    (data / "Padiem").mkdir(parents=True)
    places = report.Places(data=data, windows=windows, shares=tmp_path / "shares.json")
    server, key = Server(), DeviceKey(node=NODE, seed=bytes(range(3, 35)))
    door = HelperDoorClient(key=key, post=server, clock=lambda: NOW)
    drives = [{"path": "C:/", "name": "", "kind": "fixed", "free_bytes": 1, "total_bytes": 2}]
    tell = report.StatusReport(key=key, door=door, post=server, places=places,
                               drives=lambda: drives, start=lambda work: work())
    tell.server, tell.places, tell.windows = server, places, windows
    _record(tell, RECORD)
    return tell


def _record(pc, value):
    pc.places.record.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def _state(pc):
    return report.own_state(pc.places)


def test_it_reports_once_after_it_started_and_then_only_when_something_changed(pc):
    for _ in range(3):
        pc([])
    assert [set(said) for said in pc.server.said] == [{"node", "helper"}]
    _record(pc, {**RECORD, "update_result": "run_failed", "update_failed_step": "replace"})
    for _ in range(3):
        pc([])
    assert len(pc.server.said) == 2
    said = pc.server.said[1]["helper"]
    assert (said["update_result"], said["update_failed_step"]) == ("run_failed", "replace")


def test_the_server_asks_and_only_what_it_asked_for_is_said(pc):
    pc([])
    pc(["helper"])
    pc(["drives"])
    pc(["drives", "helper"])
    assert [sorted(set(said) - {"node"}) for said in pc.server.said] == [
        ["helper"], ["helper"], ["drives"], ["helper"], ["drives"]]


def test_a_server_that_has_no_status_door_is_told_nothing(pc):
    for word in (None, "helper", {"helper": True}):
        pc(word)
    assert pc.server.said == []


def test_the_drives_are_read_only_when_asked_and_a_failed_read_is_not_an_empty_list(pc):
    asked = []
    pc._drives = lambda: asked.append(1)
    pc([])
    assert asked == []
    pc(["drives"])
    assert asked == [1] and all("drives" not in said for said in pc.server.said)


@pytest.mark.parametrize("status,again", [(200, 0), (429, 1), (503, 1), (None, 1), (400, 0), (404, 0)])
def test_a_report_that_did_not_get_through_is_said_again_and_a_refused_one_is_not(pc, status, again):
    pc.server.answers = [status]
    pc([])
    pc([])
    pc([])
    assert len(pc.server.said) == 1 + again


def test_a_refused_share_does_not_cost_the_rest(pc):
    pc.places.shares.write_text(json.dumps({"share_candidates": ["Z:=\\\\nas\\team"]}), encoding="utf-8")
    pc.server.answers = [400]
    pc([])
    first, second = (said["helper"] for said in pc.server.said)
    assert first.pop("share_candidates") == ["Z:=\\\\nas\\team"] and first == second


def test_a_server_that_does_not_know_a_new_word_still_gets_the_rest(pc):
    _record(pc, {**RECORD, "update_result": "run_failed", "update_failed_step": "replace", "update_failed_error": "replace_failed"})
    pc.server.answers = [400]
    pc([])
    first, second = (said["helper"] for said in pc.server.said)
    assert first.pop("update_failed_error") == "replace_failed" and first == second


def test_the_install_record_is_said_in_the_servers_words_and_nothing_private_goes(pc):
    state = _state(pc)
    assert state["helper_sha256"] == SHA and state["helper_build"] == SHA[:12]
    assert state["helper_version"] == "0.3.0-rc15" and state["auto_update"] is True
    assert state["helper_install_ref_sha256"] == hashlib.sha256(INSTALL_ID.encode()).hexdigest()
    pc([])
    text = json.dumps(pc.server.said, ensure_ascii=False)
    for private in ("홍길동", "secret.txt", INSTALL_ID, "개인", "PadiemUserSessionHelper", "helper-status", "Users"):
        assert private not in text


@pytest.mark.parametrize("change,left_out", [
    ({"version": 7}, "helper_version"), ({"auto_update": "yes"}, "auto_update"),
    ({"update_result": "something new"}, "update_result"), ({"update_target_sha256": "x"}, "update_target_sha256"),
    ({"device_id": "홍길동의 PC"}, "helper_install_ref_sha256"), ({"parser_sha256": None}, "parser_sha256"),
    ({"update_result": "run_failed", "update_failed_step": "C:/Users/홍길동"}, "update_failed_step"),
    ({"update_result": "current", "update_failed_step": "replace"}, "update_failed_step"),
    ({"update_result": "run_failed", "update_failed_error": "C:/Users/홍길동"}, "update_failed_error"),
    ({"update_result": "current", "update_failed_error": "replace_failed"}, "update_failed_error"),
])
def test_a_value_it_does_not_know_is_left_out(pc, change, left_out):
    _record(pc, {**RECORD, **change})
    assert left_out not in _state(pc) and _state(pc)["helper_sha256"] == SHA


@pytest.mark.parametrize("record", [None, "not json", "[]", json.dumps({**RECORD, "status": "not_installed"}),
                                    json.dumps({**RECORD, "sha256": "short"})])
def test_an_unreadable_record_is_not_known_and_never_not_there(pc, record):
    if record is None:
        pc.places.record.unlink()
    else:
        pc.places.record.write_text(record, encoding="utf-8")
    state = _state(pc)
    assert state["helper_build"] is None
    # A file that was read says it is broken; a file that is not there says nothing.
    assert state.get("install_record_broken") is (None if record is None else True)
    assert not {"helper_status_present", "helper_sha256", "helper_version", "update_result"} & set(state)
    # It still says so once when it starts, so the server knows this helper reports for itself ...
    pc([])
    assert len(pc.server.said) == 1
    # ... but a record that is being replaced later is waited for, not reported as empty.
    pc.places.record.write_text("half", encoding="utf-8")
    pc([])
    assert len(pc.server.said) == 1
    _record(pc, RECORD)
    pc([])
    assert pc.server.said[-1]["helper"]["helper_sha256"] == SHA


def test_missing_is_said_only_when_the_folder_could_be_looked_into(pc, monkeypatch):
    tasks = pc.windows / "System32" / "Tasks" / "Padiem"
    monkeypatch.setattr(report.sys, "platform", "linux")  # no registry: the file system alone
    (tasks / "PadiemUserSessionHelper").write_text("task", encoding="utf-8")
    state = _state(pc)
    assert state["task_present"] is True and state["updater_task_present"] is False
    assert state["updater_source_present"] is False
    real = os.scandir

    def hidden(path):
        if "Tasks" in str(path):
            raise PermissionError(13, "denied")
        return real(path)

    monkeypatch.setattr(report.os, "scandir", hidden)
    assert "updater_task_present" not in _state(pc)
    stat = os.stat

    def locked(path, *args, **kwargs):
        if "Tasks" in str(path) or "PadiemHelperUpdater" in str(path):
            raise PermissionError(13, "denied")
        return stat(path, *args, **kwargs)

    monkeypatch.setattr(report.os, "stat", locked)
    state = _state(pc)
    assert state["task_present"] is None
    assert not {"updater_task_present", "updater_source_present", "updater_source_sha256"} & set(state)


def test_the_updaters_file_is_said_by_its_digest_only(pc):
    pc.places.updater.parent.mkdir()
    pc.places.updater.write_bytes(b"updater bytes")
    state = _state(pc)
    assert state["updater_source_present"] is True
    assert state["updater_source_sha256"] == hashlib.sha256(b"updater bytes").hexdigest()


def test_one_report_at_a_time_and_a_slow_disk_never_holds_up_the_take(pc):
    waiting = []
    pc._start = waiting.append
    pc(["drives"])
    pc(["drives", "helper"])
    assert len(waiting) == 1 and pc.server.said == []
    waiting.pop()()
    pc(["drives"])
    assert len(waiting) == 1


def test_a_failure_in_the_report_ends_nothing(pc, caplog):
    def broken():
        raise RuntimeError("private text")

    pc._drives = broken
    pc(["drives"])
    pc(["helper"])
    assert "helper" in pc.server.said[-1]
    assert "RuntimeError" in caplog.text and "private text" not in caplog.text


def test_no_program_is_started(pc, monkeypatch):
    def refuse(*_args, **_kwargs):
        raise AssertionError("a program was started")

    monkeypatch.setattr(subprocess, "Popen", refuse)
    monkeypatch.setattr(os, "system", refuse)
    pc._drives = report.drive_list
    pc(["helper", "drives"])
    assert "helper" in pc.server.said[0]
    if sys.platform == "win32":
        assert pc.server.said[1]["drives"]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows drives")
def test_this_pcs_drives_are_listed_with_their_room():
    drives = report.drive_list()
    system = next(drive for drive in drives if drive["path"][0] == os.environ["SystemDrive"][0].upper())
    assert set(system) == {"path", "name", "kind", "free_bytes", "total_bytes"}
    assert system["kind"] == "fixed" and 0 < system["free_bytes"] < system["total_bytes"]


def test_the_take_loop_hands_over_what_the_server_wants_after_every_answer():
    import threading

    answers = [("job-less", ["helper"]), ("job-less", []), ("refused", None)]
    heard, stop = [], threading.Event()

    class Jobs:
        status_wanted = None

        def take(self):
            if not answers:
                stop.set()
                return "empty", None, None
            word, self.status_wanted = answers.pop(0)
            return ("refused" if word == "refused" else "again"), None, None

    class Door:
        def knock(self):
            return direct.CONNECTED and type("Knock", (), {"outcome": direct.CONNECTED})()

        def next_wait(self, _knock):
            return 0

        def heard(self):
            return None

        def let_go(self, usual):
            return usual

        def _note(self, *_args):
            return None

    helper = direct.DirectHelper(door=Door(), jobs=Jobs(), secret=b"x", limit=1, execute=lambda *_: None)
    helper.tell_status = heard.append
    helper.run(stop, wait=lambda _seconds: stop.is_set())
    assert heard[:2] == [["helper"], []]

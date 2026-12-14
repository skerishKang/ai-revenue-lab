"""#9124 direct command owner cancellation, including the pre-spawn fence.

Only test markers and child shells under pytest's temporary root are started.
No installed helper program or service is invoked.
"""
from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path

import pytest

from claw_connect import helper_direct_jobs as direct
from claw_connect import user_helper_service
from claw_connect.helper_door_client import DoorAnswer, HelperDoorClient
from claw_connect.helper_device_key import DeviceKey

DISPATCH = "dsp_" + "a" * 32
OTHER_DISPATCH = "dsp_" + "b" * 32
SEED = bytes(range(3, 35))
SECRET = b"c" * 64
pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="real Job Object cleanup needs Windows")


def _job(dispatch_id, command, *, cancel=True):
    material = {"shell": "powershell", "command": command, "cwd": None,
                "timeout_seconds": 0, "distro": None}
    return {"dispatch_id": dispatch_id, "kind": "command", "command_text": json.dumps(material),
            "read_only": False, "attempt": 1, "lease_until": int(time.time()) + 6,
            "expires_at": "2099-01-01T00:00:00Z",
            **({"cancel_poll_url": "https://chat.invalid/cancel", "cancel_token": "a" * 64}
               if cancel else {})}


def _marker_job(dispatch_id, marker, *, running=False):
    path = str(marker).replace("'", "''")
    if running:
        command = ("1..500 | ForEach-Object { [IO.File]::AppendAllText('%s', \"$($_)`r`n\", "
                   "[Text.UTF8Encoding]::new($false)); Start-Sleep -Milliseconds 20 }" % path)
    else:
        command = ("[IO.File]::WriteAllText('%s', 'run', [Text.UTF8Encoding]::new($false))" % path)
    return _job(dispatch_id, command)


def _tree_job(tmp_path):
    grandchild = tmp_path / "grandchild.ps1"
    child_log = tmp_path / "grandchild.log"
    parent_log = tmp_path / "parent.log"
    for path, name in ((grandchild, "grandchild.log"), (tmp_path / "parent.ps1", "parent.log")):
        log = str(tmp_path / name).replace("'", "''")
        path.write_text(
            "1..500 | ForEach-Object { [IO.File]::AppendAllText('%s', \"$($_)`r`n\", "
            "[Text.UTF8Encoding]::new($false)); Start-Sleep -Milliseconds 20 }\n" % log,
            encoding="utf-8")
    path = str(grandchild).replace("'", "''")
    command = (
        "$child = Start-Process -FilePath powershell.exe -ArgumentList "
        "'-NoProfile','-File','%s' -WindowStyle Hidden -PassThru; "
        "$child.Id | Out-Null; " % path
        + "1..500 | ForEach-Object { [IO.File]::AppendAllText('%s', \"$($_)`r`n\", "
          "[Text.UTF8Encoding]::new($false)); Start-Sleep -Milliseconds 20 }" % parent_log
    )
    return _job(DISPATCH, command), child_log, parent_log


class Reports:
    def __init__(self, cancel=None):
        self.final_bodies = []
        self.cancel_answers = {} if cancel is None else cancel
        self.cancel_calls = []
        self.cancel_counts = {}

    def report(self, dispatch_id, seq, body):
        decoded = json.loads(body)
        if decoded["kind"] != "final":
            return "accepted", seq + 1, None
        self.final_bodies.append(decoded)
        return ("accepted", seq + 1, None) if len(self.final_bodies) == 1 else ("released", None, None)

    def cancel(self, job):
        self.cancel_calls.append(job["dispatch_id"])
        answer = self.cancel_answers.get(job["dispatch_id"], False)
        if callable(answer):
            return answer(job)
        if isinstance(answer, list):
            index = self.cancel_counts.get(job["dispatch_id"], 0)
            self.cancel_counts[job["dispatch_id"]] = index + 1
            return answer[min(index, len(answer) - 1)]
        return answer


def start_run(job, reports, *, actual=True, execute=None):
    request = direct.build_request(job, SECRET) if actual else object()
    run = direct.JobRun(job, jobs=reports, execute=execute or direct._serve, request=request,
                        wait=lambda seconds: False, clock=lambda: int(time.time()))
    run.every = 0.03
    outcome = {}

    def work():
        outcome["word"] = run.run()

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    return run, thread, outcome


def wait_for(path, *, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists() and path.stat().st_size:
            return
        time.sleep(0.03)
    raise AssertionError("marker never appeared: " + str(path))


def test_cancel_before_the_child_starts_never_calls_popen(tmp_path, monkeypatch):
    spawned = []
    real_popen = user_helper_service.subprocess.Popen

    def record(*args, **kwargs):
        spawned.append(1)
        return real_popen(*args, **kwargs)

    monkeypatch.setattr(user_helper_service.subprocess, "Popen", record)
    reports = Reports({DISPATCH: True})
    run, thread, outcome = start_run(_marker_job(DISPATCH, tmp_path / "never.run"),
                                   reports)
    try:
        thread.join(timeout=15)
        assert not thread.is_alive() and outcome["word"] == "released"
        assert spawned == []
        assert not (tmp_path / "never.run").exists()
        final = reports.final_bodies[-1]
        assert (final["status"], final["exit_code"]) == ("cancelled", None)
        assert len(reports.final_bodies) == 2           # accepted final, then its released resend
        assert reports.cancel_calls == [DISPATCH]
    finally:
        run.stop.set()
        thread.join(timeout=10)


def test_owner_cancel_kills_child_and_grandchild_but_not_the_other_job(tmp_path):
    job, child_log, parent_log = _tree_job(tmp_path)
    other_log = tmp_path / "other.log"
    other = _marker_job(OTHER_DISPATCH, other_log, running=True)
    answers = {
        DISPATCH: [False, True],
        OTHER_DISPATCH: False,
    }
    cancel_counts = {DISPATCH: 0}
    child_observed = threading.Event()

    def cancel_first(_job):
        cancel_counts[DISPATCH] += 1
        # First successful poll is not cancellation; only the next verified stop stops.
        if cancel_counts[DISPATCH] == 1:
            return answers[DISPATCH][0]
        return child_observed.wait(timeout=15) and answers[DISPATCH][1]  # tier-limit-keep: 3 test cleanup bound

    reports = Reports({DISPATCH: cancel_first, OTHER_DISPATCH: False})
    first, first_thread, first_outcome = start_run(job, reports)
    second, second_thread, second_outcome = start_run(other, reports)
    try:
        wait_for(child_log)
        child_observed.set()
        first_thread.join(timeout=20)
        assert not first_thread.is_alive() and first_outcome["word"] == "released"
        final = reports.final_bodies[-1]
        assert (final["status"], final["exit_code"]) == ("cancelled", None)
        assert cancel_counts[DISPATCH] >= 2
        assert second_thread.is_alive(), "the owner's other direct job must still be running"
        child_before = child_log.read_bytes()
        parent_before = parent_log.read_bytes()
        other_before = other_log.stat().st_size
        time.sleep(0.2)
        assert child_log.read_bytes() == child_before
        assert parent_log.read_bytes() == parent_before
        assert other_log.stat().st_size > other_before
        second_thread.join(timeout=20)
        assert not second_thread.is_alive() and second_outcome["word"] == "released"
        other_final = reports.final_bodies[-1]
        assert (other_final["status"], other_final["exit_code"]) == ("ok", 0)
    finally:
        child_observed.set()
        first.stop.set()
        second.stop.set()
        first_thread.join(timeout=10)
        second_thread.join(timeout=10)


def test_failed_cancel_read_keeps_the_real_child_running_and_only_a_later_stop_kills_it(tmp_path):
    marker = tmp_path / "continued.log"
    observed = threading.Event()

    class GatedReports(Reports):
        def cancel(self, job):
            if self.cancel_calls.count(DISPATCH) >= 2:  # tier-limit-keep: 3 two non-stop replies before cancellation
                observed.wait(timeout=15)  # tier-limit-keep: 3 test cleanup bound
            return super().cancel(job)

    reports = GatedReports({DISPATCH: [False, False, True]})
    run, thread, outcome = start_run(_marker_job(DISPATCH, marker, running=True), reports)
    try:
        wait_for(marker)
        first = len(reports.cancel_calls)
        assert first <= 2, "the first transport failure must allow execution to continue"
        assert marker.stat().st_size > 0
        observed.set()
        thread.join(timeout=20)
        assert not thread.is_alive() and outcome["word"] == "released"
        assert reports.cancel_calls.count(DISPATCH) >= 3
        assert reports.final_bodies[-1]["status"] == "cancelled"
    finally:
        observed.set()
        run.stop.set()
        thread.join(timeout=10)


def test_cancel_read_transport_and_http_errors_are_not_owner_stop():
    calls = []

    def post(path, headers, body):
        calls.append(json.loads(body))
        sequence = len(calls)
        if sequence == 1:
            raise OSError("temporary transport failure")
        if sequence == 2:
            return DoorAnswer(503, {}, b'{"ok":true,"cancelled":true}')
        if sequence == 3:
            return DoorAnswer(200, {}, b'{"ok":true,"cancelled":false}')
        if sequence == 4:
            return DoorAnswer(200, {}, b'{broken json')
        return DoorAnswer(200, {}, b'{"ok":true,"cancelled":true}')

    key = DeviceKey(node="node//helper-direct-alpha", seed=SEED)
    door = HelperDoorClient(key=key, post=lambda *_: None, spread=lambda: 0.0)
    jobs = direct.JobsDoor(door=door, key=key, take_post=post, report_post=post)
    job = {"dispatch_id": DISPATCH, "cancel_poll_url": "https://chat.invalid/cancel", "cancel_token": "a" * 64}
    assert [jobs.cancel(job) for _ in range(5)] == [False, False, False, False, True]
    assert all(call == {"dispatch_id": DISPATCH, "token": "a" * 64} for call in calls)


def test_a_take_without_cancel_opt_in_keeps_the_legacy_fields_and_job_shape():
    marker = {"dispatch_id": DISPATCH, "attempt": 1, "lease_until": 1234, "kind": "command",
              "command_text": "{}", "operation": None, "read_only": False, "expires_at": "x"}
    assert set(marker) == direct._JOB_FIELDS

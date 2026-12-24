"""The helper asks once, waits at the door, and asks again at once when it is told to.

The door and the report inbox are stand-ins; the whole round against the real server is
apps/padiem-mesh-queue/tests/test_261224_helper_take_at_once.py.
"""
from __future__ import annotations

import http.client
import json
import threading

import pytest

from claw_connect import helper_direct_jobs as direct
from claw_connect import helper_door_client as door_client
from claw_connect.enrollment_http import DEFAULT_TIMEOUT_SECONDS
from claw_connect.helper_device_key import DeviceKey
from claw_connect.helper_direct_jobs import DirectHandle, DirectHelper, JobsDoor
from claw_connect.helper_door_client import DoorAnswer, HelperDoorClient

NOW = 1_765_000_000
KEY = DeviceKey(node="node//fixtureNodeAbcdef$@123456", seed=bytes(range(3, 35)))
MATERIAL = {"shell": "powershell", "command": "Write-Output '한글'", "cwd": None, "timeout_seconds": 0,
            "distro": None}
JOB = {"dispatch_id": "dsp_" + "c" * 32, "attempt": 1, "lease_until": NOW + 60, "kind": "command",
       "command_text": json.dumps(MATERIAL), "operation": None, "read_only": False,
       "expires_at": "2099-01-01T00:00:00Z"}


def answer(**body):
    return DoorAnswer(200, {}, json.dumps({"ok": True, "server_time": NOW, **body}).encode())


EMPTY, AGAIN = answer(job=None), answer(job=None, ask_again=True)


class Rig:
    """One helper whose door answers from a script; ``said`` is what happened, in order."""

    def __init__(self, *takes, execute=lambda request, sink: None):
        self.said, self.stop, self.takes = [], threading.Event(), list(takes)
        self.door = HelperDoorClient(key=KEY, post=self.knock, clock=lambda: NOW, spread=lambda: 0.0)
        jobs = JobsDoor(door=self.door, key=KEY, take_post=self.take, report_post=self.report)
        self.helper = DirectHelper(door=self.door, jobs=jobs, secret=b"f" * 64, limit=2, execute=execute)

    def knock(self, *_):
        self.said.append("knock")
        return answer(connected=True, pc="123456")

    def take(self, path, headers, body):
        self.said.append("ask")
        self.headers = headers
        reply = self.takes.pop(0)
        if not self.takes:
            self.stop.set()
        if isinstance(reply, Exception):
            raise reply
        return reply

    def report(self, *_):
        return answer(released=True)

    def run(self):
        def wait(seconds):
            self.said.append(seconds)
            return self.stop.is_set()

        self.helper.run(self.stop, wait=wait)
        return self.said


def test_every_ask_says_how_long_the_helper_waits():
    rig = Rig(EMPTY)
    rig.run()
    assert rig.headers["X-Padiem-Device-Wait"] == str(int(direct.HELD_TAKE)) == "20"


def test_told_to_ask_again_it_asks_without_a_pause():
    assert Rig(AGAIN, AGAIN, AGAIN).run() == ["knock", "ask", "ask", "ask"]


def test_a_job_after_waiting_is_followed_by_the_next_ask_at_once():
    assert Rig(AGAIN, answer(job=JOB), AGAIN).run() == ["knock", "ask", "ask", "ask"]


def test_an_older_server_is_asked_every_half_of_the_first_wait_as_before():
    assert Rig(EMPTY, EMPTY).run() == ["knock", "ask", direct.IDLE_TAKE, "ask", direct.IDLE_TAKE]
    assert direct.IDLE_TAKE == 30


@pytest.mark.parametrize("lost", [TimeoutError("slept"), ConnectionResetError("network changed")])
def test_a_wait_lost_on_the_way_is_followed_by_a_new_one_at_once(lost):
    assert Rig(lost, AGAIN).run() == ["knock", "ask", "knock", "ask"]


def test_a_full_minutes_budget_is_waited_out_at_the_same_door():
    limited = DoorAnswer(429, {"retry-after": "7"}, b"{}")
    assert Rig(limited, limited, AGAIN).run() == ["knock", "ask", 7, "ask", 7, "ask"]
    # Without a time the door said nothing to wait for: connect again, as before.
    assert Rig(DoorAnswer(429, {}, b"{}"), AGAIN).run() == ["knock", "ask", "knock", "ask"]


def test_the_waiting_connection_gets_the_wait_on_top_of_its_usual_time(monkeypatch):
    asked = []

    class Connection:
        def __init__(self, host, port, *, timeout, context):
            asked.append(timeout)
            raise OSError("no network in a test")

    monkeypatch.setattr(http.client, "HTTPSConnection", Connection)
    for options in ({}, {"waits": direct.HELD_TAKE}):
        with pytest.raises(OSError):
            door_client.https_post("door.invalid", **options)("/", {}, b"")
    assert asked == [DEFAULT_TIMEOUT_SECONDS, DEFAULT_TIMEOUT_SECONDS + 20]


def test_stopping_ends_the_running_jobs_without_waiting_for_the_door():
    running, ended, let_go = threading.Event(), threading.Event(), threading.Event()

    def execute(request, sink):
        sink.send({"status": "started"})
        running.set()
        if sink.stop.wait(10):
            ended.set()
        sink.send({"status": "cancelled", "exit_code": None})

    rig = Rig(answer(job=JOB), execute=execute)

    def take(path, headers, body, asks=[]):
        asks.append(1)
        if len(asks) == 1:
            return answer(job=JOB)
        let_go.wait(10)          # held at the door
        return EMPTY

    rig.helper.jobs._take_post = take
    thread = threading.Thread(target=rig.helper.run, args=(rig.stop,), daemon=True)
    thread.start()
    assert running.wait(5)
    stopping = threading.Thread(target=DirectHandle(rig.helper, thread, rig.stop).stop, daemon=True)
    stopping.start()
    try:
        assert ended.wait(3) and not let_go.is_set()
    finally:
        let_go.set()
    thread.join(5)
    assert not thread.is_alive()

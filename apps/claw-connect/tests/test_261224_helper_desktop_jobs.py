"""#9124 desktop: the helper says it runs screen steps, takes only well-formed ones and answers every one."""
from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
import threading

import pytest

from claw_connect import helper_direct_jobs as direct
from claw_connect.helper_desktop_jobs import (
    DESKTOP_OPT_IN_HEADER, MARKS_FOLDER, default_desktop_execute, step_runner,
)
from claw_connect.helper_door_client import DoorAnswer

JOB = {"dispatch_id": "dsp_" + "a" * 32, "attempt": 1, "lease_until": 1, "kind": "desktop", "command_text": None,
       "operation": None, "read_only": False, "expires_at": "2099-01-01T00:00:00Z",
       "cancel_poll_url": "https://chat.invalid/x", "cancel_token": "b" * 64}
TEXT = "비밀 글"
KEYS = {**JOB, "desktop_op": {"v": 1, "op": "keys", "combo": "ctrl+s"}}
TYPE = {**JOB, "desktop_text": TEXT, "desktop_op": {
    "v": 1, "op": "type", "chars": len(TEXT), "sha256": hashlib.sha256(TEXT.encode("utf-8")).hexdigest()}}


class Sink:
    def __init__(self):
        self.frames, self.stop = [], threading.Event()

    def send(self, frame):
        self.frames.append(frame)

    def header(self):
        raw = base64.b64decode(next(f for f in self.frames if f["status"] == "stdout")["data_b64"])
        return json.loads(raw[4:4 + int.from_bytes(raw[:4], "big")])


def _take(job, *, desktop):
    class Key:
        node, public_hex = "node//x", "c" * 64

        def sign(self, message):
            return b"s"

    class Door:
        def now(self):
            return 1

        def learn(self, *_):
            return None

    asked = []

    def post(path, headers, body):
        asked.append(headers)
        return DoorAnswer(200, {}, json.dumps({"ok": True, "job": job, "server_time": 1}).encode("utf-8"))

    door = direct.JobsDoor(door=Door(), key=Key(), take_post=post, report_post=post, desktop=desktop)
    return door.take(), asked[0]


@pytest.mark.parametrize("job", [KEYS, TYPE], ids=["keys", "type"])
def test_only_a_helper_that_says_so_takes_a_screen_step(job):
    (word, taken, _), headers = _take(job, desktop=True)
    assert (word, taken, headers[DESKTOP_OPT_IN_HEADER]) == ("job", job, "1")
    (word, taken, _), headers = _take(job, desktop=False)
    assert (word, taken) == ("refused", None) and DESKTOP_OPT_IN_HEADER not in headers


def test_a_step_is_done_with_the_jobs_own_stop_read_and_end():
    done = []

    class Jobs:
        def cancel_state(self, job):
            return "running" if job is TYPE else "unconfirmed"

    def execute(request, sink, *, confirm, expires):
        done.append((request.name, request.text, confirm(), expires))

    step_runner(execute, TYPE, jobs=Jobs(), expires=7)(None, Sink())
    assert done == [("type", TEXT, "running", 7)]


@pytest.mark.parametrize("job,expires", [
    ({**TYPE, "desktop_text": "다른 글"}, 7), ({**KEYS, "command_text": "x"}, 7),
    ({**KEYS, "desktop_op": {"v": 1, "op": "keys", "combo": "alt+ctrl+del"}}, 7), (KEYS, None)])
def test_a_step_that_cannot_be_read_is_answered_as_not_done(job, expires):
    sink = Sink()
    step_runner(lambda *_, **__: pytest.fail("not to be run"), job, jobs=None, expires=expires)(None, sink)
    assert [frame["status"] for frame in sink.frames] == ["started", "stdout", "ok"]
    assert sink.header()["result"]["termination"] == "not_executed" and TEXT not in str(sink.header())


def test_the_marks_live_beside_the_status_file_of_this_member(tmp_path):
    marks = default_desktop_execute(tmp_path / "Padiem" / direct.STATUS_NAME).keywords["marks"]
    assert marks._directory == Path(tmp_path / "Padiem" / MARKS_FOLDER)
    assert default_desktop_execute(None) is None                   # nowhere to keep a mark: no screen steps

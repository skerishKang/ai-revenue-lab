"""Real attached user commands must overlap and stop independently."""
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import sys
import threading
import time

import pytest

APP_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = APP_ROOT.parents[1]
for source in (APP_ROOT, REPO_ROOT / "apps" / "korean-ai-code-agent" / "src",
               REPO_ROOT / "packages" / "padiem-ai-core"):
    if str(source) not in sys.path:
        sys.path.insert(0, str(source))

from claw_connect import user_helper_service as service
from claw_connect import user_session_helper as helper
from claw_connect.user_command_admission import UserCommandAdmission
from claw_connect.user_command_attachment import CommandAttachments
from kagent.windows_job_object import windows_process_is_alive


pytestmark = pytest.mark.skipif(os.name != "nt", reason="requires real Windows Job Objects")


SECRET = b"concurrent-attachment-test"
SCOPE = "1" * 64
FIRST = "req_" + "a" * 32
SECOND = "req_" + "b" * 32
_CHILD = (
    "import os,time,sys;"
    "from pathlib import Path;"
    "Path(sys.argv[1]).write_text(str(os.getpid()));"
    "time.sleep(30)"
)
_SCRIPT = f"""
import subprocess, sys, time
from pathlib import Path
root = Path(sys.argv[1])
name = sys.argv[2]
(root / (name + '.started')).write_text(str(time.time()))
with (root / 'runs').open('a') as runs:
    runs.write(name + '\\n')
sys.stdout.buffer.write((name + '-output\\n').encode())
sys.stdout.buffer.flush()
if name == 'first' and (root / 'spawn-child').exists():
    subprocess.Popen([sys.executable, '-c', {_CHILD!r}, str(root / 'first.child.pid')])
deadline = time.monotonic() + 8
while not (root / (name + '.release')).exists() and time.monotonic() < deadline:
    time.sleep(.02)
if not (root / (name + '.release')).exists():
    raise SystemExit(91)
sys.stdout.buffer.write((name + '-finished\\n').encode())
sys.stdout.buffer.flush()
raise SystemExit(23 if name == 'first' else 7)
"""


def _wait_for(condition, timeout, failure):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(0.02)
    raise AssertionError(failure)


class Connection:
    def __init__(self, request):
        self.reader = io.BytesIO(service.encode_frame(request))
        self.read_exact = self.reader.read
        self.frames = []
        self.deadline = time.monotonic() + 12

    def write_all(self, raw):
        assert time.monotonic() < self.deadline, "the attachment did not finish"
        self.frames.append(json.loads(raw[4:]))

    def close(self):
        pass


class Pipe:
    def __init__(self, admission=None):
        self.command_lock = threading.Lock()
        self.jobs = CommandAttachments(admission=admission, command_lock=self.command_lock)
        self.guard = helper.ReplayGuard()

    def call(self, action, *, request_id, command):
        request = {
            "request_id": request_id, "shell": "cmd", "command": command,
            "nonce": "", "timeout_seconds": 0,
        }
        nonce = helper.request_nonce(SECRET, helper.parse_request(request))
        request["nonce"] = nonce
        material = "\n".join(("user-command-v1", action, SCOPE, nonce, "")).encode("ascii")
        request["job_control"] = {
            "action": action, "scope": SCOPE, "receipt": "",
            "proof": hmac.new(SECRET, material, hashlib.sha256).hexdigest(),
        }
        connection = Connection(request)
        service.handle_connection(
            connection, secret=SECRET, guard=self.guard,
            attachments=self.jobs, command_lock=self.command_lock,
            peer_verifier=lambda _: None,
        )
        return connection.frames


def _output(frames):
    return b"".join(base64.b64decode(frame["data_b64"]) for frame in frames
                    if frame["status"] == "stdout")


@pytest.fixture
def pipe(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "build_argv", lambda request: [
        sys.executable, "-c", _SCRIPT, str(tmp_path), request.command.removeprefix("echo "),
    ])
    monkeypatch.setattr(service, "HEARTBEAT_SECONDS", 0.1)
    instance = Pipe(UserCommandAdmission(tmp_path / "admission"))
    yield instance, tmp_path
    for name in ("first", "second"):
        (tmp_path / (name + ".release")).touch()
    cleanup = threading.Thread(target=instance.jobs.close, daemon=True)
    cleanup.start()
    cleanup.join(12)
    assert not cleanup.is_alive(), "the concurrent test jobs did not stop"


def test_attached_commands_run_side_by_side(pipe):
    instance, root = pipe
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(instance.call, "start", request_id=FIRST, command="echo first")
        second = pool.submit(instance.call, "start", request_id=SECOND, command="echo second")
        try:
            _wait_for(lambda: (root / "first.started").exists() and (root / "second.started").exists(),
                      6, "the second attached command never started beside the first")
            assert not first.done() and not second.done()
            first_started = float((root / "first.started").read_text())
            second_started = float((root / "second.started").read_text())
            assert abs(first_started - second_started) < 6
        finally:
            (root / "first.release").touch()
            (root / "second.release").touch()
        first_frames = first.result(timeout=10)
        second_frames = second.result(timeout=10)
    assert (first_frames[-1]["status"], first_frames[-1]["exit_code"]) == ("ok", 23)
    assert (second_frames[-1]["status"], second_frames[-1]["exit_code"]) == ("ok", 7)
    assert _output(first_frames) == b"first-output\nfirst-finished\n"
    assert _output(second_frames) == b"second-output\nsecond-finished\n"
    (root / "measurement.json").write_text(json.dumps({
        "first": {
            "started_at": first_started, "finished_at": time.time(),
            "output": _output(first_frames).decode(), "exit_code": first_frames[-1]["exit_code"],
        },
        "second": {
            "started_at": second_started, "finished_at": time.time(),
            "output": _output(second_frames).decode(), "exit_code": second_frames[-1]["exit_code"],
        },
    }))


def test_stop_ends_only_its_own_descendant(pipe):
    instance, root = pipe
    (root / "spawn-child").touch()
    with ThreadPoolExecutor(3) as pool:
        first = pool.submit(instance.call, "start", request_id=FIRST, command="echo first")
        second = pool.submit(instance.call, "start", request_id=SECOND, command="echo second")
        try:
            _wait_for(lambda: (root / "first.child.pid").exists() and (root / "second.started").exists(),
                      6, "both process trees did not start")
            child_pid = int((root / "first.child.pid").read_text())
            assert windows_process_is_alive(child_pid)
            stopped = instance.call("stop", request_id=FIRST, command="echo first")
            assert stopped[-1]["status"] == "cancelled"
            assert first.result(timeout=10)[-1]["status"] == "cancelled"
            _wait_for(lambda: not windows_process_is_alive(child_pid), 6, "the stopped descendant survived")
            assert not second.done()
        finally:
            (root / "first.release").touch()
            (root / "second.release").touch()
        second_frames = second.result(timeout=10)
    assert (second_frames[-1]["status"], second_frames[-1]["exit_code"]) == ("ok", 7)
    assert _output(second_frames) == b"second-output\nsecond-finished\n"


def test_shared_admission_rejects_second_helper_start(pipe):
    _instance, root = pipe
    directory = root / "admission"
    first = Pipe(UserCommandAdmission(directory))
    second = Pipe(UserCommandAdmission(directory))
    with ThreadPoolExecutor(1) as pool:
        running = pool.submit(first.call, "start", request_id=FIRST, command="echo first")
        try:
            _wait_for(lambda: (root / "first.started").exists(), 6, "the admitted command did not start")
            refused = second.call("start", request_id=FIRST, command="echo first")
            assert refused[-1]["status"] == "error"
            assert (root / "runs").read_text().splitlines() == ["first"]
        finally:
            (root / "first.release").touch()
        assert running.result(timeout=10)[-1]["exit_code"] == 23
    records = list(directory.glob("*.json"))
    assert len(records) == 1
    _wait_for(lambda: json.loads(records[0].read_text())["state"] == "failed",
              6, "the admission record did not settle")
    record = json.loads(records[0].read_text())
    assert (record["state"], record["exit_code"]) == ("failed", 23)


def test_simultaneous_helpers_share_one_start_fence(pipe, monkeypatch):
    _instance, root = pipe
    directory = root / "admission"
    first = Pipe(UserCommandAdmission(directory))
    second = Pipe(UserCommandAdmission(directory))
    original = UserCommandAdmission.fence_start
    barrier = threading.Barrier(2, timeout=6)

    def fenced(admission, request):
        barrier.wait()
        return original(admission, request)

    monkeypatch.setattr(UserCommandAdmission, "fence_start", fenced)
    with ThreadPoolExecutor(2) as pool:
        calls = []
        for helper_pipe in (first, second):
            calls.append(pool.submit(helper_pipe.call, "start", request_id=FIRST, command="echo first"))
        try:
            _wait_for(lambda: (root / "first.started").exists(), 6, "no admitted command started")
        finally:
            (root / "first.release").touch()
        results = [call.result(timeout=10)[-1] for call in calls]
    assert sorted(frame["status"] for frame in results) == ["error", "ok"]
    assert (root / "runs").read_text().splitlines() == ["first"]
    records = list(directory.glob("*.json"))
    assert len(records) == 1
    _wait_for(lambda: json.loads(records[0].read_text())["state"] == "failed",
              6, "the shared admission record did not settle")
    assert json.loads(records[0].read_text())["exit_code"] == 23


def test_terminal_frame_waits_for_admission_finish(pipe):
    _instance, root = pipe
    inner = UserCommandAdmission(root / "admission-order")
    entered = threading.Event()
    release = threading.Event()

    class BlockingAdmission:
        def admit(self, request):
            return inner.admit(request)

        def fence_start(self, request):
            return inner.fence_start(request)

        def record_started(self, request):
            inner.record_started(request)

        def finish(self, request, *, status, exit_code):
            entered.set()
            assert release.wait(6), "the admission finish was not released"
            inner.finish(request, status=status, exit_code=exit_code)

    attached = Pipe(BlockingAdmission())
    with ThreadPoolExecutor(1) as pool:
        running = pool.submit(attached.call, "start", request_id=FIRST, command="echo first")
        (root / "first.release").touch()
        try:
            assert entered.wait(6), "the command never reached admission finish"
            assert not running.done(), "the terminal frame preceded admission finish"
        finally:
            release.set()
        assert running.result(timeout=10)[-1]["exit_code"] == 23
    record = json.loads(next((root / "admission-order").glob("*.json")).read_text())
    assert (record["state"], record["exit_code"]) == ("failed", 23)


def test_missing_admission_runs_attached_commands_serially(pipe):
    _instance, root = pipe
    serial = Pipe()
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(serial.call, "start", request_id=FIRST, command="echo first")
        second = pool.submit(serial.call, "start", request_id=SECOND, command="echo second")
        try:
            _wait_for(lambda: (root / "first.started").exists(), 6, "the first command did not start")
            assert not (root / "second.started").exists()
        finally:
            (root / "first.release").touch()
            (root / "second.release").touch()
        _wait_for(lambda: (root / "second.started").exists(), 6, "the serial fallback did not continue")
        (root / "second.release").touch()
        assert first.result(timeout=10)[-1]["exit_code"] == 23
        assert second.result(timeout=10)[-1]["exit_code"] == 7

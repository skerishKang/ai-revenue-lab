"""A command waiting for the helper's legacy turn says "queued" instead of going quiet.

The SYSTEM client ends a connection that sends no frame (a first-frame window and a
15 second frame window), so a command that waited behind another one used to fail with
``user_helper_timeout: frame read deadline expired`` before it had started. These tests use a
fake connection and a runner double; no pipe or process is started. Every wait has a
bound and no test imports another test.
"""
from __future__ import annotations

import json
import struct
import sys
import threading
import time

import pytest

from claw_connect import user_helper_service as service
from claw_connect import user_session_helper as helper

SECRET = b"deployment-secret-for-queued-frames"
REQUEST_ID = "req_" + "9" * 32
BOUND = 8.0

if sys.platform != "win32":
    @pytest.fixture(autouse=True)
    def _fake_system_executables(monkeypatch):
        fake = "/fake-padiem-system32"
        monkeypatch.setattr(helper, "system_executable", lambda name: fake + "/" + name)
        monkeypatch.setattr(helper, "windows_powershell_executable",
                            lambda: fake + "/WindowsPowerShell/v1.0/powershell.exe")
        yield


class Runner:
    def __init__(self):
        self.calls = []

    def __call__(self, argv, cwd, timeout_seconds):
        self.calls.append(list(argv))
        return 0, b"turn-done\n", b""


class Connection:
    """One pipe connection over an in-memory request; records every frame written."""

    def __init__(self, *, leave_after_frames=None):
        request = helper.parse_request({
            "request_id": REQUEST_ID, "nonce": "", "shell": "powershell",
            "command": "Write-Output turn-done", "timeout_seconds": 30,
            "cwd": None, "distro": None,
        })
        signed = dict(request_id=request.request_id, nonce=helper.request_nonce(SECRET, request),
                      shell=request.shell, command=request.command,
                      timeout_seconds=request.timeout_seconds, cwd=request.cwd, distro=request.distro)
        body = json.dumps(signed).encode("utf-8")
        self._incoming = struct.pack(">I", len(body)) + body
        self._offset = 0
        self._lock = threading.Lock()
        self.frames = []
        self.closed = False
        self._leave_after = leave_after_frames

    def read_exact(self, size):
        chunk = self._incoming[self._offset:self._offset + size]
        self._offset += len(chunk)
        return chunk

    def write_all(self, raw):
        with self._lock:
            self.frames.append(json.loads(raw[4:]))

    def peer_closed(self):
        with self._lock:
            return self._leave_after is not None and len(self.frames) >= self._leave_after

    def close(self):
        self.closed = True

    def statuses(self):
        with self._lock:
            return [(frame["status"], bool(frame.get("queued"))) for frame in self.frames]


def _serve(connection, lock, runner):
    outcome = []
    thread = threading.Thread(target=lambda: outcome.append(service.handle_connection(
        connection, secret=SECRET, guard=helper.ReplayGuard(), runner=runner,
        command_lock=lock, peer_verifier=lambda _connection: None)), daemon=True)
    thread.start()
    return thread, outcome


def _wait_until(condition, failure):
    deadline = time.monotonic() + BOUND
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(0.01)
    raise AssertionError(failure)


@pytest.fixture(autouse=True)
def _fast_heartbeat(monkeypatch):
    monkeypatch.setattr(service, "HEARTBEAT_SECONDS", 0.05)


def test_a_command_waiting_for_its_turn_says_queued_then_starts_and_finishes():
    lock = threading.Lock()
    lock.acquire()  # another command is running on this helper
    connection, runner = Connection(), Runner()
    thread, outcome = _serve(connection, lock, runner)
    try:
        _wait_until(lambda: connection.statuses().count(("running", True)) >= 3,
                    "the waiting command never said it was queued")
        assert runner.calls == []
        assert all(status == ("running", True) for status in connection.statuses())
    finally:
        lock.release()
    thread.join(BOUND)
    assert not thread.is_alive() and outcome == ["served"]
    statuses = connection.statuses()
    first_start = statuses.index(("started", False))
    assert set(statuses[:first_start]) == {("running", True)}
    assert statuses[-1] == ("ok", False)
    beats = [frame["heartbeat"] for frame in connection.frames if frame.get("queued")]
    assert beats == list(range(1, len(beats) + 1))
    assert {frame["request_id"] for frame in connection.frames} == {REQUEST_ID}
    assert len(runner.calls) == 1


def test_a_free_turn_sends_no_queued_frame():
    connection, runner = Connection(), Runner()
    thread, outcome = _serve(connection, threading.Lock(), runner)
    thread.join(BOUND)
    assert not thread.is_alive() and outcome == ["served"]
    assert ("running", True) not in connection.statuses()
    assert connection.statuses()[0] == ("started", False)


def test_a_client_that_leaves_while_queued_starts_nothing_and_takes_no_turn():
    lock = threading.Lock()
    lock.acquire()
    connection, runner = Connection(leave_after_frames=2), Runner()
    thread, outcome = _serve(connection, lock, runner)
    try:
        thread.join(BOUND)
        assert not thread.is_alive() and outcome == ["refused"]
        assert runner.calls == []
    finally:
        lock.release()
    assert lock.acquire(blocking=False), "the leaving client must not keep the turn"


def test_a_client_that_is_already_gone_gets_no_frame_at_all():
    # The line is told "queued" only while the client is still there to hear it.
    lock = threading.Lock()
    lock.acquire()
    connection, runner = Connection(leave_after_frames=0), Runner()
    thread, outcome = _serve(connection, lock, runner)
    try:
        thread.join(BOUND)
        assert not thread.is_alive() and outcome == ["refused"]
        assert connection.frames == [] and runner.calls == []
    finally:
        lock.release()


def test_a_plain_context_manager_lock_still_serves():
    class Plain:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    connection, runner = Connection(), Runner()
    thread, outcome = _serve(connection, Plain(), runner)
    thread.join(BOUND)
    assert not thread.is_alive() and outcome == ["served"] and len(runner.calls) == 1

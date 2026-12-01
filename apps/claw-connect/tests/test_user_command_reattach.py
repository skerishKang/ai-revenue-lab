"""Exercise the authenticated pipe handler across independent connections."""
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import hmac
import io
import json
import sys
import threading
import time

import pytest

from claw_connect import user_helper_service as service
from claw_connect import user_session_helper as helper
from claw_connect.user_command_attachment import CommandAttachments


SECRET = b"attachment-test"
SCOPE = "1" * 64


class Connection:
    def __init__(self, request, cut):
        self.reader = io.BytesIO(service.encode_frame(request))
        self.read_exact = self.reader.read
        self.frames = []
        self.cut = cut
        self.deadline = time.monotonic() + 9

    def write_all(self, raw):
        assert time.monotonic() < self.deadline, "the attachment did not finish"
        frame = json.loads(raw[4:])
        if frame["status"] == self.cut:
            raise BrokenPipeError
        self.frames.append(frame)

    def close(self):
        pass


class Pipe:
    def __init__(self):
        self.jobs = CommandAttachments()
        self.guard = helper.ReplayGuard()
        self.command_lock = threading.Lock()
        self.request = {"request_id": "req_" + "6" * 32, "shell": "cmd", "command": "echo test",
                        "nonce": "", "timeout_seconds": 0}

    def call(self, action, *, cut=None, scope=SCOPE, receipt="", command=None, forged=False):
        request = self.request.copy()
        if command:
            request["command"] = command
        nonce = helper.request_nonce(SECRET, helper.parse_request(request))
        request["nonce"] = nonce
        material = "\n".join(("user-command-v1", action, scope, nonce, receipt)).encode("ascii")
        request["job_control"] = {
            "action": action, "scope": scope, "receipt": receipt,
            "proof": "0" * 64 if forged else hmac.new(SECRET, material, hashlib.sha256).hexdigest(),
        }
        connection = Connection(request, cut)
        try:
            service.handle_connection(connection, secret=SECRET, guard=self.guard,
                                      attachments=self.jobs, command_lock=self.command_lock,
                                      peer_verifier=lambda _: None)
        except BrokenPipeError:
            assert cut is not None
        return connection.frames


@pytest.fixture
def pipe(tmp_path, monkeypatch):
    # The subprocess owns the counter and exit code. Its wait also expires if
    # the test fails before releasing it. Only platform-specific argv is supplied.
    script = """
import pathlib, sys, time
root = pathlib.Path(sys.argv[1])
with (root / 'runs').open('a') as runs:
    runs.write('run\\n')
sys.stdout.buffer.write(b'first\\n')
sys.stdout.buffer.flush()
deadline = time.monotonic() + 7
while not (root / 'release').exists() and time.monotonic() < deadline:
    time.sleep(.02)
sys.stdout.buffer.write(b'last\\n')
sys.stderr.buffer.write(b'err\\n')
sys.exit(23)
"""
    monkeypatch.setattr(service, "build_argv", lambda _: [sys.executable, "-c", script, str(tmp_path)])
    monkeypatch.setattr(service, "HEARTBEAT_SECONDS", 0.1)
    instance = Pipe()
    yield instance
    (tmp_path / "release").touch()
    cleanup = threading.Thread(target=instance.jobs.close, daemon=True)
    cleanup.start()
    cleanup.join(9)
    assert not cleanup.is_alive(), "the test job did not stop"


@pytest.mark.parametrize("cut", ["started", "stdout"])
def test_loss_reattaches_to_one_real_exit_and_replays_both_streams(pipe, tmp_path, cut):
    pipe.call("start", cut=cut)
    with ThreadPoolExecutor(2) as pool:
        again = pool.submit(pipe.call, "start")
        reader = pool.submit(pipe.call, "attach")
        (tmp_path / "release").touch()
        for frames in (again.result(timeout=10), reader.result(timeout=10)):
            last = frames[-1]
            assert (last["status"], last["exit_code"]) == ("ok", 23)
            for stream, expected in (("stdout", b"first\nlast\n"), ("stderr", b"err\n")):
                assert b"".join(base64.b64decode(f["data_b64"]) for f in frames
                                if f["status"] == stream) == expected
    assert (tmp_path / "runs").read_text().splitlines() == ["run"]
    assert pipe.jobs.awaiting_delivery()
    assert pipe.call("ack", receipt="a" * 32)[-1]["status"] == "error"
    assert pipe.call("ack", receipt=last["job_receipt"])[-1]["status"] == "acknowledged"
    assert not pipe.jobs.awaiting_delivery()


def test_stop_after_disconnect_is_terminal_and_never_starts_again(pipe, tmp_path):
    pipe.call("start", cut="stdout")
    stop = pipe.call("stop")[-1]
    assert stop["status"] == "cancelled"
    assert pipe.call("attach")[-1] == stop
    assert pipe.call("ack", receipt=stop["job_receipt"])[-1]["status"] == "acknowledged"
    assert pipe.call("start")[-1] == stop
    assert (tmp_path / "runs").read_text().splitlines() == ["run"]


def test_unknown_read_cannot_start_and_other_attempt_cannot_read_or_stop(pipe, tmp_path):
    assert pipe.call("attach")[-1]["status"] == "error"
    assert pipe.call("start", forged=True)[-1]["status"] == "error"
    assert not (tmp_path / "runs").exists()
    pipe.call("start", cut="stdout")
    for op in ("attach", "stop", "start"):
        assert pipe.call(op, scope="2" * 64)[-1]["status"] == "error"
        assert pipe.call(op, command="echo changed")[-1]["status"] == "error"
    (tmp_path / "release").touch()
    assert pipe.call("attach")[-1]["exit_code"] == 23
    assert (tmp_path / "runs").read_text().splitlines() == ["run"]

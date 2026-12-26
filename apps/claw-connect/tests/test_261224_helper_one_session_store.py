"""#9124: the pipe and the direct path keep their sessions in one store, and it is closed once.

The real service entry point, the real serve loop and the real store; only the program behind a
session, the pipe and the direct path's start are stand-ins.
"""
from __future__ import annotations

import base64
import json
import sys
import threading
import time
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[1]
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

from claw_connect import helper_install_startup as startup  # noqa: E402
from claw_connect import helper_direct_settings as settings  # noqa: E402
from claw_connect import user_helper_service as service  # noqa: E402
from claw_connect import user_helper_update_signal as signal  # noqa: E402
from claw_connect import user_session_manager as sessions  # noqa: E402
from claw_connect.user_session_helper import parse_request, request_nonce  # noqa: E402

SECRET = b"0" * 64


class Program:
    """A session's program that says what is done to it."""

    name = "pipe"
    made: list = []

    def __init__(self, argv, cwd, *, on_output, on_exit, **_):
        self.asked, self._on_exit = [], on_exit
        on_output("ready\n")
        Program.made.append(self)

    def terminate(self):
        self.asked.append("terminate")
        self._on_exit(1)

    def close(self):
        self.asked.append("close")


@pytest.fixture()
def store(monkeypatch):
    Program.made = []
    made = []
    real = sessions.SessionManager

    def build():
        made.append(real(argv_builder=lambda *_a, **_k: ["x"], backends={"pipe": Program}, settle_ms=0,
                         reaper_interval=None))
        return made[-1]

    monkeypatch.setattr(service, "SessionManager", build)
    return made


def _number(digit):
    return "req_" + digit * 32


def _start(manager, digit="1"):
    return manager.handle({"v": 1, "op": "start", "wait_ms": 0}, request_id=_number(digit), cwd=str(APP))


class Pipe:
    """A client on the pipe: one framed request, one framed answer."""

    def __init__(self, document, digit="2", cwd=None):
        payload = {"request_id": _number(digit), "nonce": "", "shell": "session", "cwd": cwd,
                   "command": base64.b64encode(json.dumps(document).encode()).decode(), "timeout_seconds": 0, "distro": None}
        payload["nonce"] = request_nonce(SECRET, parse_request(payload))
        self._bytes, self.answer = service.encode_frame(payload), b""

    def read_exact(self, size):
        part, self._bytes = self._bytes[:size], self._bytes[size:]
        return part

    def write_all(self, data):
        self.answer += data

    def close(self):
        pass

    def header(self):
        frame = json.loads(self.answer[4:])
        return json.loads(base64.b64decode(frame["stdout_b64"]).split(b"\n", 1)[0])


def _run_helper(monkeypatch, tmp_path, *, accept, update=lambda: False, stopped=None):
    """The helper's own main with a listener of this test; ``accept(turn, store)`` is one wait for a client."""
    secret, seen, turn = tmp_path / "helper.secret", {}, [0]
    secret.write_bytes(SECRET)
    serve = service.serve_pipe

    class Direct:
        def stop(self):
            if stopped is not None:
                stopped(seen["direct"])

    def watch(**given):
        seen["direct"] = given["sessions"]
        return Direct()

    class Listener:
        def accept(self, _seconds):
            turn[0] += 1
            return accept(turn[0], seen["direct"])

    def serve_here(**given):
        seen["pipe"] = given["sessions"]
        return serve(**{**given, "listener": Listener(), "announce_ready": None, "update_requested": update,
                        "peer_verifier": lambda _connection: None})

    monkeypatch.setattr(startup, "watch_helper_path", watch)
    monkeypatch.setattr(service, "serve_pipe", serve_here)
    monkeypatch.setattr(signal, "announce_ready", lambda: None)
    seen["code"] = service.main(["--device-id", "fixture-device", "--secret-file", str(secret), "--max-requests",
                                 str(seen.get("most", 1))])
    return seen


def test_a_session_of_the_direct_path_is_read_over_the_pipe_and_closed_once(monkeypatch, tmp_path, store):
    client = []

    def accept(_turn, manager):
        assert _start(manager).ok                        # what the direct path opened
        client.append(Pipe({"v": 1, "op": "read", "session": "1" * 32}))
        return client[0]

    seen = _run_helper(monkeypatch, tmp_path, accept=accept)
    assert seen["code"] == 0 and len(store) == 1 and seen["direct"] is seen["pipe"] is store[0]
    header = client[0].header()
    assert header["ok"] is True and header["session"] == "1" * 32 and header["end_offset"] > 0
    assert Program.made[0].asked == ["terminate", "close"]
    store[0].shutdown()                                  # once more changes nothing
    assert Program.made[0].asked == ["terminate", "close"]


def test_sessions_end_only_after_the_direct_path_stopped(monkeypatch, tmp_path, store):
    at_stop = []

    def accept(_turn, manager):
        _start(manager)
        return Pipe({"v": 1, "op": "status"})

    _run_helper(monkeypatch, tmp_path, accept=accept, stopped=lambda manager: at_stop.append(
        (manager.has_live_sessions(), list(Program.made[0].asked))))
    assert at_stop == [(True, [])] and Program.made[0].asked == ["terminate", "close"]


@pytest.mark.parametrize("way", ["direct", "pipe"])
def test_the_update_waits_for_a_session_whichever_way_opened_it(monkeypatch, tmp_path, store, way):
    asked, lived = [], []

    def accept(turn, manager):
        asked.append(turn)
        if turn == 1:
            if way == "pipe":
                return Pipe({"v": 1, "op": "start", "wait_ms": 0}, digit="1", cwd=str(APP))
            assert _start(manager).ok
        elif manager.has_live_sessions():
            lived.append(turn)
            if len(lived) == 4:
                manager.handle({"v": 1, "op": "stop", "session": "1" * 32}, request_id=_number("9"))
        time.sleep(0.01)
        assert turn < 1000, "the helper never stopped"
        return None

    monkeypatch.setattr(service, "production_admission", lambda: None)
    real = service.main
    monkeypatch.setattr(service, "main", lambda argv: real(argv[:4]))       # no bound on the requests
    late = []
    seen = _run_helper(monkeypatch, tmp_path, accept=accept, update=lambda: bool(asked) and (
        way == "direct" or bool(Program.made)), stopped=lambda manager: late.append(_start(manager, "3").header))
    assert seen["code"] == 0 and len(lived) == 4         # asked to stop all the while, it stayed until the end
    assert len(Program.made) == 1 and Program.made[0].asked == ["terminate", "close"]
    # The direct path still ran for a moment after the decision; a start then is refused, not cut off.
    assert (late[0]["ok"], late[0]["code"]) == (False, "pc_session_start_failed")


def test_a_start_is_either_waited_for_or_refused(store):
    """Starts and the decision at the same moment: never a session the decision did not see."""
    for _ in range(50):
        manager, ready, answers = service.SessionManager(), threading.Barrier(2), []

        def begin():
            ready.wait()
            answers.append(_start(manager).ok)

        thread = threading.Thread(target=begin)
        thread.start()
        ready.wait()
        closed = manager.close_when_idle()
        thread.join(10)
        assert closed is not answers[0]
        manager.shutdown()


def test_the_start_up_hands_the_store_to_the_direct_path(monkeypatch, tmp_path):
    from claw_connect import helper_direct_jobs

    given, manager = [], object()
    (tmp_path / settings.SETTINGS_NAME).write_bytes(b"{}")
    monkeypatch.setattr(helper_direct_jobs, "start_direct_helper", lambda **named: given.append(named["sessions"]))
    watcher = startup.watch_helper_path(device_id="d", secret_file=str(tmp_path / "helper.secret"), secret=SECRET,
                                        sessions=manager)
    watcher.stop()
    assert given == [manager]

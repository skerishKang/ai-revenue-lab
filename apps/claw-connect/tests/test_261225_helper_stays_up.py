"""The helper stays up when its pipe fails, and says in one line why it ended when it does end.

A helper on a busy PC once ended with code 2 while three commands were running: a client had connected to the
pipe and left again before the helper looked, Windows answered 232 to the next look, and the loop took that for
its end. Real serve loop and real direct loop; pipes have names of their own, nothing installed is touched.
"""
from __future__ import annotations

import ctypes
import re
import sys
import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from claw_connect import helper_exit_note as notes
from claw_connect import helper_install_startup as startup
from claw_connect import user_helper_service as service
from claw_connect import user_helper_update_signal as signal
from claw_connect.user_session_helper import UserHelperError
from test_9124_helper_direct_jobs import _frames, _ok_frames
from test_261224_helper_free_place import Pc, _until

on_windows = pytest.mark.skipif(sys.platform != "win32", reason="named pipes exist on Windows only")


class Sessions:
    def close_when_idle(self):
        return True

    def shutdown(self):
        pass


class Listener:
    """A pipe that fails the first ``times`` looks, then hands out what it is given."""

    def __init__(self, times, clients=()):
        self.times, self.clients, self.looks = times, list(clients), []

    def accept(self, _seconds):
        self.looks.append(time.monotonic())
        if len(self.looks) <= self.times:
            raise UserHelperError("user_helper_refused", "the pipe accept failed (winerr=1450)")
        time.sleep(0.005)
        return self.clients.pop(0) if self.clients else None


class Loop:
    """The real serve loop on a thread of its own."""

    def __init__(self, listener, **given):
        self.end, self.stats = threading.Event(), None
        given = {"sessions": Sessions(), "should_stop": self.end.is_set, **given}
        self.thread = threading.Thread(target=self._run, args=(listener, given), daemon=True)

    def _run(self, listener, given):
        self.stats = service.serve_pipe(device_id="fixture", secret=b"fixture", listener=listener, **given)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_exc):
        self.end.set()
        self.thread.join(15)
        assert not self.thread.is_alive()


@pytest.fixture()
def quick(monkeypatch):
    monkeypatch.setattr(service, "ACCEPT_POLL_SECONDS", 0.01)


@pytest.mark.parametrize("times", [1, 10, 10 ** 6], ids=["once", "ten-times", "always"])
def test_the_direct_path_and_its_three_commands_go_on_while_the_pipe_fails(quick, monkeypatch, times):
    go_on, started = threading.Event(), []

    def execute(request, sink):
        started.append(request)
        assert go_on.wait(15)
        _frames(*_ok_frames())(request, sink)

    if times == 10:
        monkeypatch.setattr(service, "ACCEPT_POLL_SECONDS", 0.001)
    listener = Listener(times)
    with Pc(4, limit=3, execute=execute) as pc, Loop(listener) as loop:
        pc.kept.set()
        _until(lambda: len(started) == 3, "three commands running")
        _until(lambda: len(listener.looks) > (times if times <= 10 else 5), "the pipe looked at again")
        assert loop.thread.is_alive() and pc.thread.is_alive()
        go_on.set()
        _until(lambda: pc.helper.finished == 4, "the three, and one more taken while the pipe fails")
        finals = [one[0] for one in pc.seen if one[2] == "final"]
        assert len(set(finals)) == 4 and len(started) == 4          # each ran once
        assert loop.thread.is_alive()
    assert loop.stats.ended == "stopped" and "winerr=1450" in loop.stats.last_error


def test_three_commands_of_the_pipe_itself_go_on_while_it_fails(quick, monkeypatch):
    go_on, running = threading.Event(), []

    def serve(connection, **_given):
        running.append(connection)
        assert go_on.wait(15)
        return "served"

    monkeypatch.setattr(service, "handle_connection", serve)

    class Later(Listener):
        def accept(self, seconds):
            if self.clients:
                return self.clients.pop(0)
            return super().accept(seconds)

    listener = Later(10 ** 6, clients=["a", "b", "c"])
    with Loop(listener) as loop:
        _until(lambda: len(running) == 3 and len(listener.looks) > 3, "three running beside a failing pipe")
        go_on.set()
    assert (loop.stats.served, loop.stats.refused) == (3, 0)


def test_the_pauses_grow_and_a_stop_is_heard_in_one(monkeypatch):
    slept, now = [], [0.0]
    monkeypatch.setattr(service, "time", SimpleNamespace(
        monotonic=lambda: now[0], sleep=lambda s: (slept.append(s), now.__setitem__(0, now[0] + s))))

    class Dead:
        looks = []

        def accept(self, _seconds):
            self.looks.append(now[0])
            raise UserHelperError("user_helper_refused", "")

    service.serve_pipe(device_id="fixture", secret=b"fixture", listener=Dead(), sessions=Sessions(),
                       should_stop=lambda: now[0] > 200)
    gaps = [round(b - a, 1) for a, b in zip(Dead.looks, Dead.looks[1:])]
    assert gaps[:4] == [0.5, 1, 1.5, 2] and gaps == sorted(gaps) and set(gaps[9:]) == {service.HEARTBEAT_SECONDS}
    assert max(slept) <= 0.5            # a stop or an update waits no longer than this


@pytest.mark.parametrize("broken", [OSError("no"), MemoryError()], ids=["os-error", "memory"])
def test_any_failure_of_the_pipe_or_the_loops_own_questions_is_survived(quick, broken):
    class Odd(Listener):
        def accept(self, seconds):
            if len(self.looks) < 2:
                self.looks.append(0)
                raise broken
            return super().accept(seconds)

    def ask():
        raise broken

    listener = Odd(0)
    with Loop(listener, update_requested=ask, announce_ready=ask) as loop:
        _until(lambda: len(listener.looks) > 5, "the loop goes on")
    assert loop.stats.last_error == type(broken).__name__


def test_a_client_is_answered_when_no_thread_can_be_started(quick, monkeypatch):
    monkeypatch.setattr(service, "handle_connection", lambda connection, **_: "served")
    real = threading.Thread

    class NoThread(real):
        def start(self):
            if self.name == "padiem-helper-connection":
                raise RuntimeError("can't start new thread")
            super().start()

    listener = Listener(0, clients=["a", "b"])
    loop = Loop(listener)
    monkeypatch.setattr(service.threading, "Thread", NoThread)
    with loop:
        _until(lambda: len(listener.looks) > 4, "both answered")
    assert loop.stats.served == 2


# -- the real pipe -------------------------------------------------------------------------------------------
def _device():
    return "dev_261225_" + uuid.uuid4().hex


def _client(device):
    kernel = service._kernel32()
    handle = kernel.CreateFileW("\\\\.\\pipe\\" + service.pipe_name(device), 0xC0000000, 0, None, 3, 0, None)
    return kernel, None if service._is_invalid_handle(handle) else handle


@on_windows
def test_clients_that_leave_before_they_are_taken_do_not_end_the_helper(monkeypatch):
    device, taken = _device(), []
    listener = service.WindowsPipeListener(device)
    for _ in range(3):                                   # gone before the helper looks, one after another
        kernel, handle = _client(device)
        kernel.CloseHandle(handle)
        assert listener.accept(0.05) is None and listener._live == 1
    monkeypatch.setattr(service, "handle_connection",
                        lambda connection, **_: (taken.append(connection.read_exact(4)), connection.close(), "served")[-1])
    with Loop(listener) as loop:
        for _ in range(200):
            kernel, handle = _client(device)
            if handle:
                kernel.CloseHandle(handle)
        kernel, handle = _client(device)
        while handle is None:
            time.sleep(0.01)
            kernel, handle = _client(device)
        assert kernel.WriteFile(handle, b"ping", 4, ctypes.byref(ctypes.c_ulong(0)), None)
        _until(lambda: b"ping" in taken, "a client that stays")
        kernel.CloseHandle(handle)
    listener.close()
    assert loop.stats.ended == "stopped" and loop.stats.last_error == "" and listener._live == 0


@on_windows
def test_a_pipe_that_could_not_be_opened_is_opened_again_as_the_first_of_its_name(quick):
    device = _device()
    listener = service.WindowsPipeListener(device)
    real, left, modes = listener._kernel, [3], []

    class Kernel:
        def __getattr__(self, name):
            return getattr(real, name)

        def ConnectNamedPipe(self, *given):              # what a PC short of memory answers
            if left[0] == 3:
                left[0] -= 1
                ctypes.set_last_error(1450)
                return 0
            return real.ConnectNamedPipe(*given)

        def CreateNamedPipeW(self, name, mode, *rest):
            modes.append(mode)
            if left[0]:
                left[0] -= 1
                return -1
            return real.CreateNamedPipeW(name, mode, *rest)

    listener._kernel = Kernel()
    with Loop(listener):
        _until(lambda: len(modes) == 3 and listener._live == 1, "the pipe is there again")
        assert all(mode & service._FILE_FLAG_FIRST_PIPE_INSTANCE for mode in modes)
    listener.close()


# -- an update, and the end ----------------------------------------------------------------------------------
def test_an_update_waits_for_the_commands_of_the_direct_path_and_then_ends_as_before(quick):
    go_on, started = threading.Event(), []

    def execute(request, sink):
        started.append(request)
        assert go_on.wait(15)
        _frames(*_ok_frames())(request, sink)

    with Pc(3, limit=3, execute=execute) as pc:
        watcher = startup.DirectPathWatcher(device_id="fixture", secret_file=None, secret=b"x", interval=60,
                                            starter=lambda **_: SimpleNamespace(helper=pc.helper, stop=lambda: None))
        _until(lambda: len(started) == 3, "three commands running")
        listener = Listener(0)
        with Loop(listener, update_requested=lambda: True, still_working=watcher.working) as loop:
            _until(lambda: len(listener.looks) > 5, "the update waits")
            assert watcher.working() and loop.thread.is_alive()
            go_on.set()
            loop.thread.join(15)                         # told, though nobody kept the results yet
            assert loop.stats is not None and loop.stats.ended == "update"
        assert [one[2] for one in pc.seen].count("final") >= 3
        watcher.stop()


def test_a_watcher_without_a_running_path_is_not_working():
    watcher = startup.DirectPathWatcher(device_id="fixture", secret_file=None, secret=b"x", interval=60,
                                        starter=lambda **_: None)
    assert watcher.working() is False
    watcher.stop()


class Main:
    """The helper's own main, with what it starts replaced; ``said`` is what it left as its last word."""

    def __init__(self, monkeypatch, tmp_path, *, serve=None, update=False, secret=b"0" * 64):
        self.said, self.events, self.device = [], [], _device()
        file = tmp_path / "helper.secret"
        if secret is not None:
            file.write_bytes(secret)
        monkeypatch.setattr(service, "SessionManager", Sessions)
        monkeypatch.setattr(signal, "update_requested", lambda: update)
        monkeypatch.setattr(startup, "watch_helper_path", lambda **_: self.events.append("direct") or SimpleNamespace(
            stop=lambda: self.events.append("direct stopped")))
        monkeypatch.setattr(service, "serve_pipe", serve or (lambda **_: service.ServeStats(ended="update")))
        self.arguments = ["--device-id", self.device, "--secret-file", str(file)]

    def run(self):
        return service.main(self.arguments, note=lambda *said: self.said.append(said))


def test_why_it_ended_is_said_in_one_word(monkeypatch, tmp_path):
    ends = Main(monkeypatch, tmp_path)
    assert ends.run() == 0 and ends.said == [("update", 0)] and ends.events == ["direct", "direct stopped"]
    failed_before = Main(monkeypatch, tmp_path, serve=lambda **_: service.ServeStats(ended="update", last_error="x"))
    assert failed_before.run() == 0                      # a pipe that failed on the way is not the end's reason
    (tmp_path / "empty").mkdir()
    no_secret = Main(monkeypatch, tmp_path / "empty", secret=None)
    assert no_secret.run() == 2 and no_secret.said == [("secret_unusable", 2)] and no_secret.events == []


def test_a_helper_started_during_an_update_leaves_before_it_starts_anything(monkeypatch, tmp_path):
    early = Main(monkeypatch, tmp_path, update=True)
    assert early.run() == 0 and early.said == [("update", 0)] and early.events == []


def test_a_helper_that_breaks_does_not_say_that_somebody_stopped_its_commands(monkeypatch, tmp_path):
    def breaks(**_given):
        raise ZeroDivisionError("C:/Users/private")

    broken = Main(monkeypatch, tmp_path, serve=breaks)
    with pytest.raises(ZeroDivisionError):
        broken.run()
    assert broken.said == [("error_zerodivisionerror", 1)] and broken.events == ["direct"]


@on_windows
def test_a_second_helper_leaves_before_its_direct_path_takes_a_job(monkeypatch, tmp_path):
    second = Main(monkeypatch, tmp_path)
    first = service.WindowsPipeListener(second.device)
    try:
        assert second.run() == 2 and second.said == [("pipe_name_taken", 2)] and second.events == []
    finally:
        first.close()


def test_a_one_shot_mode_leaves_no_word(monkeypatch):
    from claw_connect import helper_direct_handoff

    said = []
    monkeypatch.setattr(helper_direct_handoff, "run_cli", lambda _args: 0)
    assert service.main(["--direct-handoff-key"], note=lambda *word: said.append(word)) == 0
    assert said == []


def test_the_note_is_one_line_with_nothing_private_and_does_not_grow(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "PIPE_BUFFER_BYTES", 2000)
    for number in range(120):
        assert notes.keep_exit_note("pipe_unavailable", number, folder=tmp_path)
    assert notes.keep_exit_note("C:/Users/private folder", "a command", folder=tmp_path)
    lines = (tmp_path / notes.NOTE_NAME).read_text(encoding="ascii").splitlines()
    assert (tmp_path / notes.NOTE_NAME).stat().st_size <= 2200 and 20 < len(lines) < 60 and lines[-1].endswith("reason=unknown code=unknown") and lines[-2].endswith("code=119")
    assert all(re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ reason=[a-z0-9_]+ code=(\d+|unknown)", line) for line in lines)
    assert [path.name for path in tmp_path.iterdir()] == [notes.NOTE_NAME]


def test_a_note_that_cannot_be_written_changes_nothing(tmp_path, monkeypatch):
    blocked = tmp_path / "a file"
    blocked.write_text("x")
    assert notes.keep_exit_note("update", 0, folder=blocked) is False
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    assert notes.keep_exit_note("update", 0) is False


def test_the_shipped_program_keeps_the_note_and_the_tests_main_does_not():
    entry = (Path(service.__file__).resolve().parents[1] / "user_helper_entry.py").read_text(encoding="utf-8")
    assert "helper_main(note=keep_exit_note)" in entry

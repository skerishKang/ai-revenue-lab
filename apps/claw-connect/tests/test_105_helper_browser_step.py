"""#105 on the direct path: the helper runs a browser step exactly as the server sent it.

Stand-ins only: a recording door and inbox, fake Job launchers and a fake executable (this Python
with a short script under pytest's temporary folder). On Windows a few tests also run the system's
own Windows PowerShell with harmless test scripts inside the real Job. No installed helper, no
browser and no server-made browser step runs here; the server's real step bytes are carried end
to end by apps/padiem-mesh-queue/tests/test_9124_helper_direct_e2e.py.
"""
from __future__ import annotations

import base64
import ctypes
import hashlib
import json
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from claw_connect import helper_browser_step as browser
from claw_connect import helper_direct_jobs as direct
from claw_connect.helper_child_process import ChildJobError
from claw_connect.helper_device_key import DeviceKey
from claw_connect.helper_door_client import DoorAnswer, HelperDoorClient

WAIT = 15  # tier-limit-keep: 1 bounded fixture wait
NOW = 1_765_000_000
SEED = bytes(range(3, 35))
SECRET = b"f" * 64
DISPATCH = "dsp_" + "d" * 32
TOKEN = "e" * 64
CANCEL_URL = "https://chat.invalid/api/claw/connector/mesh-reads/cancel-poll"
#: A stand-in with the step's own first bytes and every character a quoting rule could touch.
STEP = (browser.BROWSER_COMMAND_PREFIX + "'eyJ0b29sX2lkIjoiY2xhdy5wYy5icm93c2VyX3JlYWQifQ=='));"
        "$x=\"a'b\"\"c\";$y='" + chr(96) + "$%^&|<>{}()[];,';$global:LASTEXITCODE=0;'{\"ok\":true}'")
WINDOWS = pytest.mark.skipif(sys.platform != "win32", reason="the real Job and Windows PowerShell")


def _answer(status, body=None):
    return DoorAnswer(status, {}, b"" if body is None else json.dumps(body).encode("utf-8"))


def _job(**changes):
    job = {"dispatch_id": DISPATCH, "attempt": 1, "lease_until": NOW + 60, "kind": "command",
           "command_text": STEP, "operation": None, "read_only": False,
           "expires_at": "2099-01-01T00:00:00Z", "cancel_poll_url": CANCEL_URL,
           "cancel_token": TOKEN, "browser_op": "browser_read"}
    job.update(changes)
    return {name: value for name, value in job.items() if value is not ...}


def _jobs(post, *, browser=True):
    key = DeviceKey(node="node//fixture", seed=SEED)
    door = HelperDoorClient(key=key, post=post, clock=lambda: NOW, spread=lambda: 0.0)
    return direct.JobsDoor(door=door, key=key, take_post=post, report_post=post,
                           cancel_host="chat.invalid", browser=browser)


class Recorder:
    def __init__(self, *answers):
        self.answers, self.seen = list(answers), []

    def __call__(self, path, headers, body):
        self.seen.append((path, dict(headers), body))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def _sink():
    frames = []
    return SimpleNamespace(stop=threading.Event(), send=lambda frame: frames.append(frame) or True,
                           frames=frames)


def _stdout(frames):
    return b"".join(base64.b64decode(frame["data_b64"]) for frame in frames if frame["status"] == "stdout")


def _refusal(code):
    return json.dumps({"ok": "false", "code": code}, separators=(",", ":")).encode("ascii")


# -- what the helper says and what it takes -------------------------------------------------------
def test_a_browser_helper_says_so_beside_the_stop_opt_in_and_takes_a_browser_job():
    take = Recorder(*[_answer(200, {"ok": True, "job": job, "server_time": NOW}) for job in (
        _job(), _job(browser_op=...), _job(browser_op=..., cancel_poll_url=..., cancel_token=...),
        _job(extra="x"), _job(cancel_poll_url=..., cancel_token=...))])
    jobs = _jobs(take)
    assert jobs.take() == ("job", _job(), None)
    assert jobs.take()[0] == "job" and jobs.take()[0] == "job"      # today's two shapes still taken
    assert jobs.take() == ("refused", None, None)                    # any other field: as today
    assert jobs.take() == ("refused", None, None)                    # a browser step needs the stop read
    for _, headers, _ in take.seen:
        assert (headers["X-Padiem-Device-Cancel"], headers["X-Padiem-Device-Browser"]) == ("1", "1")


def test_a_helper_without_the_browser_runner_neither_says_so_nor_takes_one():
    take = Recorder(_answer(200, {"ok": True, "job": _job(), "server_time": NOW}),
                    _answer(200, {"ok": True, "job": _job(browser_op=...), "server_time": NOW}))
    jobs = _jobs(take, browser=False)
    assert jobs.take() == ("refused", None, None)
    assert jobs.take()[0] == "job"
    assert all("X-Padiem-Device-Browser" not in headers for _, headers, _ in take.seen)


@pytest.mark.parametrize("answer, state", [
    (_answer(200, {"ok": True, "cancelled": False}), "running"),
    (_answer(200, {"ok": True, "cancelled": True}), "cancelled"),
    (_answer(503, {"ok": False, "error": {"code": "oracle_mesh_cancel_unavailable"}}), "unconfirmed"),
    (_answer(404, {"ok": False, "error": {"code": "not_found"}}), "unconfirmed"),
    (OSError("reset"), "unconfirmed"),
    (_answer(200, {"ok": True, "cancelled": "false"}), "unconfirmed"),
    (_answer(200, {"ok": True}), "unconfirmed"),
    (_answer(200, {"ok": True, "cancelled": False, "note": "x"}), "unconfirmed"),
    (_answer(200, ["ok"]), "unconfirmed"),
    (DoorAnswer(200, {}, b"not json"), "unconfirmed"),
])
def test_the_strict_stop_read_starts_a_step_only_on_a_confirmed_no(answer, state):
    post = Recorder(answer)
    assert _jobs(post).cancel_state(_job()) == state
    path, _, body = post.seen[0]
    assert path == "/api/claw/connector/mesh-reads/cancel-poll"
    assert json.loads(body) == {"dispatch_id": DISPATCH, "token": TOKEN, "strict": True}


def test_the_strict_read_goes_nowhere_but_the_named_host_and_the_watch_read_is_unchanged():
    post = Recorder(_answer(200, {"ok": True, "cancelled": True}))
    jobs = _jobs(post)
    assert jobs.cancel_state(_job(cancel_poll_url="https://other.invalid/cancel")) == "unconfirmed"
    assert jobs.cancel_state(_job(cancel_token="bad")) == "unconfirmed"
    assert post.seen == []
    assert jobs.cancel(_job()) is True
    assert json.loads(post.seen[0][2]) == {"dispatch_id": DISPATCH, "token": TOKEN}


@pytest.mark.parametrize("changes", [
    {"browser_op": "browser_close"}, {"kind": "read"}, {"read_only": True},
    {"dispatch_id": "dsp_bad"}, {"command_text": None}, {"command_text": "Write-Output x"},
    {"command_text": STEP + "#한"}, {"cancel_poll_url": ..., "cancel_token": ...},
    {"operation": {"op": "browser_act", "action": "click"}},
    {"browser_op": "browser_act", "operation": {"op": "shell", "detached": False}},
])
def test_only_a_job_that_names_a_well_formed_browser_step_is_one(changes):
    assert browser.browser_step(_job()) == browser.BrowserStep(DISPATCH, "browser_read", STEP)
    acting = _job(browser_op="browser_act", operation={"op": "browser_act", "action": "click"})
    assert browser.browser_step(acting).op == "browser_act"
    assert browser.browser_step(_job(**changes)) is None


# -- a job run: the strict read first ---------------------------------------------------------------
class Inbox:
    def __init__(self, state):
        self.state, self.bodies, self.asked = state, [], 0

    def cancel_state(self, job):
        self.asked += 1
        if isinstance(self.state, Exception):
            raise self.state
        return self.state

    def cancel(self, job):
        return False

    def report(self, dispatch_id, seq, body):
        again = bool(self.bodies) and self.bodies[-1]["kind"] == "final"
        self.bodies.append(json.loads(body))
        # The inbox lets a job go on the resend of its final.
        return ("released", None, None) if again and self.bodies[-1]["kind"] == "final" else (
            "accepted", seq + 1, None)


def _strict_run(job, inbox, execute):
    run = direct.JobRun(job, jobs=inbox, execute=execute, request=browser.browser_step(job),
                        wait=lambda seconds: False, clock=lambda: NOW, strict_start=True)
    run.every = 0.01
    return run.run()


@pytest.mark.parametrize("state", ["unconfirmed", "something-else", RuntimeError("x")])
def test_a_step_whose_stop_read_is_not_a_confirmed_no_never_starts(state):
    started = []
    inbox = Inbox(state)
    assert _strict_run(_job(), inbox, lambda request, sink: started.append(request)) == "released"
    assert started == [] and inbox.asked == 1
    kinds = [body["kind"] for body in inbox.bodies]
    assert kinds[:3] == ["started", "stdout", "final"]
    assert base64.b64decode(inbox.bodies[1]["data"]) == _refusal("cancel_query_unconfirmed")
    assert (inbox.bodies[2]["status"], inbox.bodies[2]["exit_code"]) == ("ok", 1)


def test_a_step_stopped_before_it_starts_ends_as_stopped_and_one_that_is_not_runs_once():
    started = []
    inbox = Inbox("cancelled")
    assert _strict_run(_job(), inbox, lambda request, sink: started.append(request)) == "released"
    assert started == [] and inbox.bodies[0]["status"] == "cancelled"
    inbox = Inbox("running")

    def execute(request, sink):
        started.append(request)
        sink.send({"status": "started"})
        sink.send({"status": "ok", "exit_code": 0})

    assert _strict_run(_job(), inbox, execute) == "released"
    assert started == [browser.BrowserStep(DISPATCH, "browser_read", STEP)]


# -- the helper hands the step over untouched, and only once -----------------------------------------
class Door:
    def now(self):
        return NOW


def _helper(execute=None, browser_execute=None):
    inbox = Inbox("running")
    return direct.DirectHelper(door=Door(), jobs=inbox, secret=SECRET, limit=2,
                               execute=execute or (lambda request, sink: pytest.fail("shell path")),
                               job_wait=lambda seconds: False, browser_execute=browser_execute), inbox


def _settle(helper):
    end = time.monotonic() + WAIT
    while helper.running() and time.monotonic() < end:
        time.sleep(0.01)
    assert helper.running() == 0


def test_the_helper_hands_the_servers_text_to_the_step_runner_untouched_and_only_once():
    seen = []

    def run_step(step, sink):
        seen.append(step)
        sink.send({"status": "started"})
        sink.send({"status": "ok", "exit_code": 0})

    helper, inbox = _helper(browser_execute=run_step)
    job = _job()
    helper._start(job, threading.Event())
    _settle(helper)
    assert len(seen) == 1 and seen[0].command == job["command_text"]
    assert seen[0].command.encode("ascii") == STEP.encode("ascii")
    # Offered again (it never should be): refused, not run again.
    helper._start(_job(), threading.Event())
    _settle(helper)
    assert len(seen) == 1
    assert any(body["kind"] == "stderr" for body in inbox.bodies)


def test_a_helper_without_the_browser_runner_refuses_a_browser_job():
    helper, inbox = _helper()
    helper._start(_job(), threading.Event())
    _settle(helper)
    final = [body for body in inbox.bodies if body["kind"] == "final"][0]
    assert final["status"] == "error"


def test_the_direct_path_turns_the_browser_runner_on_where_it_can_run(tmp_path):
    knock = _answer(200, {"ok": True, "connected": True, "pc": "123456", "server_time": NOW})
    seen = []

    def post_factory(host):
        def post(path, headers, body):
            seen.append(dict(headers))
            return knock if path.endswith("/connect") else _answer(200, {"ok": True, "job": None,
                                                                          "server_time": NOW})
        return post

    secret = tmp_path / "helper.secret"
    handle = direct.start_direct_helper(
        secret_file=str(secret), secret=SECRET,
        read_settings=lambda folder: SimpleNamespace(door_host="door.invalid", report_host="chat.invalid"),
        load_key=lambda _: DeviceKey(node="node//fixture", seed=SEED), post_factory=post_factory, limit=1)
    try:
        end = time.monotonic() + WAIT
        while not [headers for headers in seen if "X-Padiem-Device-Cancel" in headers] and time.monotonic() < end:
            time.sleep(0.01)
    finally:
        handle.stop()
    takes = [headers for headers in seen if "X-Padiem-Device-Cancel" in headers]
    assert takes
    on_windows = sys.platform == "win32"
    assert ("X-Padiem-Device-Browser" in takes[0]) is on_windows
    assert (handle.helper._browser_execute is browser.serve_browser_step) is on_windows


# -- the runner with a fake executable ---------------------------------------------------------------
FAKE = (
    "import hashlib, json, sys, time\n"
    "data = sys.stdin.buffer.read()\n"
    "open(sys.argv[1], 'wb').write(data)\n"
    "sys.stdout.write(json.dumps({'ok': True, 'sha256': hashlib.sha256(data).hexdigest()}))\n"
    "sys.stdout.flush()\n"
    "if sys.argv[3] == 'linger':\n"
    "    time.sleep(30)\n"
    "sys.exit(int(sys.argv[2]))\n"
)


class FakeJob:
    def __init__(self):
        self.calls, self.process = [], None

    def release(self):
        self.calls.append("release")
        return True

    def terminate_tree(self):
        self.calls.append("terminate")
        self.process.kill()
        return True

    def close(self):
        self.calls.append("close")


def _fake(tmp_path, exit_code=0, mode="exit"):
    script = tmp_path / "fake_step.py"
    script.write_text(FAKE, encoding="utf-8")
    received = tmp_path / "received.bin"
    job, launched = FakeJob(), []

    def launch(argv, **options):
        launched.append((argv, options))
        job.process = subprocess.Popen(argv, **options)
        return job.process, job

    argv = [sys.executable, "-I", str(script), str(received), str(exit_code), mode]
    return argv, launch, job, launched, received


def test_the_steps_bytes_reach_the_child_unchanged_and_a_finished_step_keeps_what_it_opened(tmp_path):
    argv, launch, job, launched, received = _fake(tmp_path)
    sink = _sink()
    browser.serve_browser_step(browser.BrowserStep(DISPATCH, "browser_read", STEP), sink,
                               launch=launch, argv=argv)
    assert received.read_bytes() == STEP.encode("ascii")
    assert json.loads(_stdout(sink.frames)) == {"ok": True, "sha256": hashlib.sha256(STEP.encode()).hexdigest()}
    assert sink.frames[0] == {"status": "started"} and sink.frames[-1] == {"status": "ok", "exit_code": 0}
    assert launched[0][0] == argv and launched[0][1]["stdin"] is subprocess.PIPE
    assert job.calls == ["release", "close"]


def test_a_step_that_failed_closes_its_job_with_the_limit_on(tmp_path):
    argv, launch, job, _, _ = _fake(tmp_path, exit_code=3)
    sink = _sink()
    browser.serve_browser_step(browser.BrowserStep(DISPATCH, "browser_read", STEP), sink,
                               launch=launch, argv=argv)
    assert sink.frames[-1] == {"status": "ok", "exit_code": 3}
    assert job.calls == ["close"]


def test_a_stop_ends_the_whole_tree(tmp_path):
    argv, launch, job, _, received = _fake(tmp_path, mode="linger")
    sink = _sink()
    worker = threading.Thread(target=browser.serve_browser_step, daemon=True, args=(
        browser.BrowserStep(DISPATCH, "browser_read", STEP), sink), kwargs={"launch": launch, "argv": argv})
    worker.start()
    end = time.monotonic() + WAIT
    while not received.exists() and time.monotonic() < end:
        time.sleep(0.01)
    sink.stop.set()
    worker.join(WAIT)
    assert not worker.is_alive()
    assert job.calls[0] == "terminate" and job.calls[-1] == "close" and "release" not in job.calls
    assert sink.frames[-1] == {"status": "cancelled", "exit_code": None}
    assert job.process.poll() is not None


def test_without_a_job_the_step_never_runs(tmp_path):
    argv, _, _, _, received = _fake(tmp_path)

    def no_job(argv, **options):
        raise ChildJobError("the child job could not be created")

    sink = _sink()
    browser.serve_browser_step(browser.BrowserStep(DISPATCH, "browser_read", STEP), sink, launch=no_job, argv=argv)
    assert _stdout(sink.frames) == _refusal("browser_job_unavailable")
    assert sink.frames[-1] == {"status": "ok", "exit_code": 1}
    assert not received.exists()
    unbound = []

    def outside_a_job(argv, **options):
        unbound.append(subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(30)"]))
        return unbound[0], None

    sink = _sink()
    browser.serve_browser_step(browser.BrowserStep(DISPATCH, "browser_read", STEP), sink,
                               launch=outside_a_job, argv=argv)
    assert _stdout(sink.frames) == _refusal("browser_job_unavailable")
    assert unbound[0].poll() is not None


def test_off_windows_the_default_runner_refuses_before_anything_starts(monkeypatch):
    monkeypatch.setattr(browser.sys, "platform", "linux")
    monkeypatch.setattr(browser, "launch_helper_child", lambda *a, **k: pytest.fail("launched"))
    sink = _sink()
    browser.serve_browser_step(browser.BrowserStep(DISPATCH, "browser_read", STEP), sink)
    assert _stdout(sink.frames) == _refusal("browser_job_unavailable")


def test_the_loader_is_fixed_text_and_the_step_never_rides_the_command_line():
    argv = browser.step_argv("powershell.exe")
    assert argv[:-1] == ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                         "-EncodedCommand"]
    assert base64.b64decode(argv[-1]).decode("utf-16-le") == browser.STEP_LOADER
    assert "$ProgressPreference='SilentlyContinue'" in browser.STEP_LOADER
    assert "[Console]::In.ReadToEnd()" in browser.STEP_LOADER
    assert browser.BROWSER_COMMAND_PREFIX not in browser.STEP_LOADER


# -- Windows: the system's own Windows PowerShell inside the real Job, harmless scripts only ---------
def _powershell_step(script, sink=None):
    sink = sink or _sink()
    browser.serve_browser_step(browser.BrowserStep(DISPATCH, "browser_read", script), sink)
    return sink


def _ps(text):
    return "'" + str(text).replace("'", "''") + "'"


def _alive(pid):
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.OpenProcess.restype = ctypes.c_void_p
    api.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    api.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    api.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = api.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if not handle:
        return False
    try:
        return api.WaitForSingleObject(handle, 0) != 0
    finally:
        api.CloseHandle(handle)


def _until_gone(pid):
    end = time.monotonic() + WAIT
    while _alive(pid) and time.monotonic() < end:
        time.sleep(0.05)
    return not _alive(pid)


@WINDOWS
def test_on_windows_a_long_step_arrives_whole_and_answers_one_utf8_document():
    pad = "a" * 40000                                  # past any one command line
    script = ("$pad='" + pad + "';Write-Progress -Activity load -Status now;$global:LASTEXITCODE=0;"
              "'{\"ok\":true,\"text\":\"' + [char]0xD55C + [char]0xAE00 + '\",\"len\":' + $pad.Length + '}'")
    sink = _powershell_step(script)
    assert sink.frames[-1] == {"status": "ok", "exit_code": 0}
    assert json.loads(_stdout(sink.frames).decode("utf-8")) == {"ok": True, "text": "한글", "len": len(pad)}
    assert not _stdout(sink.frames).startswith(b"\xef\xbb\xbf")
    assert [frame for frame in sink.frames if frame["status"] == "stderr"] == []


@WINDOWS
@pytest.mark.parametrize("script, code", [("$global:LASTEXITCODE=7;'{}'", 7), ("'{}'", 1)])
def test_on_windows_the_steps_own_exit_code_is_its_answer(script, code):
    assert _powershell_step(script).frames[-1] == {"status": "ok", "exit_code": code}


def _spawning(tmp_path, tail):
    """A step that starts a program, waits until it says it runs, then ends with ``tail``."""
    pid_file, marker, sleeper = tmp_path / "program.pid", tmp_path / "program.up", tmp_path / "sleeper.py"
    sleeper.write_text("import pathlib, sys, time\npathlib.Path(sys.argv[1]).write_text('up')\ntime.sleep(30)\n",
                       encoding="utf-8")
    arguments = ",".join(_ps(part) for part in ("-I", '"%s"' % sleeper, '"%s"' % marker))
    script = ("$p=Start-Process -FilePath " + _ps(sys.executable) + " -ArgumentList " + arguments +
              " -PassThru -WindowStyle Hidden;[IO.File]::WriteAllText(" + _ps(pid_file) + ",[string]$p.Id);"
              "$n=0;while(-not (Test-Path -LiteralPath " + _ps(marker) + ") -and $n -lt 300)"
              "{Start-Sleep -Milliseconds 50;$n++};" + tail)
    return script, pid_file, marker


@WINDOWS
def test_on_windows_a_finished_step_leaves_what_it_opened_running(tmp_path):
    script, pid_file, marker = _spawning(tmp_path, "$global:LASTEXITCODE=0;'{}'")
    sink = _powershell_step(script)
    assert sink.frames[-1] == {"status": "ok", "exit_code": 0}
    assert marker.exists()
    pid = int(pid_file.read_text())
    try:
        # Closing a Job with the limit still on ends its members a moment later, not at once:
        # hold for a while so a program that is going down is not read as one that stays.
        for _ in range(20):
            assert _alive(pid)
            time.sleep(0.1)
    finally:
        subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, timeout=WAIT)


@WINDOWS
def test_on_windows_a_failed_step_takes_what_it_opened_with_it(tmp_path):
    script, pid_file, marker = _spawning(tmp_path, "$global:LASTEXITCODE=1;'{}'")
    sink = _powershell_step(script)
    assert sink.frames[-1] == {"status": "ok", "exit_code": 1}
    assert marker.exists()                         # it did run, and is gone with its step
    assert _until_gone(int(pid_file.read_text()))


@WINDOWS
def test_on_windows_a_stop_ends_the_step_and_everything_it_started(tmp_path):
    script, pid_file, marker = _spawning(tmp_path, "Start-Sleep -Seconds 30;$global:LASTEXITCODE=0;'{}'")
    sink = _sink()
    worker = threading.Thread(target=_powershell_step, args=(script, sink), daemon=True)
    worker.start()
    end = time.monotonic() + WAIT
    while not marker.exists() and time.monotonic() < end:
        time.sleep(0.05)
    assert _alive(int(pid_file.read_text()))
    sink.stop.set()
    worker.join(WAIT)
    assert not worker.is_alive()
    assert sink.frames[-1] == {"status": "cancelled", "exit_code": None}
    assert _until_gone(int(pid_file.read_text()))

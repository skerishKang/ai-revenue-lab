"""#9933: isolated processes only; never start a packaged or installed helper."""
from __future__ import annotations

import ctypes
import io
import json
from pathlib import Path
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

import document_parser_entry as parser
from claw_connect import conpty_backend as conpty, user_helper_service as service
from claw_connect.user_session_manager import PipeBackend

WINDOWS = pytest.mark.skipif(sys.platform != "win32", reason="Windows Job Object integration")
DEADLINE = 5  # tier-limit-keep: 1 bounded fixture wait
FIXTURE_LIFETIME = 20  # tier-limit-keep: 1 bound stray fixture children even on failure
CREATE_SUSPENDED = 0x00000004  # tier-limit-keep: 1 Win32 creation flag
PROCESS_TEST_ACCESS = 0x00100001  # tier-limit-keep: 1 SYNCHRONIZE | PROCESS_TERMINATE


def _until(check):
    end = time.monotonic() + DEADLINE
    while not check() and time.monotonic() < end:
        time.sleep(0.01)
    assert check()


@pytest.fixture
def program(tmp_path):
    script = tmp_path / "child.py"
    marker = tmp_path / "started"
    executable = getattr(sys, "_base_executable", sys.executable)
    return script, marker, [executable, "-I", str(script), str(marker)]


def _exercise(route, argv, cwd, monkeypatch, stop, started):
    if route == "stream":
        monkeypatch.setattr(service, "build_argv", lambda _: argv)
        frames = []
        sink = SimpleNamespace(stop=stop, send=lambda frame: frames.append(frame) or True)
        outcome, frames = service._serve_streaming(None, SimpleNamespace(request_id="test", cwd=cwd),
                                                   attachment=sink, on_started=started.set), frames
        return outcome, frames
    if route == "parser":
        return json.loads(parser.supervise(io.BytesIO(), worker_argv=argv, timeout_seconds=FIXTURE_LIFETIME))
    factory = PipeBackend if route == "pipe" else conpty.ConptyBackend
    backend = factory(argv, cwd, on_output=lambda _: None, on_exit=lambda _: None)
    try:
        started.set()
        assert stop.wait(DEADLINE)
        backend.terminate()
        _until(lambda: backend.poll() is not None)
    finally:
        backend.close()


def _process_handles(pids):
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    api.OpenProcess.restype = ctypes.c_void_p
    api.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    api.CloseHandle.argtypes = [ctypes.c_void_p]
    api.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    handles = [api.OpenProcess(PROCESS_TEST_ACCESS, False, pid) for pid in pids]
    return api, handles


def _finish_handles(api, handles):
    for handle in handles:
        if handle:
            if api.WaitForSingleObject(handle, 0) != 0:
                api.TerminateProcess(handle, 1)
                api.WaitForSingleObject(handle, DEADLINE * 1000)
            api.CloseHandle(handle)


@WINDOWS
@pytest.mark.parametrize("route", ["stream", "pipe", "parser"])
def test_job_ends_child_and_grandchild_even_at_the_spawn_boundary(route, program, monkeypatch):
    script, marker, argv = program
    script.write_text(
        "import os, subprocess, sys, time\n"
        "from pathlib import Path\n"
        "child = subprocess.Popen([sys.executable, '-I', '-c', "
        f"'import time; time.sleep({FIXTURE_LIFETIME})'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
        "path = Path(sys.argv[1])\n"
        "path.with_suffix('.tmp').write_text(f'{os.getpid()} {child.pid}')\n"
        "path.with_suffix('.tmp').replace(path)\n"
        f"end = time.monotonic() + {FIXTURE_LIFETIME}\n"
        "while not path.with_suffix('.release').exists() and time.monotonic() < end:\n"
        "    time.sleep(0.01)\n"
        "print('{\"ok\":true}', flush=True)\n", encoding="utf-8")
    real_popen = subprocess.Popen
    captured_pids = []

    def let_uncontained_child_run(*args, **kwargs):
        process = real_popen(*args, **kwargs)
        if args[0] == argv and not kwargs.get("creationflags", 0) & CREATE_SUSPENDED:
            # Force the old race without delaying a genuinely suspended child.
            _until(marker.exists)
            captured_pids.extend(map(int, marker.read_text().split()))
        return process

    monkeypatch.setattr(subprocess, "Popen", let_uncontained_child_run)
    stop, started = threading.Event(), threading.Event()
    outcomes = []
    failures = []

    def run():
        try:
            outcomes.append(_exercise(route, argv, str(script.parent), monkeypatch, stop, started))
        except BaseException as exc:
            failures.append(exc)

    runner = threading.Thread(target=run, daemon=True)
    runner.start()
    api, handles = None, []
    try:
        _until(marker.exists)
        api, handles = _process_handles(map(int, marker.read_text().split()))
        assert len(handles) == 2 and all(handles)
        if route == "parser":
            marker.with_suffix(".release").touch()
        else:
            _until(started.is_set)
        stop.set()
        runner.join(DEADLINE)
        assert not runner.is_alive() and not failures
        if route == "stream":
            assert outcomes[0][1][-1]["status"] == "cancelled"
        if route == "parser":
            assert outcomes[0] == {"ok": True}
        assert api.WaitForSingleObject(handles[0], DEADLINE * 1000) == 0
        assert api.WaitForSingleObject(handles[1], DEADLINE * 1000) == 0, "grandchild escaped the job"
    finally:
        stop.set()
        runner.join(DEADLINE)
        if api is None and captured_pids:
            api, handles = _process_handles(captured_pids)
        if api is not None:
            _finish_handles(api, handles)


@WINDOWS
@pytest.mark.parametrize("route", ["stream", "pipe", "parser", "conpty"])
def test_rejected_job_assignment_reaps_child_without_running_it(route, program, monkeypatch):
    script, marker, argv = program
    script.write_text("from pathlib import Path\nimport sys\nPath(sys.argv[1]).touch()\n", encoding="utf-8")
    dll = ctypes.WinDLL
    api = dll("kernel32", use_last_error=True)
    api.GetProcessId.argtypes = [ctypes.c_void_p]
    api.GetProcessId.restype = ctypes.c_uint32
    watched = []
    resumed = []

    def reject(job, process):
        watched.append(_process_handles([api.GetProcessId(process)]))
        ctypes.set_last_error(5)  # tier-limit-keep: 1 ERROR_ACCESS_DENIED fixture
        return 0

    def fake_library(name, **kwargs):
        library = dll(name, **kwargs)
        native_resume = library.ResumeThread
        native_resume.argtypes = [ctypes.c_void_p]
        native_resume.restype = ctypes.c_uint32

        def record_resume(thread):
            resumed.append(thread)
            return native_resume(thread)

        library.AssignProcessToJobObject = reject
        library.ResumeThread = record_resume
        return library

    monkeypatch.setattr(ctypes, "WinDLL", fake_library)
    monkeypatch.setattr(conpty, "_API", None)
    stop = threading.Event()
    stop.set()
    try:
        if route == "stream":
            # The stream checks cancellation before spawning; no pre-stop here.
            stop.clear()
            outcome, frames = _exercise(route, argv, str(script.parent), monkeypatch, stop, threading.Event())
            assert outcome == "refused" and frames[-1]["status"] == "error"
        elif route == "parser":
            assert _exercise(route, argv, str(script.parent), monkeypatch, stop, threading.Event()) == {
                "ok": False, "error": "extractor_unavailable"}
        else:
            with pytest.raises(OSError, match="[Jj]ob"):
                _exercise(route, argv, str(script.parent), monkeypatch, stop, threading.Event())
        assert not resumed
        assert not marker.exists()
        assert len(watched) == 1
        native, handles = watched[0]
        assert handles[0] and native.WaitForSingleObject(handles[0], DEADLINE * 1000) == 0
    finally:
        for native, handles in watched:
            _finish_handles(native, handles)


@WINDOWS
def test_source_install_can_launch_without_agent_package():
    root = Path(__file__).resolve().parents[1]
    probe = """
import subprocess
import sys

class NoAgent:
    def find_spec(self, fullname, *_):
        if fullname == 'kagent' or fullname.startswith('kagent.'):
            raise ImportError('the source helper install has no agent package')

sys.meta_path.insert(0, NoAgent())
sys.path.insert(0, sys.argv[1])
from claw_connect.helper_child_process import launch_helper_child
child, job = launch_helper_child([sys.executable, '-I', '-c', 'print(42)'], stdout=subprocess.PIPE)
try:
    assert child.communicate(timeout=5)[0].strip() == b'42'
    assert child.returncode == 0
finally:
    job.close()
"""
    result = subprocess.run([sys.executable, "-I", "-c", probe, str(root)],
                            capture_output=True, timeout=FIXTURE_LIFETIME, check=False)
    assert result.returncode == 0, result.stderr


@WINDOWS
def test_failed_resume_reaps_child_and_closes_other_streams(program, monkeypatch):
    from claw_connect import helper_child_process as child_process

    script, marker, argv = program
    script.write_text("from pathlib import Path\nimport sys\nPath(sys.argv[1]).touch()\n", encoding="utf-8")
    real_popen = subprocess.Popen
    processes = []
    events = []

    def open_child(*args, **kwargs):
        child = real_popen(*args, **kwargs)
        processes.append(child)
        close_stdin = child.stdin.close

        def failed_close():
            events.append("stdin")
            close_stdin()
            raise OSError("injected pipe close error")

        child.stdin.close = failed_close
        return child

    def fail_resume(child):
        events.append("resume")
        raise OSError("injected resume error")

    monkeypatch.setattr(subprocess, "Popen", open_child)
    monkeypatch.setattr(child_process, "_resume_suspended_child", fail_resume)
    with pytest.raises(child_process.ChildJobError, match="cleaned up"):
        child_process.launch_helper_child(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert events == ["resume", "stdin"]
    assert len(processes) == 1 and processes[0].poll() is not None
    assert processes[0].stdout.closed and processes[0].stderr.closed
    assert not marker.exists()


def test_session_does_not_retry_with_pipes_after_a_job_failure():
    from claw_connect.helper_child_process import ChildJobError
    from claw_connect.user_session_manager import SessionManager

    called = []

    def failed_console(*args, **kwargs):
        called.append("conpty")
        raise ChildJobError("the console child could not be assigned to its job")

    def pipes(*args, **kwargs):
        pytest.fail("job failure must not fall back to pipes")

    manager = SessionManager(backends={"conpty": failed_console, "pipe": pipes},
                             argv_builder=lambda *args, **kwargs: ["fixture"], reaper_interval=None)
    try:
        reply = manager.handle({"v": 1, "op": "start"}, request_id="req_" + "a" * 32,
                               cwd=str(Path(__file__).parent))
        assert not reply.ok and reply.header["code"] == "pc_session_start_failed"
        assert reply.header["detail"] == "job_start_failed"
        assert called == ["conpty"]
    finally:
        manager.shutdown()


def test_portable_launch_keeps_subprocess_arguments_and_does_not_make_a_job(monkeypatch):
    from claw_connect import helper_child_process

    recorded = []
    sentinel = object()
    monkeypatch.setattr(helper_child_process, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: recorded.append((args, kwargs)) or sentinel)
    options = {"cwd": "fixture", "stdin": subprocess.PIPE, "start_new_session": True,
               "env": {"CASE": "portable"}, "creationflags": 0}
    assert helper_child_process.launch_helper_child(["child"], **options) == (sentinel, None)
    assert recorded == [((["child"],), options)]

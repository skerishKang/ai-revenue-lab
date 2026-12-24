"""The browser fixture runner's process and loopback protocols, without launching a browser."""
import ctypes
import json
import os
import subprocess
import sys
import time

import pytest

from test_7065_session_card_browser import capture_fixture, _spawn_browser, _terminate


@pytest.fixture(autouse=True)
def force_subprocess_capture(monkeypatch):
    # The stdout protocol below is the --dump-dom fallback. With Playwright
    # installed (some dev environments), capture_fixture would otherwise take
    # the condition-wait path and try to drive `sys.executable` as a browser.
    monkeypatch.setitem(sys.modules, "playwright", None)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", None)


def command(source):
    return [sys.executable, "-c", source]


def loopback_fixture(tmp_path):
    fixture = tmp_path / "session.html"
    fixture.write_text("<p>__FIXTURE_BASE__/chat-pc-session.css</p>", encoding="utf-8")
    return fixture


def loopback_source(body):
    # A browser stand-in: loads the served page, posts one report to the same
    # origin, then hangs — exactly the CI shape the loopback harness targets.
    return (
        "import sys, time, urllib.request\n"
        "page = urllib.request.urlopen(sys.argv[-1], timeout=5)\n"
        "body = page.read()\n"
        "assert page.status == 200\n"
        "assert b'__FIXTURE_BASE__' not in body, body[:120]\n"
        "assert b'/chat-pc-session.css' in body, body[:120]\n"
        "base = sys.argv[-1].rsplit('/', 1)[0]\n"
        "urllib.request.urlopen(urllib.request.Request(base + '/report', data=" + repr(body)
        + ", headers={'Content-Type': 'text/plain'}), timeout=5)\n"
        "time.sleep(30)\n"
    )


def test_completed_report_does_not_wait_for_a_hanging_process(tmp_path, monkeypatch):
    processes = []
    original = subprocess.Popen

    def record(*args, **kwargs):
        process = original(*args, **kwargs)
        processes.append(process)
        return process

    monkeypatch.setattr(subprocess, "Popen", record)
    expected = {"ok": True, "supported": True}
    source = "import time; print(" + repr('<pre id="report">' + json.dumps(expected) + '</pre>') + ", flush=True); time.sleep(30)"
    assert capture_fixture(command(source), tmp_path, timeout=3) == expected
    assert all(process.poll() is not None for process in processes)


@pytest.mark.parametrize("report", [{"ok": False}, {"ok": True, "supported": False}])
def test_failed_or_wrong_report_is_not_promoted_to_success(tmp_path, report):
    source = "print(" + repr('<pre id="report">' + json.dumps(report) + '</pre>') + ", flush=True)"
    result = capture_fixture(command(source), tmp_path, timeout=3)
    assert result != {"ok": True, "supported": True}


def test_fixture_crash_without_a_report_is_failure(tmp_path):
    with pytest.raises(AssertionError, match="fixture process failed"):
        capture_fixture(command("import sys; sys.exit(7)"), tmp_path, timeout=3)


@pytest.mark.parametrize("source", [
    "print('private-fixture-detail', flush=True)",
    "print('<pre id=\"report\">{broken}</pre>', flush=True)",
    "import time; print('private-fixture-detail', flush=True); time.sleep(30)",
])
def test_missing_or_invalid_report_fails_without_printing_output(tmp_path, source, capsys):
    with pytest.raises(AssertionError) as failure:
        capture_fixture(command(source), tmp_path, timeout=.3)
    assert "private-fixture-detail" not in str(failure.value)
    assert "private-fixture-detail" not in repr(failure.value)
    assert capsys.readouterr() == ("", "")


def test_loopback_report_arrives_while_the_browser_is_still_running(tmp_path, monkeypatch):
    processes = []
    original = subprocess.Popen

    def record(*args, **kwargs):
        process = original(*args, **kwargs)
        processes.append(process)
        return process

    monkeypatch.setattr(subprocess, "Popen", record)
    expected = {"ok": True, "supported": True}
    payload = json.dumps(expected).encode("utf-8")
    report = capture_fixture(
        command(loopback_source(payload)) + ["unused"], tmp_path, timeout=5,
        fixture_file=loopback_fixture(tmp_path))
    assert report == expected
    # The browser stand-in is still asleep: the harness closed it once the
    # report arrived instead of waiting for an exit that never comes.
    assert all(process.poll() is not None for process in processes)


def test_loopback_deadline_without_a_report(tmp_path):
    source = "import time; time.sleep(30)"
    with pytest.raises(AssertionError, match="did not complete before its deadline"):
        capture_fixture(command(source) + ["unused"], tmp_path, timeout=1,
                        fixture_file=loopback_fixture(tmp_path))


def test_loopback_invalid_report_is_not_promoted(tmp_path):
    source = loopback_source(b"{broken}")
    with pytest.raises(AssertionError, match="did not complete before its deadline"):
        capture_fixture(command(source) + ["unused"], tmp_path, timeout=1,
                        fixture_file=loopback_fixture(tmp_path))


def test_loopback_process_exit_without_a_report_is_failure(tmp_path):
    source = "import sys; sys.exit(3)"
    with pytest.raises(AssertionError, match="exited without a completed report"):
        capture_fixture(command(source) + ["unused"], tmp_path, timeout=3,
                        fixture_file=loopback_fixture(tmp_path))


# #261224: the browser close must end the whole tree, including a child the
# launcher spawned after the launcher itself was already gone. A python
# grandchild stands in for chromium's renderers: the old taskkill-by-PID close
# was skipped exactly when the launcher was gone, leaving such a child behind.

_GRANDCHILD = "import time; time.sleep(60)"


def _tree_launcher(pid_file, *, exit_after_spawn):
    """A python stand-in browser: one grandchild, then exit or keep living."""
    tail = "sys.exit(0)" if exit_after_spawn else "time.sleep(60)"
    return (
        "import pathlib, subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', " + repr(_GRANDCHILD) + "])\n"
        "pathlib.Path(" + repr(str(pid_file)) + ").write_text(str(child.pid), encoding='utf-8')\n"
        + tail + "\n"
    )


def _pid_exists(pid):
    """Existence probe: OpenProcess on Windows, signal 0 elsewhere.

    os.kill(pid, 0) is not usable on Windows: signal 0 is CTRL_C_EVENT there,
    and a process still finishing its termination makes it raise SystemError
    instead of OSError. OpenProcess fails cleanly once the pid is gone.
    """
    if os.name == "nt":
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = ctypes.c_void_p
        kernel.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        kernel.CloseHandle.restype = ctypes.c_int
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        kernel.CloseHandle(handle)
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _wait_for_pid(pid_file, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pid_file.exists():
            return int(pid_file.read_text(encoding="utf-8"))
        time.sleep(.02)
    raise AssertionError("the launcher never recorded its grandchild")


def _grandchild_gone(pid, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _pid_exists(pid):
            return True
        time.sleep(.05)
    return False


def test_launcher_death_first_leaves_no_child_behind(tmp_path):
    pid_file = tmp_path / "grandchild.pid"
    process, job = _spawn_browser(
        command(_tree_launcher(pid_file, exit_after_spawn=True)),
        subprocess.DEVNULL)
    grandchild = _wait_for_pid(pid_file)
    deadline = time.monotonic() + 10
    while process.poll() is None and time.monotonic() < deadline:
        time.sleep(.02)
    assert process.poll() is not None  # the tracked process died on its own
    _terminate(process, job)
    assert _grandchild_gone(grandchild)


def test_a_late_close_still_takes_the_whole_tree(tmp_path):
    pid_file = tmp_path / "grandchild.pid"
    process, job = _spawn_browser(
        command(_tree_launcher(pid_file, exit_after_spawn=False)),
        subprocess.DEVNULL)
    grandchild = _wait_for_pid(pid_file)
    assert process.poll() is None  # the launcher is still running
    time.sleep(.5)  # the close arrives late
    _terminate(process, job)
    assert process.poll() is not None
    assert _grandchild_gone(grandchild)


def test_an_exception_path_still_closes_the_job(tmp_path):
    pid_file = tmp_path / "grandchild.pid"
    source = _tree_launcher(pid_file, exit_after_spawn=False)
    with pytest.raises(AssertionError, match="did not complete before its deadline"):
        capture_fixture(command(source), tmp_path, timeout=1)
    grandchild = int(pid_file.read_text(encoding="utf-8"))
    assert _grandchild_gone(grandchild)

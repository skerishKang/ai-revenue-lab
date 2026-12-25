"""The helper runs like a program its user started: at normal priority, and done when its child is.

Both were measured as waits of one command on a busy PC (2026-12-25): the task that starts the
helper starts it below normal, and a child whose streams had ended was looked at again only
after a fifth of a second.
"""
from __future__ import annotations

import json
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from claw_connect import helper_process_priority as priority
from claw_connect import user_helper_service as service

ROOT = str(Path(service.__file__).resolve().parents[1])
NORMAL, BELOW_NORMAL, HIGH = 0x20, 0x4000, 0x80

#: Run in a process of its own: lower what the scheduler lowers, raise, and say what was seen.
PROBE = r'''
import ctypes, json, subprocess, sys
from ctypes import wintypes
from claw_connect.helper_process_priority import run_at_normal_priority

kernel32, ntdll = ctypes.WinDLL("kernel32"), ctypes.WinDLL("ntdll")
kernel32.GetCurrentProcess.restype = wintypes.HANDLE
kernel32.GetPriorityClass.argtypes = [wintypes.HANDLE]
for call in (kernel32.GetProcessInformation, kernel32.SetProcessInformation):
    call.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
ntdll.NtQueryInformationProcess.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.ULONG, ctypes.c_void_p]
ntdll.NtSetInformationProcess.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.ULONG]
process = kernel32.GetCurrentProcess()


def seen():
    reads, memory = wintypes.ULONG(99), wintypes.ULONG(99)
    ntdll.NtQueryInformationProcess(process, 33, ctypes.byref(reads), 4, None)
    kernel32.GetProcessInformation(process, 0, ctypes.byref(memory), 4)
    return [kernel32.GetPriorityClass(process), reads.value, memory.value]


if sys.argv[1] == "child":
    print(json.dumps(seen()))
    raise SystemExit
if sys.argv[1] == "lowered":
    ntdll.NtSetInformationProcess(process, 33, ctypes.byref(wintypes.ULONG(1)), 4)
    kernel32.SetProcessInformation(process, 0, ctypes.byref(wintypes.ULONG(2)), 4)
before = seen()
changed = run_at_normal_priority()
child = subprocess.run([sys.executable, "-c", sys.argv[2], "child"], capture_output=True, text=True).stdout
print(json.dumps({"before": before, "changed": sorted(changed), "after": seen(), "child": json.loads(child),
                  "again": run_at_normal_priority()}))
'''


def _probe(mode, started_as):
    done = subprocess.run([sys.executable, "-c", PROBE, mode, PROBE], capture_output=True, text=True,
                          timeout=120, cwd=ROOT, creationflags=started_as)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


@pytest.mark.skipif(sys.platform != "win32", reason="the priorities are Windows process settings")
def test_a_helper_started_below_normal_and_every_shell_it_starts_run_at_normal():
    told = _probe("lowered", BELOW_NORMAL)
    assert told["before"] == [BELOW_NORMAL, 1, 2]
    assert told["changed"] == ["class", "io", "memory"]
    assert told["after"] == told["child"] == [NORMAL, 2, 5]
    assert told["again"] == {}


@pytest.mark.skipif(sys.platform != "win32", reason="the priorities are Windows process settings")
def test_a_helper_started_higher_is_left_where_it_is():
    told = _probe("as started", HIGH)
    assert told["changed"] == [] and told["after"][0] == HIGH


def test_off_windows_nothing_is_changed(monkeypatch):
    monkeypatch.setattr(priority.sys, "platform", "linux")
    assert priority.run_at_normal_priority() == {}


def test_a_setting_that_cannot_be_read_leaves_the_helper_as_it_was_started(monkeypatch):
    monkeypatch.setattr(priority.sys, "platform", "win32")

    def missing(name, **options):
        raise OSError("no such library")

    monkeypatch.setattr(priority.ctypes, "WinDLL", missing, raising=False)
    assert priority.run_at_normal_priority() == {}


def test_the_helper_asks_for_normal_priority_before_it_serves(monkeypatch, tmp_path):
    order = []
    secret = tmp_path / "helper.secret"
    secret.write_bytes(b"0" * 64)
    monkeypatch.setattr(priority, "run_at_normal_priority", lambda: order.append("priority"))
    monkeypatch.setattr(service, "serve_pipe", lambda **given: order.append("serve") or service.ServeStats())
    assert service.main(["--device-id", "fixture-device", "--secret-file", str(secret)]) == 0
    assert order == ["priority", "serve"]


class _Child:
    """Its streams have already ended; it has exited once somebody waits for that."""

    def __init__(self):
        self.stdout = self.stderr = SimpleNamespace(read=lambda size: b"")
        self.waits, self.looks, self.exited = [], 0, False

    def poll(self):
        self.looks += 1
        # Not seen as ended at the two looks that follow the streams' ends.
        return 0 if self.exited or self.looks > 2 else None

    def wait(self, timeout=None):
        self.waits.append(timeout)
        self.exited = True
        return 0


def test_a_child_whose_streams_have_ended_is_waited_for_and_not_looked_at_by_the_clock(monkeypatch):
    child, frames = _Child(), []
    monkeypatch.setattr(service, "build_argv", lambda request: ["fixture"])
    monkeypatch.setattr(service, "working_directory", lambda cwd: None)
    monkeypatch.setattr(service, "launch_helper_child", lambda argv, **options: (child, None))
    sink = SimpleNamespace(stop=threading.Event(), send=lambda frame: frames.append(frame) or True)
    assert service._serve_streaming(None, SimpleNamespace(request_id="req_fixture", cwd=None),
                                    attachment=sink) == "served"
    assert [frame["status"] for frame in frames] == ["started", "ok"] and frames[-1]["exit_code"] == 0
    # The wait for the exit itself came first, and it is the one the stop is looked at between.
    assert child.waits == [service.ACCEPT_POLL_SECONDS, None]

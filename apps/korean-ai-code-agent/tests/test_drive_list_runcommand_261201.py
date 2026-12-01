"""A drive list is read with one ordinary remote command, never an agent console expression.

No live PC: the command port is a counting fake, and the one real-PowerShell test runs only
where Windows PowerShell exists. Every test ends after a fixed number of calls.
"""
from __future__ import annotations

import base64
import json
import re
import shutil
import subprocess
import sys
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from kagent import local_agent_mesh_concurrency as concurrency
from kagent import local_agent_mesh_drive_command as drive_command
from kagent.local_agent_mesh_drive_command import (
    DRIVE_COMMAND_SCRIPT, DRIVE_COMMAND_SECONDS, DRIVE_MARKER, MeshDriveCommandSource,
    parse_drive_output, run_drive_command,
)
from kagent.local_agent_mesh_drive_reporter import (
    DRIVES_PATH, DRIVE_TARGETS_PATH, MeshDriveReporter,
)
from kagent.local_agent_oracle_mesh_executor import OracleMeshExecutor
from kagent.local_agent_pc_probe import PcProbeStats

NODE = "node//synthetic-pc-one"
OTHER = "node//synthetic-pc-two"
DISK = {"path": "C:/", "name": "System", "kind": "fixed", "free_bytes": 200, "total_bytes": 500}
USB = {"path": "E:/", "name": "USB", "kind": "removable", "free_bytes": None, "total_bytes": None}


def answer(drives):
    encoded = base64.b64encode(json.dumps(drives).encode("utf-8")).decode("ascii")
    return ("some banner\r\n" + DRIVE_MARKER + encoded + "\r\n").encode("utf-8")


class FakePort:
    """The command port's real keyword shape, so the signature check sees what production has."""

    def __init__(self, termination="no_exit_code", output=None):
        self.calls = []
        self._outcome = SimpleNamespace(
            termination=termination, exit_code=None,
            output=answer([DISK]) if output is None else output)

    def run_command(self, *, node_ref, command, timeout_seconds=None,
                    reap_idle_on_timeout=True):
        self.calls.append({"node_ref": node_ref, "command": command,
                           "timeout_seconds": timeout_seconds,
                           "reap_idle_on_timeout": reap_idle_on_timeout})
        return self._outcome


def port_returning(termination="no_exit_code", output=None):
    return FakePort(termination, output)


@contextmanager
def line_of(trace, node):
    trace.append(("enter", node))
    try:
        yield
    finally:
        trace.append(("leave", node))


def fake_executor(port):
    trace = []
    executor = SimpleNamespace(_command_port=port, trace=trace,
                               _console_lock=lambda node: line_of(trace, node))
    return executor


def test_the_script_is_one_read_only_ascii_line_with_no_console_expression():
    script = DRIVE_COMMAND_SCRIPT
    assert script.isascii() and "\n" not in script and "\r" not in script
    assert '"' not in script and "`" not in script
    assert script.count(DRIVE_MARKER) == 1
    lowered = script.lower()
    for forbidden in ("eval", "invoke-expression", "iex ", "remove-", "set-", "stop-", "start-",
                      "new-", "out-file", "add-content", "restart-", "invoke-command"):
        assert forbidden not in lowered, forbidden
    assert "get-ciminstance -classname win32_logicaldisk" in lowered


@pytest.mark.skipif(sys.platform != "win32" or shutil.which("powershell.exe") is None,
                    reason="needs Windows PowerShell")
def test_real_windows_powershell_answers_a_valid_drive_list():
    done = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", DRIVE_COMMAND_SCRIPT],
        capture_output=True, timeout=120)
    assert done.returncode == 0
    drives = parse_drive_output(done.stdout)
    assert drives, "this PC has at least one drive"
    assert all(re.fullmatch(r"[A-Z]:/", row["path"]) for row in drives)
    assert len(done.stdout.decode("utf-8", "replace").strip().splitlines()) == 1


def test_a_drive_answer_is_validated_and_a_failure_is_never_an_empty_list():
    assert parse_drive_output(answer([USB, {**DISK, "path": "c:"}])) == [DISK, USB]
    assert parse_drive_output(answer([])) == []  # a PC that really has no drive
    for raw in (
        b"", None, "text", b"no marker here\r\n",
        (DRIVE_MARKER + "not base64!!").encode(),
        (DRIVE_MARKER + base64.b64encode(b"{}").decode()).encode(),
        answer([{**DISK, "free_bytes": 900}]),          # free above total
        answer([{**DISK, "kind": "invented"}]),
        answer([DISK, DISK]),
    ):
        assert parse_drive_output(raw) is None


def test_one_command_goes_to_each_requested_pc_and_a_busy_pc_gets_none():
    run = Mock(return_value=answer([DISK]))
    source = MeshDriveCommandSource(run=run, busy=lambda node: node == OTHER)
    rows = source([OTHER, NODE, NODE, "", None])
    assert rows == [{"device_id": NODE, "drives": [DISK]}]
    assert [call.args for call in run.call_args_list] == [(NODE,)]


def test_a_failed_command_gives_no_row_and_no_second_command_to_that_pc():
    run = Mock(side_effect=[OSError("synthetic lost reply"), answer([USB])])
    source = MeshDriveCommandSource(run=run)
    rows = source([NODE, OTHER])
    assert rows == [{"device_id": OTHER, "drives": [USB]}]
    assert [call.args for call in run.call_args_list] == [(NODE,), (OTHER,)]
    assert MeshDriveCommandSource(run=Mock(return_value=None))([NODE]) == []


def test_the_commands_are_counted_for_the_pc_probe_line(monkeypatch):
    stats = PcProbeStats()
    monkeypatch.setattr(drive_command, "STATS", stats)
    MeshDriveCommandSource(run=Mock(return_value=answer([DISK])))([NODE, OTHER])
    assert stats.take_line().endswith("sent=0 downloads=0 drive_on_demand=2")


def test_the_executor_sends_one_plain_command_on_the_pcs_console_line():
    port = port_returning()
    executor = fake_executor(port)
    assert run_drive_command(executor, NODE) == answer([DISK])
    assert len(port.calls) == 1
    options = port.calls[0]
    assert options["node_ref"] == NODE and options["command"] == DRIVE_COMMAND_SCRIPT
    assert options["timeout_seconds"] == DRIVE_COMMAND_SECONDS
    assert options["reap_idle_on_timeout"] is False  # a drive list never ends a process
    assert executor.trace == [("enter", NODE), ("leave", NODE)]


def test_a_port_without_the_reap_option_is_called_without_it():
    class OldPort:
        def __init__(self):
            self.options = None

        def run_command(self, *, node_ref, command, timeout_seconds=None):
            self.options = {"node_ref": node_ref, "timeout_seconds": timeout_seconds}
            return SimpleNamespace(termination="exited", exit_code=0, output=answer([DISK]))

    port = OldPort()
    assert run_drive_command(fake_executor(port), NODE) == answer([DISK])
    assert port.options == {"node_ref": NODE, "timeout_seconds": DRIVE_COMMAND_SECONDS}


@pytest.mark.parametrize("termination", ["timed_out", "no_reply", "bad_reply", "output_too_large"])
def test_an_unfinished_command_is_not_a_drive_list(termination):
    assert run_drive_command(fake_executor(port_returning(termination)), NODE) is None


def test_without_a_command_port_nothing_is_sent():
    assert run_drive_command(fake_executor(None), NODE) is None


def test_the_console_line_reports_busy_only_while_an_exchange_holds_it():
    node = "node//synthetic-busy-line"
    assert concurrency.console_line_busy(node) is False
    with concurrency.console_line(node):
        assert concurrency.console_line_busy(node) is True
    assert concurrency.console_line_busy(node) is False


def test_the_real_command_port_takes_the_options_the_drive_command_passes():
    import inspect

    from kagent.local_agent_meshcentral_command_port import MeshCentralCliCommandPort

    parameters = inspect.signature(MeshCentralCliCommandPort.run_command).parameters
    for name in ("node_ref", "command", "timeout_seconds", "reap_idle_on_timeout"):
        assert name in parameters


def test_the_real_executor_builds_a_source_that_sends_one_command_per_pc():
    lane = OracleMeshExecutor(chat_origin="https://chat.example.test",
                              channel_secret="synthetic-channel-secret", read_port=Mock(),
                              queue_origin="http://127.0.0.1:8797")
    lane._command_port = port_returning()
    source = lane.drive_command_source()
    assert isinstance(source, MeshDriveCommandSource)
    assert source([NODE]) == [{"device_id": NODE, "drives": [DISK]}]
    assert len(lane._command_port.calls) == 1


def test_one_request_is_one_read_even_when_the_read_fails_and_the_queue_still_lists_the_pc():
    clock, requested, sent = [0.0], [NODE], []
    source = Mock(return_value=[])  # every read fails: no row

    def post(path, payload):
        if path == DRIVE_TARGETS_PATH:
            return 200, {"ok": True, "device_ids": [NODE], "requested": list(requested)}
        assert path == DRIVES_PATH
        sent.append(payload)
        return 200, {"ok": True}

    reporter = MeshDriveReporter(post=post, source=source, on_demand=True, clock=lambda: clock[0])
    for _ in range(4):  # four thirty-second rounds, all inside one ask
        assert reporter.tick() == 0
        clock[0] += 30
    assert source.call_count == 1
    clock[0] += 1  # past the ask: a new request is a new read
    assert reporter.tick() == 0
    assert source.call_count == 2
    assert sent == []

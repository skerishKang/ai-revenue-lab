"""#261202: a PC is read for its helper report only when somebody asked, with the probe switch off.

The helper report (release, parser digest, whether the helper can take a command) was kept fresh by a
round of the executor about every 51 seconds. With that round off, a reader that needs the report asks
for it through the queue and the executor reads that one PC once. These tests fix what the executor side
of that does, with no live PC: the one command that reads the helper's facts and its small files, the
reader that reports it (fetching no file through the agent), the loop that listens for asks, and the
probe line that stays at zero.
"""
from __future__ import annotations

import base64
import contextlib
import json
import shutil
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from kagent import local_agent_mesh_drive_reporter as reporter_module
from kagent.local_agent_mesh_drive_reporter import (
    DRIVE_REFRESH_SECONDS, DRIVE_TARGETS_PATH, HELPER_SERVED_SECONDS, MeshDriveReporter,
    ON_DEMAND_PACE_SECONDS, ON_DEMAND_RETRY_SECONDS, TARGETS_WAIT_SECONDS,
)
from kagent.local_agent_mesh_evidence import (
    EvidenceCounter, helper_reader, start_on_demand_evidence,
)
from kagent.local_agent_mesh_helper_command import (
    HELPER_COMMAND_SCRIPT, HELPER_FILES_MARKER, HELPER_MARKER, MeshHelperCommandSource,
    parse_helper_output, run_helper_command,
)
from kagent.local_agent_mesh_helper_ready import HELPER_READY_PATH
from kagent.local_agent_pc_probe import PcProbeStats

NODE = "node//synthetic-pc-one"
OTHER = "node//synthetic-pc-two"
SHA = "a" * 64
FLAGS = {"task_present": True, "install_dir_present": True, "pipe_open": True,
         "interactive_session": True}


def marker_output(flags=None):
    body = json.dumps(FLAGS if flags is None else flags).encode()
    return ("banner\r\n" + HELPER_MARKER + base64.b64encode(body).decode() + "\r\n").encode()


# -- the one command ---------------------------------------------------------------------------

def test_the_helper_command_is_one_line_in_single_quotes_and_only_reads():
    assert "\n" not in HELPER_COMMAND_SCRIPT and '"' not in HELPER_COMMAND_SCRIPT
    lowered = HELPER_COMMAND_SCRIPT.lower()
    for writer in ("set-", "new-item", "remove-", "start-process", "stop-", "invoke-", "out-file",
                   "add-content", "copy-", "move-", "rename-", "schtasks", "icacls", "reg ", "net "):
        assert writer not in lowered, writer
    # It never touches the helper's secret file or opens the pipe it looks for.
    assert "secret" not in lowered and "namedpipeclientstream" not in lowered
    assert "[io.directory]::getfiles" in lowered


def test_a_good_answer_is_a_closed_readiness_observation():
    state = parse_helper_output(marker_output())
    assert state == {**FLAGS, "helper_build": None}


@pytest.mark.parametrize("raw", [
    None, "text", b"", b"no marker here", (HELPER_MARKER + "not-base64!").encode(),
    marker_output({**FLAGS, "pipe_open": "yes"}), marker_output({"pipe_open": True}),
    marker_output({**FLAGS, "user": "somebody"}), marker_output([1, 2]),
])
def test_anything_else_is_no_answer_never_a_not_ready(raw):
    assert parse_helper_output(raw) is None


def test_a_value_the_pc_could_not_read_stays_unknown():
    state = parse_helper_output(marker_output({**FLAGS, "pipe_open": None, "interactive_session": None}))
    assert state["pipe_open"] is None and state["interactive_session"] is None
    assert state["task_present"] is True


@pytest.mark.skipif(sys.platform != "win32" or shutil.which("powershell") is None,
                    reason="runs the real script in Windows PowerShell")
def test_the_real_script_in_windows_powershell_answers_in_the_shape_the_server_reads(tmp_path):
    path = tmp_path / "helper.ps1"
    path.write_text(HELPER_COMMAND_SCRIPT, encoding="utf-8")
    done = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(path)],
        capture_output=True, timeout=60, check=False)
    state = parse_helper_output(done.stdout)
    assert state is not None, done.stdout[:200]
    assert set(state) == {*FLAGS, "helper_build"}
    assert all(state[key] in (True, False, None) for key in FLAGS)


# -- the command source ------------------------------------------------------------------------

def test_a_busy_pc_a_failed_command_and_a_wrong_answer_give_no_row_and_the_rest_are_asked():
    answers = {NODE: marker_output(), OTHER: b"banner only"}
    counted = []
    source = MeshHelperCommandSource(
        run=lambda node: answers[node], busy=lambda node: node == "node//busy",
        on_command=counted.append)
    rows = source([OTHER, NODE, "node//busy", NODE])
    assert rows == [{"device_id": NODE, "helper": {**FLAGS, "helper_build": None}}]
    assert len(counted) == 2  # the busy PC was not asked, and each PC is asked once
    boom = MeshHelperCommandSource(run=Mock(side_effect=OSError("synthetic")))
    assert boom([NODE]) == []


def test_run_helper_command_uses_the_executors_own_line_and_port_and_reaps_nothing():
    calls = []

    class Port:
        def run_command(self, *, node_ref, command, timeout_seconds=None, reap_idle_on_timeout=True):
            calls.append((node_ref, command, timeout_seconds, reap_idle_on_timeout))
            return SimpleNamespace(termination="exited", exit_code=0, output=marker_output())

    executor = SimpleNamespace(_command_port=Port(), _console_lock=lambda node: contextlib.nullcontext())
    assert parse_helper_output(run_helper_command(executor, NODE)) is not None
    assert calls == [(NODE, HELPER_COMMAND_SCRIPT, 30, False)]
    executor._command_port = SimpleNamespace(run_command=lambda **kw: SimpleNamespace(
        termination="no_reply", exit_code=None, output=b""))
    assert run_helper_command(executor, NODE) is None


# -- the reader: one command says everything, reported once ------------------------------------

STATUS = json.dumps({"status": "installed", "sha256": SHA, "version": "0.3.0-rc5",
                     "parser_sha256": "b" * 64, "update_result": "current", "auto_update": True}).encode()
UPDATER = "c" * 64


def answer_output(flags=None):
    """What a PC prints for the one command: its four facts, then what its small files say."""
    files = {"status": base64.b64encode(STATUS).decode(), "updater_source_sha256": UPDATER,
             "updater_task_present": True}
    return marker_output(flags) + (
        HELPER_FILES_MARKER + base64.b64encode(json.dumps(files).encode()).decode() + "\r\n").encode()


class RigExecutor:
    def __init__(self, *, flags_output=None, busy=False):
        self.posted = []
        self.reads = []
        self.commands = []
        self._queue_origin = "http://queue.invalid"
        self._claim_gate = None
        self._console_lock = lambda node: contextlib.nullcontext()
        self._read_port = SimpleNamespace(read_bytes=self._read)
        self._command_port = SimpleNamespace(run_command=self._command, _sysinfo_port=None)
        self._flags_output = answer_output() if flags_output is None else flags_output
        self.busy = busy
        self.drive_command_source = Mock(return_value=lambda ids: [])

    def _post(self, path, payload):
        self.posted.append((path, payload))
        return 200, {"ok": True}

    def _read(self, *, node_ref, file_path, timeout_seconds, max_bytes):
        # The agent's file transfer: a helper report must never use it (a transfer that is cut short
        # keeps the file from being replaced until the agent restarts).
        self.reads.append(file_path)
        raise AssertionError("a helper report fetched a file through the agent: " + file_path)

    def _command(self, *, node_ref, command, timeout_seconds=None, reap_idle_on_timeout=True):
        self.commands.append(command)
        return SimpleNamespace(termination="exited", exit_code=0, output=self._flags_output)


# 2026-12-02 (same day, later): these three were written for a reader that fetched the status file
# through the agent's file transfer. That transfer is what left an updater script open inside an agent
# for days, so the reader no longer uses it. What they pin is the same (one command, one report that
# can say ready, an ask that is not a probe); where the file facts come from changed, and a busy line
# now reports nothing instead of a half-report made from a file transfer.
def test_one_ask_is_one_command_and_one_report_that_can_say_ready_with_no_file_transfer():
    executor = RigExecutor()
    lines = []
    read = helper_reader(executor, print_line=lines.append)
    assert read([NODE]) == 1
    assert len(executor.commands) == 1 and executor.commands[0] == HELPER_COMMAND_SCRIPT
    assert executor.reads == [], "no file is fetched through the agent"
    reports = [payload for path, payload in executor.posted if path == HELPER_READY_PATH]
    assert len(reports) == 1 and reports[0]["device_id"] == NODE
    helper = reports[0]["helper"]
    # The helper's own facts and what its files say, in one report from one command.
    assert helper["pipe_open"] is True and helper["task_present"] is True
    assert helper["helper_sha256"] == SHA and helper["helper_version"] == "0.3.0-rc5"
    assert helper["parser_sha256"] == "b" * 64
    assert helper["updater_source_sha256"] == UPDATER and helper["updater_task_present"] is True
    assert lines == ["oracle-mesh-executor evidence_read kind=helper pcs=1 commands=1 downloads=0 reports=1"]
    assert NODE not in lines[0] and "C:" not in lines[0]


def test_a_busy_line_reads_nothing_and_reports_nothing():
    executor = RigExecutor()
    lines = []
    with patch("kagent.local_agent_mesh_concurrency.console_line_busy", return_value=True):
        read = helper_reader(executor, print_line=lines.append)
        assert read([NODE]) == 0
    assert executor.commands == [] and executor.reads == []
    assert [path for path, _ in executor.posted if path == HELPER_READY_PATH] == []
    assert lines == ["oracle-mesh-executor evidence_read kind=helper pcs=1 commands=0 downloads=0 reports=0"]


def test_an_ask_read_is_not_counted_as_a_probe():
    from kagent.local_agent_pc_probe import STATS

    STATS.configure(False)
    STATS.take_line()  # start a window of our own
    executor = RigExecutor()
    helper_reader(executor, print_line=lambda line: None)([NODE])
    assert len(executor.commands) == 1 and executor.reads == [], "the PC was read, with one command"
    # The ten-minute line is the probe's: an asked-for read leaves it at zero.
    assert STATS.take_line() == "oracle-mesh-executor pc_probe mode=off sent=0 downloads=0 drive_on_demand=0"


# -- the loop that listens ----------------------------------------------------------------------

class Queue:
    """A queue whose asks a test sets; records every call the loop makes."""

    def __init__(self):
        self.helper = []
        self.drives = []
        self.calls = []
        self.status = 200

    def post(self, path, payload):
        self.calls.append((path, dict(payload)))
        if path == DRIVE_TARGETS_PATH:
            return self.status, {"ok": self.status == 200, "device_ids": [NODE, OTHER],
                                 "requested": list(self.drives), "requested_helper": list(self.helper)}
        return 200, {"ok": True}


def loop(queue, read, *, wait=TARGETS_WAIT_SECONDS, clock=None):
    return MeshDriveReporter(post=queue.post, source=lambda ids: [], on_demand=True, helper_read=read,
                             wait_seconds=wait, clock=clock or (lambda: 0.0))


def test_a_listening_loop_with_nothing_asked_reads_no_pc_at_all():
    queue, read, drive = Queue(), Mock(), Mock(return_value=[])
    reporter = MeshDriveReporter(post=queue.post, source=drive, on_demand=True, helper_read=read,
                                 wait_seconds=TARGETS_WAIT_SECONDS)
    for _ in range(50):
        assert reporter.tick() == 0
    read.assert_not_called()
    drive.assert_not_called()
    assert {path for path, _ in queue.calls} == {DRIVE_TARGETS_PATH}  # it only asks the queue


def test_the_call_to_the_queue_listens_for_a_few_seconds():
    queue = Queue()
    loop(queue, Mock()).tick()
    assert queue.calls == [(DRIVE_TARGETS_PATH, {"wait_seconds": TARGETS_WAIT_SECONDS})]
    assert 0 < TARGETS_WAIT_SECONDS <= 5


def test_an_asked_for_pc_is_read_once_and_again_only_after_the_queues_own_window():
    queue, read = Queue(), Mock()
    now = [0.0]
    reporter = loop(queue, read, clock=lambda: now[0])
    queue.helper = [NODE]
    reporter.tick()
    reporter.tick()  # the queue still lists it: it is not read again
    now[0] += HELPER_SERVED_SECONDS - 1
    reporter.tick()
    assert read.call_count == 1 and read.call_args.args == ([NODE],)
    now[0] += 2
    reporter.tick()
    assert read.call_count == 2


def test_several_pcs_are_read_in_one_call_in_a_fixed_order():
    queue, read = Queue(), Mock()
    queue.helper = [OTHER, NODE]
    loop(queue, read).tick()
    read.assert_called_once_with(sorted([NODE, OTHER]))


def test_a_failing_helper_read_does_not_stop_the_drive_list_for_the_same_call():
    queue = Queue()
    queue.drives = [NODE]
    queue.helper = [OTHER]
    sent = []
    source = Mock(return_value=[{"device_id": NODE, "drives": [
        {"path": "C:/", "name": "C", "kind": "fixed", "free_bytes": 1, "total_bytes": 2}]}])
    reporter = MeshDriveReporter(post=lambda p, b: (sent.append(p) or queue.post(p, b)), source=source,
                                 on_demand=True, helper_read=Mock(side_effect=RuntimeError("synthetic")),
                                 wait_seconds=TARGETS_WAIT_SECONDS)
    assert reporter.tick() == 1
    assert reporter_module.DRIVES_PATH in sent


def test_a_queue_that_does_not_know_how_to_wait_is_asked_the_old_way():
    queue = Queue()
    queue.status = 400
    reporter = loop(queue, Mock())
    reporter.tick()
    reporter.tick()
    assert queue.calls[0][1] == {"wait_seconds": TARGETS_WAIT_SECONDS}
    assert queue.calls[1][1] == {}
    assert reporter._pause(0.0, False) == DRIVE_REFRESH_SECONDS


def test_the_pause_follows_what_the_call_found():
    queue, read = Queue(), Mock()
    now = [100.0]
    reporter = loop(queue, read, clock=lambda: now[0])
    queue.helper = [NODE]
    reporter.tick()
    assert reporter._pause(100.0, True) == 0, "an ask was read: look again at once"
    queue.helper = []
    reporter.tick()
    assert reporter._pause(100.0, True) == ON_DEMAND_PACE_SECONDS, "answered at once with nothing new"
    assert reporter._pause(100.0 - TARGETS_WAIT_SECONDS, True) == 0, "the queue held the call, so the wait was honoured"
    assert reporter._pause(100.0, False) == ON_DEMAND_RETRY_SECONDS


# -- the entrypoint ----------------------------------------------------------------------------

def test_the_switch_off_makes_the_on_demand_loop_the_executors_drive_reporter():
    executor = RigExecutor()
    reporter = start_on_demand_evidence(executor, probing=False)
    assert executor._drive_reporter is reporter
    assert reporter._on_demand is True and reporter._wait_seconds == TARGETS_WAIT_SECONDS
    assert reporter._helper_read is not None
    assert not hasattr(executor, "_evidence_reporter")


def test_the_switch_on_starts_a_loop_of_its_own_beside_the_old_rounds():
    executor = RigExecutor()
    with patch.object(MeshDriveReporter, "start") as start:
        reporter = start_on_demand_evidence(executor, probing=True)
    start.assert_called_once_with()
    assert executor._evidence_reporter is reporter
    assert not hasattr(executor, "_drive_reporter")


def test_without_a_queue_nothing_is_started():
    executor = RigExecutor()
    executor._queue_origin = None
    assert start_on_demand_evidence(executor, probing=False) is None

"""#261202: a helper report is read without the agent's file transfer, so a read cannot keep a file from being replaced.

What happened. A PC's updater script could not be replaced for days: every registration ended with
"file in use" (IOException 0x80070020) after the updater's whole 19.5 s of retries. Nothing was reading
the file at those moments. One file transfer of that script had been cut short when the executor
restarted 0.15 s after the agent opened the file (2026-11-29). The agent's transfer opens a file so that
nobody else may write, rename or delete it and closes it only when it sends the last block; a transfer
that never gets there stays open inside the agent until the agent restarts. The same thing happened to
the helper's status file a day later, and the helper's own updater has failed on that PC since.

What is fixed here. The helper report (the status file, the updater script's digest, the updater task)
is no longer fetched through that transfer, in the read somebody asks for and in the old round alike.
One remote command reads it: each file is opened so that others may read, write, rename and delete it,
for the milliseconds the read takes, in a process that ends with the command. These tests pin that
nothing in a helper report goes through the read port again, and that the facts reported are the same.
"""
from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import shutil
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from kagent.local_agent_mesh_evidence import (
    ROUND_HELPER_SECONDS, helper_reader, round_helper_commands,
)
from kagent.local_agent_mesh_helper_command import (
    HELPER_COMMAND_SCRIPT, HELPER_FILES_MARKER, HELPER_MARKER, STATUS_FILE_MAX_BYTES,
    UPDATER_SOURCE_MAX_BYTES, helper_observation, parse_helper_files,
)
from kagent.local_agent_mesh_helper_ready import (
    HELPER_READY_PATH, HELPER_READY_SWITCH, HelperStatusReadFallback, _file_state,
    attach_helper_ready,
)
from kagent.local_agent_oracle_mesh_executor import OracleMeshExecutor
from kagent.local_agent_pc_probe import STATS

NODE = "node//synthetic-pc-one"
OTHER = "node//synthetic-pc-two"
SHA = "a" * 64
UPDATER = "c" * 64
FLAGS = {"task_present": True, "install_dir_present": True, "pipe_open": True,
         "interactive_session": True}
STATUS = json.dumps({"status": "installed", "sha256": SHA, "version": "0.3.0-rc5",
                     "parser_sha256": "b" * 64, "update_result": "current", "auto_update": True,
                     "device_id": "0f" * 16, "user": "somebody"}).encode()
ON = {HELPER_READY_SWITCH: "1"}


def _line(marker, value):
    return marker + base64.b64encode(json.dumps(value).encode()).decode() + "\r\n"


def answer(*, flags=None, status=STATUS, digest=UPDATER, task=True, files=True):
    """What a PC prints for the one command."""
    text = "banner\r\n" + _line(HELPER_MARKER, FLAGS if flags is None else flags)
    if files is True:
        files = {"status": None if status is None else base64.b64encode(status).decode(),
                 "updater_source_sha256": digest, "updater_task_present": task}
    if files is not None:
        text += _line(HELPER_FILES_MARKER, files)
    return text.encode()


def refusing_port():
    """The agent's file transfer. Any use of it by a helper report is the bug this file is about."""
    return SimpleNamespace(read_bytes=Mock(side_effect=AssertionError("a file was fetched through the agent")))


def reports(posted):
    return [payload for path, payload in posted if path == HELPER_READY_PATH]


# -- the command opens files so that nobody is kept from replacing them --------------------------

def test_the_command_opens_its_three_files_so_that_others_may_write_rename_and_delete_them():
    script = HELPER_COMMAND_SCRIPT
    opens = script.split("[IO.File]::Open(")[1:]
    assert len(opens) == 3
    assert "helper-status.json" in opens[0] and "update.ps1" in opens[1]
    # #7978: the user session's own share list is the third read, by the same rule.
    assert "$sharePath" in opens[2]
    for call in opens:
        # Read access; others keep read, write and delete (rename and replace need delete).
        assert call.split(");", 1)[0].endswith("'Open', 'Read', 'ReadWrite,Delete'")
    # Whatever was opened is closed in a finally, in the same statement that opened it.
    assert script.count("finally { if ($s) { $s.Dispose() } }") == 1
    assert script.count("finally { if ($fs) { $fs.Dispose() } }") == 1
    assert script.count("finally { if ($h) { $h.Dispose() }; if ($s) { $s.Dispose() } }") == 1
    lowered = script.lower()
    # No other way of reading a file's content: each of these opens it so that it cannot be replaced.
    for reader in ("get-content", "readallbytes", "readalltext", "readalllines", "openread", "get-filehash",
                   "streamreader", "filestream", "openfile"):
        assert reader not in lowered, reader
    assert "\n" not in script and '"' not in script


def test_the_bounds_are_the_ones_the_file_transfer_used():
    assert STATUS_FILE_MAX_BYTES == 8192 and UPDATER_SOURCE_MAX_BYTES == 131072
    assert "$s.Length -le 8192" in HELPER_COMMAND_SCRIPT and "$s.Length -le 131072" in HELPER_COMMAND_SCRIPT


# -- the answer ------------------------------------------------------------------------------------

def test_one_answer_is_the_same_observation_the_file_transfer_gave():
    state = helper_observation(answer())
    from_file, reason = _file_state(STATUS)
    assert reason == "observed"
    # Every fact the status file gave, by the same rules, and nothing of the file itself (no user name).
    for key, value in from_file.items():
        if key not in FLAGS:
            assert state[key] == value, key
    assert state["helper_sha256"] == SHA and state["helper_version"] == "0.3.0-rc5"
    assert state["parser_sha256"] == "b" * 64 and state["update_result"] == "current"
    assert state["helper_install_ref_sha256"] == hashlib.sha256(("0f" * 16).encode()).hexdigest()
    assert "somebody" not in json.dumps(state)
    # The updater, as the transfer reported it: its script's digest and its task being there.
    assert state["updater_source_present"] is True and state["updater_source_sha256"] == UPDATER
    assert state["updater_task_present"] is True
    # And what only the command can say.
    assert all(state[key] is True for key in FLAGS)


def test_what_was_not_read_is_not_known_and_never_reported_as_missing():
    state = helper_observation(answer(status=None, digest=None, task=None))
    assert state == {**FLAGS, "helper_build": None}
    for key in ("helper_status_present", "updater_source_present", "updater_task_present"):
        assert key not in state


def test_a_status_file_that_is_not_an_installed_record_is_present_and_says_no_release():
    state = helper_observation(answer(status=b'{"status": "pending"}'))
    assert state["helper_status_present"] is True and state["helper_build"] is None
    assert "helper_sha256" not in state or state["helper_sha256"] is None
    assert state["updater_source_sha256"] == UPDATER  # the updater half does not depend on it


def test_an_answer_without_a_file_half_is_the_four_facts_alone():
    assert helper_observation(answer(files=None)) == {**FLAGS, "helper_build": None}
    assert helper_observation(b"banner only") is None
    assert helper_observation(None) is None


GOOD = {"status": base64.b64encode(STATUS).decode(), "updater_source_sha256": UPDATER,
        "updater_task_present": True}


@pytest.mark.parametrize("files", [
    {**GOOD, "status": "not base64!"}, {**GOOD, "status": 7},
    {**GOOD, "status": base64.b64encode(b"x" * (STATUS_FILE_MAX_BYTES + 1)).decode()},
    {**GOOD, "updater_source_sha256": "C" * 64}, {**GOOD, "updater_source_sha256": "c" * 63},
    {**GOOD, "updater_task_present": False}, {**GOOD, "updater_task_present": "yes"},
    {**GOOD, "path": "C:/somewhere"}, {"status": None}, [1, 2], "text",
])
def test_a_file_half_in_any_other_shape_is_no_file_half(files):
    raw = answer(files=files)
    assert parse_helper_files(raw) is None
    # The four facts are still an answer; nothing is invented for the files.
    assert helper_observation(raw) == {**FLAGS, "helper_build": None}


def test_a_good_file_half_parses_to_bytes_a_digest_and_a_presence():
    assert parse_helper_files(answer()) == {
        "status": STATUS, "updater_source_sha256": UPDATER, "updater_task_present": True}
    assert parse_helper_files(answer(status=b"", digest=None, task=None)) == {
        "status": b"", "updater_source_sha256": None, "updater_task_present": None}
    assert parse_helper_files(b"no marker") is None and parse_helper_files("text") is None


# -- the reader somebody asked for ---------------------------------------------------------------

class Rig:
    """An executor whose PC answers the one command and whose file transfer must stay unused."""

    def __init__(self, output=None, *, sysinfo=None):
        self.posted = []
        self.commands = []
        self.output = answer() if output is None else output
        self._queue_origin = "http://queue.invalid"
        self._claim_gate = None
        self._console_lock = lambda node: contextlib.nullcontext()
        self._read_port = refusing_port()
        self._command_port = SimpleNamespace(run_command=self._command, _sysinfo_port=sysinfo)

    def _post(self, path, payload):
        self.posted.append((path, payload))
        return 200, {"ok": True}

    def _command(self, *, node_ref, command, timeout_seconds=None, reap_idle_on_timeout=True):
        self.commands.append((node_ref, command))
        output = self.output(node_ref) if callable(self.output) else self.output
        return SimpleNamespace(termination="exited", exit_code=0, output=output)


def test_an_asked_for_read_is_one_command_and_never_a_file_transfer(capsys):
    rig = Rig()
    lines = []
    assert helper_reader(rig, print_line=lines.append)([NODE]) == 1
    assert rig.commands == [(NODE, HELPER_COMMAND_SCRIPT)]
    rig._read_port.read_bytes.assert_not_called()
    helper = reports(rig.posted)[0]["helper"]
    assert helper["helper_sha256"] == SHA and helper["updater_source_sha256"] == UPDATER
    assert helper["pipe_open"] is True
    assert lines == ["oracle-mesh-executor evidence_read kind=helper pcs=1 commands=1 downloads=0 reports=1"]
    assert "source=command" in capsys.readouterr().out


@pytest.mark.parametrize("output", [
    answer(status=None, digest=None, task=None),          # nothing could be read from the files
    answer(status=b"not json"), answer(status=b'{"status": "pending"}'),   # a status file with no release
    answer(digest=None), answer(task=None),               # the updater half missing
    answer(files=None),                                   # an answer with the four facts only
])
def test_a_report_that_lacks_a_file_fact_is_sent_as_it_is_and_no_file_is_fetched_to_fill_it(output):
    rig = Rig(output)
    assert helper_reader(rig, print_line=lambda line: None)([NODE]) == 1
    rig._read_port.read_bytes.assert_not_called()
    helper = reports(rig.posted)[0]["helper"]
    assert helper["pipe_open"] is True  # what was read is still reported


def test_a_pc_that_does_not_answer_is_not_reported_and_no_file_is_fetched_instead(capsys):
    rig = Rig(lambda node: b"banner only" if node == OTHER else answer())
    lines = []
    assert helper_reader(rig, print_line=lines.append)([NODE, OTHER]) == 1
    rig._read_port.read_bytes.assert_not_called()
    assert [report["device_id"] for report in reports(rig.posted)] == [NODE]
    assert lines == ["oracle-mesh-executor evidence_read kind=helper pcs=2 commands=2 downloads=0 reports=1"]
    out = capsys.readouterr().out
    assert "source=command attempts=0 read=unavailable reason=no_valid_reply report=not_attempted" in out
    assert NODE not in out and OTHER not in out


def test_the_agents_own_program_is_not_fetched_for_its_version_either():
    # The server's stored node record gives the version; with none, the version stays unknown.
    rig = Rig()
    helper_reader(rig, print_line=lambda line: None)([NODE])
    assert "mesh_agent_version" not in reports(rig.posted)[0]["helper"]
    rig._read_port.read_bytes.assert_not_called()
    stamp = "2026-02-15T09:30:00.000Z"
    known = Rig(sysinfo=SimpleNamespace(read_commit_date=lambda node: (stamp, "observed")))
    helper_reader(known, print_line=lambda line: None)([NODE])
    assert reports(known.posted)[0]["helper"]["mesh_agent_version"] == stamp
    known._read_port.read_bytes.assert_not_called()


def test_the_default_reader_still_fetches_files_only_where_it_is_asked_to():
    # A caller that passes nothing gets the reader as it was; fetching no file is chosen with file_reads=False.
    port = SimpleNamespace(read_bytes=Mock(return_value=STATUS))
    posted = []
    old = HelperStatusReadFallback(post=lambda p, b: (posted.append((p, b)) or (200, {"ok": True})),
                                   read_port=port)
    assert old.observe(None, [NODE]) == 1 and port.read_bytes.call_count >= 1
    quiet = refusing_port()
    new = HelperStatusReadFallback(post=lambda p, b: (200, {"ok": True}), read_port=quiet, file_reads=False)
    assert new.observe(None, [NODE]) == 0
    quiet.read_bytes.assert_not_called()


# -- the old round (the probe switch on) ----------------------------------------------------------

def attached(command_rows, *, post=None, port=None):
    source = Mock()
    posted = []
    reporter = attach_helper_ready(
        source, ON, post=post or (lambda p, b: (posted.append((p, b)) or (200, {"ok": True}))),
        read_port=port or refusing_port(), command_rows=command_rows)
    assert reporter is not None
    return source.observe_helper_ready.call_args.args[0], posted


def test_the_round_reads_a_pc_with_the_command_and_fetches_no_file():
    port = refusing_port()
    asked = []

    def command_rows(nodes):
        asked.append(list(nodes))
        return nodes, [{"device_id": node, "helper": helper_observation(answer())} for node in nodes]

    observe, posted = attached(command_rows, port=port)
    for _ in range(5):  # the console describes nobody, as in production
        assert observe(None, [NODE, OTHER]) == 2
    port.read_bytes.assert_not_called()
    assert asked == [[NODE, OTHER]] * 5
    assert {report["device_id"] for report in reports(posted)} == {NODE, OTHER}
    assert all(report["helper"]["updater_source_sha256"] == UPDATER for report in reports(posted))


def test_a_pc_the_console_described_is_not_asked_and_a_pc_not_asked_this_round_is_left_alone(capsys):
    described = {"device_id": NODE, "helper": helper_observation(answer())}
    calls = []

    def command_rows(nodes):
        calls.append(list(nodes))
        return [], []  # not due this round

    observe, posted = attached(command_rows)
    assert observe([described], [NODE, OTHER]) == 1
    assert calls == [[OTHER]]
    assert [report["device_id"] for report in reports(posted)] == [NODE]
    # The PC that was not asked this round gets no line saying it could not be read.
    assert "report=not_attempted" not in capsys.readouterr().out


def test_a_command_source_that_fails_reports_nothing_and_fetches_nothing():
    port = refusing_port()
    observe, posted = attached(Mock(side_effect=RuntimeError("synthetic")), port=port)
    assert observe(None, [NODE]) == 0
    assert posted == []
    port.read_bytes.assert_not_called()


def test_the_round_asks_the_same_pc_again_only_every_other_round():
    rig = Rig()
    now = [1000.0]
    read = round_helper_commands(rig, clock=lambda: now[0])
    asked, rows = read([NODE])
    assert asked == [NODE] and rows[0]["helper"]["helper_sha256"] == SHA
    now[0] += 51  # the next round
    assert read([NODE]) == ([], [])
    now[0] += 51  # the one after: past the window
    asked, rows = read([NODE, OTHER])
    assert asked == [NODE, OTHER] and len(rows) == 2
    assert len(rig.commands) == 3
    # A stored report therefore stays younger than the 120 s a reader reuses it for.
    assert 51 < ROUND_HELPER_SECONDS <= 102 and 2 * 51 + 10 < 120


def test_the_rounds_commands_are_counted_as_the_probes_own_sends():
    rig = Rig()
    STATS.configure(True)
    try:
        STATS.take_line()
        round_helper_commands(rig)([NODE, OTHER])
        assert STATS.take_line() == "oracle-mesh-executor pc_probe mode=on sent=2 downloads=0 drive_on_demand=0"
    finally:
        STATS.configure(False)
        STATS.take_line()


def test_the_executor_gives_its_round_the_command_and_its_round_fetches_no_file():
    port = refusing_port()
    commands = []

    class CommandPort:
        _sysinfo_port = None

        def run_command(self, *, node_ref, command, timeout_seconds=None, reap_idle_on_timeout=True):
            commands.append((node_ref, command))
            return SimpleNamespace(termination="exited", exit_code=0, output=answer())

    lane = OracleMeshExecutor(chat_origin="https://chat.example.test", channel_secret="synthetic-channel-secret",
                              queue_origin="http://127.0.0.1:8797", read_port=port, command_port=CommandPort())
    posted = []
    lane._post = lambda path, payload: (posted.append((path, payload)) or (200, {"ok": True}))
    source = Mock()
    assert lane.start_helper_ready_reporting(source, ON) is not None
    observe = source.observe_helper_ready.call_args.args[0]
    assert observe(None, [NODE]) == 1
    assert commands == [(NODE, HELPER_COMMAND_SCRIPT)]
    port.read_bytes.assert_not_called()
    assert reports(posted)[0]["helper"]["helper_sha256"] == SHA


# -- the real command, in Windows PowerShell, on a folder of its own ------------------------------

_SHELL = shutil.which("powershell")
windows_only = pytest.mark.skipif(sys.platform != "win32" or _SHELL is None,
                                  reason="runs the real command in Windows PowerShell")


def run_real(tmp_path, data):
    script = tmp_path / "helper.ps1"
    script.write_text(HELPER_COMMAND_SCRIPT, encoding="utf-8")
    # Windows environment names are case-insensitive; a dict that keeps the
    # runner's PROGRAMDATA beside a new ProgramData can give the child the
    # runner's folder. Replace the entry rather than adding a second spelling.
    env = {key: value for key, value in os.environ.items()
           if key.casefold() != "programdata"}
    env["ProgramData"] = str(data)
    done = subprocess.run([_SHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                          capture_output=True, timeout=120, check=False, env=env)
    return done.stdout


def tree(tmp_path, *, status=STATUS, updater=b"updater script text\r\n" * 40):
    data = tmp_path / "ProgramData"
    (data / "Padiem").mkdir(parents=True)
    (data / "PadiemHelperUpdater").mkdir()
    if status is not None:
        (data / "Padiem" / "helper-status.json").write_bytes(status)
    if updater is not None:
        (data / "PadiemHelperUpdater" / "update.ps1").write_bytes(updater)
    return data, updater


@windows_only
def test_the_real_command_reads_the_status_file_and_the_updaters_digest(tmp_path):
    data, updater = tree(tmp_path)
    raw = run_real(tmp_path, data)
    files = parse_helper_files(raw)
    assert files is not None, raw[:300]
    assert files["status"] == STATUS
    assert files["updater_source_sha256"] == hashlib.sha256(updater).hexdigest()
    state = helper_observation(raw)
    assert state["helper_sha256"] == SHA and state["updater_source_present"] is True
    # Nothing it opened outlives it: both files can be renamed and deleted the moment it returns.
    for path in (data / "Padiem" / "helper-status.json", data / "PadiemHelperUpdater" / "update.ps1"):
        moved = path.with_suffix(".moved")
        path.rename(moved)
        moved.unlink()


@windows_only
def test_the_real_command_says_nothing_about_a_file_that_is_missing_or_too_large(tmp_path):
    data, _ = tree(tmp_path, status=b"x" * (STATUS_FILE_MAX_BYTES + 1),
                   updater=b"y" * (UPDATER_SOURCE_MAX_BYTES + 1))
    files = parse_helper_files(run_real(tmp_path, data))
    assert files is not None and files["status"] is None and files["updater_source_sha256"] is None
    empty = tmp_path / "second"
    empty.mkdir()
    data, _ = tree(empty, status=None, updater=None)
    raw = run_real(empty, data)
    files = parse_helper_files(raw)
    assert files is not None and files["status"] is None and files["updater_source_sha256"] is None
    state = helper_observation(raw)
    assert "helper_status_present" not in state and "updater_source_present" not in state

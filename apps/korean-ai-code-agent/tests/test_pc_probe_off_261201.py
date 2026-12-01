"""The server asks a PC nothing on its own (MESH_QUEUE_PC_PROBE off by default).

No live PC: every PC-facing call is a counting fake. Each test ends after a fixed number of
rounds or when its single assertion is made.
"""
from __future__ import annotations

import threading
from unittest.mock import Mock, patch

import pytest

from kagent.local_agent_mesh_drive_inventory import MeshDriveInventorySource
from kagent.local_agent_mesh_drive_reporter import (
    DRIVES_PATH, DRIVE_TARGETS_PATH, MeshDriveReporter,
)
from kagent.local_agent_pc_probe import (
    LINE_MARKER, PC_PROBE_SWITCH, CountedReadPort, PcProbeStats, pc_probe_enabled,
    start_line_reporting,
)

NODE = "node//synthetic-pc-one"
OTHER = "node//synthetic-pc-two"
DRIVE = {"path": "C:/", "name": "System", "kind": "fixed", "free_bytes": 200, "total_bytes": 500}
ROUNDS = 20


@pytest.fixture(autouse=True)
def _probe_stats_start_off():
    from kagent.local_agent_pc_probe import STATS

    STATS.configure(False)
    yield
    STATS.configure(False)


@pytest.mark.parametrize("value", ["1", "true", "TRUE", "on", " On "])
def test_only_an_explicit_yes_brings_the_probing_rounds_back(value):
    assert pc_probe_enabled({PC_PROBE_SWITCH: value}) is True


@pytest.mark.parametrize("env", [{}, {PC_PROBE_SWITCH: ""}, {PC_PROBE_SWITCH: "0"},
                                 {PC_PROBE_SWITCH: "off"}, {PC_PROBE_SWITCH: "no"}, None])
def test_absence_and_anything_else_is_the_new_behaviour(env):
    assert pc_probe_enabled(env) is False


def test_a_command_is_not_preceded_or_followed_by_a_console_probe_by_default():
    from kagent.local_agent_meshcentral_command_port import _line_probe_enabled

    assert _line_probe_enabled(None, {}) is False


def on_demand_reporter(requested, source, sent, **options):
    def post(path, payload):
        if path == DRIVE_TARGETS_PATH:
            return 200, {"ok": True, "device_ids": [NODE, OTHER], "requested": list(requested)}
        assert path == DRIVES_PATH
        sent.append(payload)
        return 200, {"ok": True}

    return MeshDriveReporter(post=post, source=source, on_demand=True, **options)


def test_with_nothing_requested_no_command_goes_to_any_pc():
    # (a) twenty rounds, two paired PCs, nobody asked: the PC-facing source is never called.
    source, sent = Mock(), []
    reporter = on_demand_reporter([], source, sent)
    for _ in range(ROUNDS):
        assert reporter.tick() == 0
    source.assert_not_called()
    assert sent == []


def test_a_failed_post_or_probe_adds_no_further_pc_command():
    # (b) a failure on the queue side or on the PC side is not followed by a second try
    # inside the same round, and with nothing requested the next rounds send nothing either.
    source = Mock(side_effect=OSError("synthetic disconnected PC"))
    requested, sent = [NODE], []
    reporter = on_demand_reporter(requested, source, sent)
    assert reporter.tick() == 0
    assert source.call_count == 1  # the one asked-for read, not a diagnostic after it
    requested.clear()
    for _ in range(ROUNDS):
        assert reporter.tick() == 0
    assert source.call_count == 1
    assert sent == []


def test_only_the_requested_pc_is_read_and_it_is_reported_even_when_unchanged():
    source = Mock(return_value=[{"device_id": NODE, "drives": [DRIVE]}])
    sent, clock = [], [0.0]
    reporter = on_demand_reporter([NODE], source, sent, clock=lambda: clock[0])
    assert reporter.tick() == 1
    clock[0] += 121  # the next ask: the queue made a new request
    assert reporter.tick() == 1  # the receipt time restarts the ten-minute reuse
    assert [call.args[0] for call in source.call_args_list] == [[NODE], [NODE]]
    assert [payload["device_id"] for payload in sent] == [NODE, NODE]


def test_a_queue_that_cannot_say_who_was_asked_for_reads_nobody():
    source = Mock()
    reporter = MeshDriveReporter(
        post=lambda path, payload: (200, {"ok": True, "device_ids": [NODE]}),
        source=source, on_demand=True)
    assert reporter.tick() == 0
    source.assert_not_called()


def test_the_probing_reporter_still_reads_every_active_pc():
    # (d) the old behaviour: every active PC, whatever was asked.
    source = Mock(return_value=[])
    reporter = MeshDriveReporter(
        post=lambda path, payload: (200, {"ok": True, "device_ids": [NODE, OTHER], "requested": []}),
        source=source)
    reporter.tick()
    source.assert_called_once_with([NODE, OTHER])


def test_the_bridge_counts_commands_as_a_request_when_off_and_as_probes_when_on():
    from kagent import local_agent_mesh_drive_inventory as inventory

    def bridge(stats, helper):
        runner = Mock(return_value=Mock(returncode=0, stdout="[]"))
        source = MeshDriveInventorySource(
            meshctrl_js="fixture-meshctrl.js", mesh_url="wss://127.0.0.1:4443",
            login_user="synthetic", password_provider=lambda: "x", command_runner=runner)
        if helper:
            source.observe_helper_ready(Mock(), source="1", protocol="p", keys=["pipe_open"])
        with patch.object(inventory, "STATS", stats):
            source([NODE, OTHER])

    off = PcProbeStats()
    bridge(off, helper=False)
    assert off.take_line() == LINE_MARKER + " mode=off sent=0 downloads=0 drive_on_demand=2"
    on = PcProbeStats()
    on.configure(True)
    bridge(on, helper=True)
    assert on.take_line() == LINE_MARKER + " mode=on sent=4 downloads=0 drive_on_demand=0"


def test_every_status_file_download_is_counted_and_reaches_the_line():
    stats = PcProbeStats()
    port = Mock()
    port.read_bytes.return_value = b"{}"
    counted = CountedReadPort(port, stats)
    for _ in range(3):
        assert counted.read_bytes(node_ref="x", file_path="y") == b"{}"
    assert port.read_bytes.call_count == 3
    assert stats.take_line().endswith("sent=0 downloads=3 drive_on_demand=0")
    assert stats.take_line().endswith("sent=0 downloads=0 drive_on_demand=0")  # a new window


def test_one_line_per_window_says_mode_off_with_zero_counts():
    lines = []
    seen = threading.Event()

    def emit(line):
        lines.append(line)
        seen.set()

    stop = start_line_reporting(emit=emit, interval=0.01, stats=PcProbeStats())
    try:
        assert seen.wait(5)
    finally:
        stop.set()
    assert lines[0] == LINE_MARKER + " mode=off sent=0 downloads=0 drive_on_demand=0"


ENTRY_ENV = {"ORACLE_MESH_PASSWORD_FILE": "fixture-password-path",
             "ORACLE_MESH_CHANNEL_SECRET_FILE": "fixture-channel-path",
             "ORACLE_MESH_MESHCTRL_JS": "fixture-meshctrl.js",
             "ORACLE_MESH_LOGIN_USER": "synthetic",
             "ORACLE_MESH_CHAT_ORIGIN": "https://chat.example.test",
             "ORACLE_MESH_QUEUE_ORIGIN": "http://127.0.0.1:8797",
             # A probe-era switch left on in the environment.
             "ORACLE_MESH_HELPER_READY_REPORT": "1"}


def run_entry(env):
    import kagent.local_agent_mesh_drive_inventory as inventory
    import kagent.local_agent_oracle_mesh_executor as entry
    import kagent.local_agent_pc_probe as probe

    class Stop(Exception):
        pass

    lane = Mock()
    lane.load_pending.return_value = False
    lane.run_once.side_effect = Stop
    with patch.object(entry, "deployment_secret_password_provider", return_value=Mock()), \
         patch.object(entry, "_read_secret_file", return_value="synthetic-channel-secret"), \
         patch.object(entry, "make_oracle_mesh_executor", return_value=lane), \
         patch.object(inventory, "MeshDriveInventorySource") as source, \
         patch.object(probe, "start_line_reporting") as line:
        with pytest.raises(Stop):
            entry.main(env)
    return lane, source, line, probe.STATS.enabled


def test_the_default_entrypoint_starts_no_readiness_round_and_reads_drives_on_demand():
    lane, source, line, enabled = run_entry(dict(ENTRY_ENV))
    lane.start_helper_ready_reporting.assert_not_called()
    source.assert_not_called()  # no agent console bridge is even built
    lane.start_drive_reporting.assert_called_once_with(
        lane.drive_command_source.return_value, on_demand=True)
    line.assert_called_once_with()
    assert enabled is False


@pytest.mark.parametrize("value", ["", "0", "off"])
def test_a_switch_that_is_not_yes_keeps_the_new_behaviour(value):
    lane, source, line, enabled = run_entry({**ENTRY_ENV, PC_PROBE_SWITCH: value})
    lane.start_helper_ready_reporting.assert_not_called()
    source.assert_not_called()
    lane.start_drive_reporting.assert_called_once_with(
        lane.drive_command_source.return_value, on_demand=True)
    assert enabled is False


def test_the_switch_on_brings_the_readiness_round_and_the_whole_drive_round_back():
    lane, source, line, enabled = run_entry({**ENTRY_ENV, PC_PROBE_SWITCH: "on"})
    offered_source, offered_env = lane.start_helper_ready_reporting.call_args.args
    assert offered_source is source.return_value
    lane.start_drive_reporting.assert_called_once_with(source.return_value)
    names = [call[0] for call in lane.method_calls]
    assert names.index("start_helper_ready_reporting") < names.index("start_drive_reporting")
    line.assert_called_once_with()
    assert enabled is True

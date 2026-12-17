"""#10034 B-middle — the five stop-read sites log a swallowed failure.

Each test checks one warning line with exception kind and place (never the message),
the same answer as before, and no line on the normal path.
"""
from __future__ import annotations

import io
import json
import logging
from types import SimpleNamespace

import pytest

from kagent import local_agent_mesh_concurrency as concurrency
from kagent import local_agent_meshcentral_command_port as command_port
from kagent import local_agent_oracle_background_shell as background_shell
from kagent import local_agent_oracle_mesh_executor as mesh_executor
from kagent import pc_share_deadline as share_deadline
from kagent.swallowed_failure_log import log_swallowed_failure

SECRET = "fixture-secret-message-must-not-be-logged"
DISPATCH_ID = "dsp_" + "9" * 32
NODE = "node/fixture/pc"
COMMAND = "Write-Output 'fixture'"


def _entries(caplog, module):
    return [record for record in caplog.records if record.name == module._LOG.name]


def _fields(record):
    message = record.getMessage()
    assert SECRET not in message
    payload = json.loads(message)
    assert set(payload) == {"event", "stage", "exception", "at"}
    return payload


def _broken_probe(calls=None):
    def broken():
        if calls is not None:
            calls.append(True)
        raise RuntimeError(SECRET)
    return broken


def test_the_log_line_names_the_four_fields_and_never_the_message():
    logger = logging.getLogger("kagent.test_10034.helper")
    records = []

    class _Capture(logging.Handler):
        def emit(self, record):
            records.append(record)

    handler = _Capture()
    logger.addHandler(handler)
    logger.setLevel(logging.WARNING)
    try:
        def broken():
            raise ValueError(SECRET)

        try:
            broken()
        except ValueError as exc:
            log_swallowed_failure(logger, event="fixture_event", stage="fixture_stage", exc=exc)
    finally:
        logger.removeHandler(handler)
    assert len(records) == 1
    payload = json.loads(records[0].getMessage())
    assert set(payload) == {"event", "stage", "exception", "at"}
    assert payload["event"] == "fixture_event"
    assert payload["stage"] == "fixture_stage"
    assert payload["exception"] == "ValueError"
    assert payload["at"].endswith(":broken")
    assert SECRET not in records[0].getMessage()


def test_owner_stopped_failure_logs_once_and_keeps_false(caplog):
    calls = []
    caplog.set_level(logging.WARNING, logger=concurrency._LOG.name)
    assert concurrency._owner_stopped(_broken_probe(calls)) is False
    assert calls == [True]
    entries = _entries(caplog, concurrency)
    assert len(entries) == 1
    fields = _fields(entries[0])
    assert fields["event"] == "local_agent_mesh_concurrency"
    assert fields["stage"] == "owner_stopped"
    assert fields["exception"] == "RuntimeError"
    assert fields["at"].endswith(":broken")


@pytest.mark.parametrize("probe, expected", [(lambda: True, True), (lambda: False, False), (None, False)])
def test_owner_stopped_normal_reads_log_nothing(caplog, probe, expected):
    caplog.set_level(logging.WARNING, logger=concurrency._LOG.name)
    assert concurrency._owner_stopped(probe) is expected
    assert _entries(caplog, concurrency) == []


class _Gate:
    def __init__(self, argv, password, probe):
        self.argv = argv
        self.released = True

    def start(self, stdin):
        pass

    def on_output(self, chunk, deadline, now):
        return chunk

    def close(self):
        pass


def _streaming_port(monkeypatch):
    spawned = []

    class _Proc:
        def __init__(self):
            self.stdin = None
            self.stdout = io.BytesIO(b"")
            self.stderr = io.BytesIO(b"")

        def poll(self):
            return 0

        def kill(self):
            pass

    def popen(argv, **kwargs):
        spawned.append(argv)
        return _Proc()

    monkeypatch.setattr(command_port, "BrowserSendGate", _Gate)
    port = command_port.MeshCentralCliCommandPort(
        command_runner=lambda *args, **kwargs: pytest.fail("unexpected buffered runner"),
        meshctrl_js="unused.js", login_user="fixture", password_provider=lambda: "fixture",
        url="wss://example.invalid", popen_factory=popen, host_tag="test",
    )
    return port, spawned


def test_command_port_cancel_probe_failure_logs_once_and_keeps_false(caplog, monkeypatch):
    port, spawned = _streaming_port(monkeypatch)
    caplog.set_level(logging.WARNING, logger=command_port._LOG.name)
    outcome = port.run_command(
        node_ref=NODE, command=COMMAND, dispatch_id=DISPATCH_ID,
        browser_job_required=True, session_lane=False, line_probe=False,
        cancel_probe=_broken_probe(),
    )
    assert len(spawned) == 1, "a failed probe is not an owner stop"
    assert outcome.termination != "cancelled"
    entries = _entries(caplog, command_port)
    assert len(entries) == 1
    fields = _fields(entries[0])
    assert fields["event"] == "local_agent_meshcentral_command_port"
    assert fields["stage"] == "cancel_probe"
    assert fields["exception"] == "RuntimeError"
    assert fields["at"].endswith(":broken")


@pytest.mark.parametrize("probe, expected", [(lambda: True, True), (lambda: False, False)])
def test_command_port_cancel_probe_normal_reads_log_nothing(caplog, monkeypatch, probe, expected):
    port, spawned = _streaming_port(monkeypatch)
    caplog.set_level(logging.WARNING, logger=command_port._LOG.name)
    outcome = port.run_command(
        node_ref=NODE, command=COMMAND, dispatch_id=DISPATCH_ID,
        browser_job_required=True, session_lane=False, line_probe=False,
        cancel_probe=probe,
    )
    if expected:
        assert outcome.termination == "cancelled"
        assert spawned == []
    else:
        assert len(spawned) == 1
        assert outcome.termination != "cancelled"
    assert _entries(caplog, command_port) == []


def test_stop_reader_failure_logs_once_and_keeps_false(caplog):
    caplog.set_level(logging.WARNING, logger=background_shell._LOG.name)
    assert background_shell._stop_reader(_broken_probe())() is False
    entries = _entries(caplog, background_shell)
    assert len(entries) == 1
    fields = _fields(entries[0])
    assert fields["event"] == "local_agent_oracle_background_shell"
    assert fields["stage"] == "stop_reader"
    assert fields["exception"] == "RuntimeError"
    assert fields["at"].endswith(":broken")


@pytest.mark.parametrize("probe, expected", [
    (lambda: True, True), (lambda: False, False), (None, False), ("not-callable", False),
])
def test_stop_reader_normal_reads_log_nothing(caplog, probe, expected):
    caplog.set_level(logging.WARNING, logger=background_shell._LOG.name)
    assert background_shell._stop_reader(probe)() is expected
    assert _entries(caplog, background_shell) == []


def _executor():
    return mesh_executor.OracleMeshExecutor(
        chat_origin="https://example.invalid", channel_secret="fixture-only" * 2,
        read_port=SimpleNamespace(read_bytes=lambda **_: pytest.fail("unexpected read")),
        command_port=SimpleNamespace(run_command=lambda **_: None),
        transport=lambda *_: (500, {}),
    )


def _dispatch():
    return mesh_executor.OracleMeshDispatch(
        dispatch_id=DISPATCH_ID, nonce="fixture", node_ref=NODE, file_path="command",
        command_id="fixture", run_id="run-fixture", kind="command", command_text=COMMAND,
    )


def test_owner_stop_reader_failure_logs_once_and_keeps_false(caplog, monkeypatch):
    executor = _executor()
    monkeypatch.setattr(executor, "_cancel_probe", lambda dispatch: _broken_probe())
    caplog.set_level(logging.WARNING, logger=mesh_executor._LOG.name)
    assert executor._owner_stop_reader(_dispatch())() is False
    entries = _entries(caplog, mesh_executor)
    assert len(entries) == 1
    fields = _fields(entries[0])
    assert fields["event"] == "local_agent_oracle_mesh_executor"
    assert fields["stage"] == "owner_stop_reader"
    assert fields["exception"] == "RuntimeError"
    assert fields["at"].endswith(":broken")


@pytest.mark.parametrize("answer, expected", [(True, True), (False, False)])
def test_owner_stop_reader_normal_reads_log_nothing(caplog, monkeypatch, answer, expected):
    executor = _executor()
    monkeypatch.setattr(executor, "_cancel_probe", lambda dispatch: lambda: answer)
    caplog.set_level(logging.WARNING, logger=mesh_executor._LOG.name)
    assert executor._owner_stop_reader(_dispatch())() is expected
    assert _entries(caplog, mesh_executor) == []


def test_share_deadline_cancel_probe_failure_logs_once_and_keeps_false(caplog):
    deadline = share_deadline.ShareDeadline(seconds=20, clock=lambda: 100.0)
    caplog.set_level(logging.WARNING, logger=share_deadline._LOG.name)
    assert deadline.wrap_cancel_probe(_broken_probe())() is False
    entries = _entries(caplog, share_deadline)
    assert len(entries) == 1
    fields = _fields(entries[0])
    assert fields["event"] == "pc_share_deadline"
    assert fields["stage"] == "cancel_probe"
    assert fields["exception"] == "RuntimeError"
    assert fields["at"].endswith(":broken")


@pytest.mark.parametrize("probe, expected", [
    (lambda: True, True), (lambda: False, False), (None, False),
])
def test_share_deadline_cancel_probe_normal_reads_log_nothing(caplog, probe, expected):
    deadline = share_deadline.ShareDeadline(seconds=20, clock=lambda: 100.0)
    caplog.set_level(logging.WARNING, logger=share_deadline._LOG.name)
    assert deadline.wrap_cancel_probe(probe)() is expected
    assert _entries(caplog, share_deadline) == []


def test_share_deadline_expiry_stops_without_asking_or_logging(caplog):
    now = [100.0]
    calls = []
    deadline = share_deadline.ShareDeadline(seconds=20, clock=lambda: now[0])
    caplog.set_level(logging.WARNING, logger=share_deadline._LOG.name)
    bounded = deadline.wrap_cancel_probe(_broken_probe(calls))
    now[0] = 125.0
    assert bounded() is True
    assert calls == []
    assert _entries(caplog, share_deadline) == []

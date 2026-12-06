"""#9124 item 11 part 2 (connection): a page the poll names reaches execute() as one read.

The poll reply's `page` key is checked by shape before any command runs, a page never
runs its command text, and two pages read at the same time take the PC's console line
one at a time. Every thread wait has an end time, so a hang fails the test.
"""

from __future__ import annotations

import threading
import time
from contextlib import contextmanager

import pytest

from kagent.local_agent_meshcentral_command_port import MeshCentralCommandOutcome
from kagent.local_agent_oracle_mesh_executor import (
    OracleMeshChannelRefused,
    OracleMeshDispatch,
    OracleMeshExecutor,
)

JOB = "dsp_" + "e" * 32
PAGE = {"job_id": JOB, "offset": 6, "length": 4}
JOIN_SECONDS = 5


def _poll_reply(**fields):
    dispatch = {
        "dispatch_id": "dsp_" + "a" * 32, "nonce": "n" * 16, "node_ref": "node//pc",
        "file_path": "job-output", "command_id": "cmd_1", "run_id": "run_1", "kind": "command",
        "read_only": True, "command_text": "Get-Date", "page": dict(PAGE),
        "device_id": "dev_1", "owner_ref": None,
    }
    dispatch.update(fields)
    return dispatch


class _Poster:
    def __init__(self, dispatch):
        self.dispatch = dispatch

    def __call__(self, path, payload):
        return 200, {"ok": True, "dispatch": self.dispatch}


def _poll(dispatch):
    executor = object.__new__(OracleMeshExecutor)
    executor._poll_payload = lambda: None
    executor._leg_for = lambda path: "poll"
    executor._post = _Poster(dispatch)
    executor._carried_pairing_tags = []
    executor._reported_pairing_tags = {}
    executor._share_clock = lambda: 0
    return executor.poll_once()


def test_a_polled_page_is_one_read_only_dispatch_without_command_text():
    dispatch = _poll(_poll_reply())
    assert isinstance(dispatch, OracleMeshDispatch)
    assert dispatch.output_page == PAGE
    assert dispatch.command_text is None
    assert dispatch.read_only is True


@pytest.mark.parametrize("fields", [
    {"background": True, "owner_ref": "u1"},
    {"read_only": False},
    {"read_only": None},
    {"kind": "read", "read_only": False, "command_text": None, "page": dict(PAGE)},
    {"page": {**PAGE, "offset": -1}},
    {"page": {**PAGE, "length": 65537}},
    {"page": {**PAGE, "extra": True}},
    {"page": {**PAGE, "job_id": "../x"}},
])
def test_a_malformed_page_is_refused_before_any_command_runs(fields):
    with pytest.raises(OracleMeshChannelRefused, match="output page|read-only|read bound|unusable|not a bounded"):
        _poll(_poll_reply(**fields))


def test_an_ordinary_command_without_command_text_is_still_refused():
    with pytest.raises(OracleMeshChannelRefused):
        _poll(_poll_reply(page=None, command_text=""))


def test_system_detach_requires_an_explicit_scoped_poll_projection():
    legacy = _poll_reply(
        page=None, command_text="$env:PADIEM_MCP_COMMAND_B64='fixture';exit 0",
        background=True, read_only=False, owner_ref="owner-fixture", shell_detached=True,
    )
    for older in (legacy, {**legacy, "system_shell_detached": False}):
        assert _poll(older).shell_detached is False

    protected = {**legacy, "shell_detached": False, "system_shell_detached": True}
    claimed = _poll(protected)
    assert claimed.shell_detached is True and claimed.system_shell_detached is True
    assert (claimed.dispatch_id, claimed.nonce, claimed.owner_ref, claimed.device_id, claimed.node_ref) == (
        protected["dispatch_id"], protected["nonce"], protected["owner_ref"],
        protected["device_id"], protected["node_ref"],
    )
    for invalid in ({"system_shell_detached": None}, {"device_id": None},
                    {"user_mode": True}, {"shell_detached": True}):
        with pytest.raises(OracleMeshChannelRefused, match="invalid SYSTEM shell execution mode"):
            _poll({**protected, **invalid})


class _SlowPort:
    def __init__(self):
        self.calls = []
        self.active = 0
        self.peak = 0
        self._guard = threading.Lock()

    def run_command(self, **options):
        with self._guard:
            self.active += 1
            self.peak = max(self.peak, self.active)
        self.calls.append(options)
        time.sleep(0.05)
        with self._guard:
            self.active -= 1
        return MeshCentralCommandOutcome("exited", 0, b"PADIEM_DETACHED_PART:6:10:YWJjZA==")


def _executor_with(port):
    console = threading.Lock()

    @contextmanager
    def console_lock(node_ref):
        with console:
            yield

    executor = object.__new__(OracleMeshExecutor)
    executor._command_port = port
    executor._console_lock = console_lock
    return executor


def _page_dispatch(offset):
    return OracleMeshDispatch(
        dispatch_id="dsp_" + "a" * 32, nonce="n" * 16, node_ref="node//pc", file_path="",
        command_id="cmd_1", run_id="run_1", kind="command", read_only=True,
        output_page={"job_id": JOB, "offset": offset, "length": 4},
    )


def test_execute_answers_a_page_with_the_reply_as_its_body_and_no_command_text():
    port = _SlowPort()
    outcome = _executor_with(port).execute(_page_dispatch(6))
    assert outcome.termination == "exited"
    assert outcome.exit_code == 0
    assert outcome.body == b"PADIEM_DETACHED_PART:6:10:YWJjZA=="
    assert len(port.calls) == 1
    assert "Get-Date" not in port.calls[0]["command"]


def test_two_pages_read_at_the_same_time_take_the_console_one_at_a_time():
    port = _SlowPort()
    executor = _executor_with(port)
    results = []
    threads = [threading.Thread(target=lambda off=off: results.append(executor.execute(_page_dispatch(off))))
               for off in (6, 16)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(JOIN_SECONDS)
        assert not thread.is_alive(), "a page read did not finish"
    assert len(results) == 2
    assert port.peak == 1

"""#9378 G: the executor's own stall notice must be able to fire, fire once, and be delivered.

Production history (seven days of one executor journal): every silent console ended
silent_timeout -> line_probe_unobserved -> result(termination=timed_out). The `result` of that
very command used to count as "the agent answered again", so the failure count went back to zero
after two failures and the three-in-a-row threshold was never reached. And on a read-only command
the whole sequence can run twice (the one resend) before its result, so there it fired for every
command. Here the real executor funnel (_execute_command -> run_dispatch_command -> command port)
runs against a console that stays silent, with the transport and the terminal channel replaced.

No real sleep beyond a 0.2 s silent bound, no network, no imports from other test files.
"""
from __future__ import annotations

import base64
import io
import os
import re
import threading
import time
import unittest
from contextlib import redirect_stderr
from unittest import mock

from kagent import local_agent_mesh_stall_watch as stall
from kagent.local_agent_mesh_stall_watch import (
    NOTIFY_KEY_ENV,
    RECOVERY_PHASE,
    MeshStallWatch,
    set_bridge_for_test,
)
from kagent.local_agent_meshcentral_command_port import ENVELOPE_PREFIX, MeshCentralCliCommandPort
from kagent.local_agent_oracle_mesh_executor import OracleMeshDispatch, OracleMeshExecutor

SILENT_ENV = {"PADIEM_MESH_SILENT_WAIT_SECONDS": "0.2"}
_TAG = re.compile(r"dsp_[0-9a-f]{16,64}:[0-9a-f]{32}")
NODE = "node//9378-exp"


class UnitWatch(unittest.TestCase):
    """The watch itself, with an injected clock."""

    def setUp(self):
        self.clock = [1_700_000_000.0]
        self.sent = []
        self.watch = MeshStallWatch(now=lambda: self.clock[0], notify=self.sent.append)

    def _fail(self, *phases):
        for phase in phases:
            self.clock[0] += 5
            self.watch.observe("PC1$id", phase)

    def _result(self, termination):
        self.clock[0] += 5
        self.watch.observe("PC1$id", RECOVERY_PHASE, termination=termination)

    def test_a_timed_out_or_unanswered_result_is_not_recovery(self):
        for ended in ("timed_out", "no_reply"):
            self.sent.clear()
            watch = MeshStallWatch(now=lambda: self.clock[0], notify=self.sent.append)
            for phase in ("silent_timeout", "line_probe_unobserved"):
                self.clock[0] += 5
                watch.observe("PC2$id", phase)
            self.clock[0] += 5
            watch.observe("PC2$id", RECOVERY_PHASE, termination=ended)
            self.assertEqual(self.sent, [], ended)
            self.clock[0] += 5
            watch.observe("PC2$id", "silent_timeout")
            self.assertEqual(len(self.sent), 1, ended)

    def test_a_result_that_ended_normally_recovers(self):
        self._fail("silent_timeout", "line_probe_unobserved", "silent_timeout")
        self.assertEqual(len(self.sent), 1)
        self._result("exited")
        self._fail("silent_timeout", "line_probe_unobserved")
        self.assertEqual(len(self.sent), 1, "two failures after recovery are below the threshold")
        self._fail("silent_timeout")
        self.assertEqual(len(self.sent), 2)
        self.assertNotEqual(self.sent[0].source_id, self.sent[1].source_id)

    def test_a_result_that_names_no_termination_still_recovers(self):
        # Callers older than the field send the phase alone.
        self._fail("silent_timeout", "line_probe_unobserved")
        self.clock[0] += 5
        self.watch.observe("PC1$id", RECOVERY_PHASE)
        self._fail("silent_timeout", "line_probe_unobserved")
        self.assertEqual(self.sent, [])

    def test_the_same_state_does_not_alert_again(self):
        self._fail("silent_timeout", "line_probe_unobserved", "silent_timeout")
        for _ in range(6):
            self._fail("silent_timeout", "line_probe_unobserved")
            self._result("timed_out")
            self._result("no_reply")
        self.assertEqual(len(self.sent), 1)


class _Stream:
    def __init__(self, child):
        self._child = child

    def fileno(self):
        raise OSError("not an OS pipe: a test double")

    def read(self, _size):
        child = self._child
        if child.script:
            return child.script.pop(0)
        if child.finish and child.exit_code is None:
            child.exit_code = 0
        time.sleep(0.01)
        return b""


class _Child:
    """One meshctrl client: says what its script says, then exits or stays silent."""

    def __init__(self, script=(), finish=False):
        self.script, self.finish = list(script), finish
        self.stdin, self.stderr = io.BytesIO(), io.BytesIO()
        self.stdout = _Stream(self)
        self.exit_code = None

    def poll(self):
        return self.exit_code

    def kill(self):
        self.exit_code = -9


def _answering(argv):
    tag = _TAG.search(argv[argv.index("--run") + 1]).group(0)
    frame = (ENVELOPE_PREFIX + tag + ":").encode("ascii") + base64.b64encode(b"listing")
    return _Child([frame + b"\r\n__PADIEM_EXIT__0\r\n"], finish=True)


class _Pc:
    """One PC behind the real command port: silent until told to answer."""

    def __init__(self):
        self.answering = False
        self.sequence = 0
        port = MeshCentralCliCommandPort(
            command_runner=lambda *a, **k: None, meshctrl_js="meshctrl.js",
            login_user="padiemadmin", password_provider=lambda: "p" * 40,
            url="wss://127.0.0.1:4443",
            popen_factory=lambda argv, **kwargs: _answering(argv) if self.answering else _Child(),
            pty_factory=lambda payload: None)
        port._stop_on_pc = lambda *args, **kwargs: False  # the terminal stop confirms nothing
        port._run_shell_session = lambda node_ref, script, **kwargs: b""  # the sweep gets no answer
        executor = object.__new__(OracleMeshExecutor)
        executor._command_port = port
        executor._desktop_port = None
        executor._poll_url = executor._submit_url = executor._busy_url = executor._cancel_url = ""
        executor._line_blocked = executor._line_cleared = 0
        executor._post = lambda *a, **k: (200, {"ok": True, "working": True})
        executor._cancel_probe = lambda dispatch: (lambda: False)
        executor._line_guard = lambda dispatch: (lambda: False)
        executor.active_dispatch_ids = lambda: ()
        self.executor = executor

    def run(self, *, read_only):
        self.sequence += 1
        dispatch = OracleMeshDispatch(
            dispatch_id="dsp_%032x" % self.sequence, nonce="n" * 16, node_ref=NODE,
            file_path="command", command_id="cmd_%d" % self.sequence,
            run_id="chat_pcq_" + "a" * 32, kind="command", command_text="Get-ChildItem",
            read_only=read_only)
        with mock.patch.dict(os.environ, SILENT_ENV), redirect_stderr(io.StringIO()):
            outcome = self.executor._execute_command(dispatch)
        # A zero-byte silence moves its stop and sweep out of the turn; let them finish.
        for thread in list(threading.enumerate()):
            if thread.name == "pc-silent-cleanup":
                thread.join(5)
        return outcome


class RealExecutorFunnel(unittest.TestCase):
    def setUp(self):
        self.sent = []
        set_bridge_for_test(MeshStallWatch(now=time.time, notify=self.sent.append))
        self.addCleanup(set_bridge_for_test, None)
        self.pc = _Pc()

    def test_consecutive_silent_commands_alert_once_and_not_again(self):
        self.assertEqual(self.pc.run(read_only=False).termination, "timed_out")
        self.assertEqual(self.sent, [], "one silent command is below the threshold")
        self.pc.run(read_only=False)
        self.assertEqual(len(self.sent), 1, "the second silent command in a row alerts")
        for _ in range(3):
            self.pc.run(read_only=False)
        self.assertEqual(len(self.sent), 1, "the same state does not alert again")
        self.assertIn("PC", self.sent[0].title)

    def test_a_read_only_resend_does_not_alert_for_every_command(self):
        self.assertEqual(self.pc.run(read_only=True).termination, "timed_out")
        self.assertEqual(len(self.sent), 1, "silence, sweep and the one resend are three failures")
        for _ in range(3):
            self.pc.run(read_only=True)
        self.assertEqual(len(self.sent), 1)

    def test_a_command_that_ends_normally_clears_it_and_the_next_silence_alerts_again(self):
        self.pc.run(read_only=False)
        self.pc.run(read_only=False)
        self.assertEqual(len(self.sent), 1)
        self.pc.answering = True
        outcome = self.pc.run(read_only=False)
        self.assertNotIn(outcome.termination, ("timed_out", "no_reply"))
        self.pc.answering = False
        self.pc.run(read_only=False)
        self.assertEqual(len(self.sent), 1, "one silent command after recovery is below the threshold")
        self.pc.run(read_only=False)
        self.assertEqual(len(self.sent), 2)
        self.assertNotEqual(self.sent[0].source_id, self.sent[1].source_id)


class _Response:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class Delivery(unittest.TestCase):
    def setUp(self):
        self.calls = []

        def opener(request, timeout):
            self.calls.append((request.full_url, request.get_header("User-agent"),
                               request.get_header("X-padiem-ops-notify-key"), timeout))
            return _Response()

        patcher = mock.patch.object(stall, "_open_without_redirect", opener)
        patcher.start()
        self.addCleanup(patcher.stop)
        set_bridge_for_test(None)
        self.addCleanup(set_bridge_for_test, None)

    def _two_silent_commands(self, env):
        with mock.patch.dict(os.environ, env):
            os.environ.pop("PADIEM_MESH_CHAT_ORIGIN", None)
            if "PADIEM_MESH_CHAT_ORIGIN" in env:
                os.environ["PADIEM_MESH_CHAT_ORIGIN"] = env["PADIEM_MESH_CHAT_ORIGIN"]
            pc = _Pc()
            pc.run(read_only=False)
            pc.run(read_only=False)
            pc.run(read_only=False)

    def test_the_default_address_is_the_public_one_and_the_name_is_kept(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("PADIEM_MESH_CHAT_ORIGIN", None)
            self.assertEqual(stall._loopback_origin(), "https://chat.padiem.net")
            os.environ["PADIEM_MESH_CHAT_ORIGIN"] = "http://127.0.0.1:8798"
            self.assertEqual(stall._loopback_origin(), "http://127.0.0.1:8798")

    def test_a_stall_is_posted_once_with_a_named_user_agent(self):
        self._two_silent_commands({NOTIFY_KEY_ENV: "unit-key"})
        self.assertEqual(len(self.calls), 1, "three silent commands, one notice")
        url, agent, key, timeout = self.calls[0]
        self.assertEqual(url, "https://chat.padiem.net/api/ops/notify-event")
        self.assertEqual(key, "unit-key")
        self.assertEqual(agent, stall.NOTIFY_USER_AGENT)
        self.assertTrue(agent.startswith("Padiem"))
        self.assertNotIn("urllib", agent)

    def test_the_configured_address_is_used_when_it_is_set(self):
        self._two_silent_commands({NOTIFY_KEY_ENV: "unit-key", "PADIEM_MESH_CHAT_ORIGIN": "http://127.0.0.1:8798/"})
        self.assertEqual([call[0] for call in self.calls], ["http://127.0.0.1:8798/api/ops/notify-event"])

    def test_no_key_sends_nothing(self):
        self._two_silent_commands({NOTIFY_KEY_ENV: ""})
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()

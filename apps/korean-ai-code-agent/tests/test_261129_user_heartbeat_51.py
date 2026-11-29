"""#51: helper progress must keep a long silent user job alive without output leaks."""
from __future__ import annotations

import io
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from kagent import local_agent_meshcentral_command_port as port_module
from kagent.local_agent_meshcentral_command_port import (
    MeshCentralCliCommandPort, MeshCentralCommandOutcome,
)
from kagent.local_agent_oracle_mesh_executor import OracleMeshExecutionOutcome, OracleMeshExecutor
from kagent.local_agent_oracle_user_mode import UserModeRun, run_user_mode_command


HEARTBEAT = b"__PADIEM_USER_HELPER_ALIVE__"


class _FakeProcess:
    def __init__(self):
        self.stdin = io.BytesIO()
        self.killed = False
        self.finished = False

    def poll(self):
        return 0 if self.finished else None

    def kill(self):
        self.killed = True


def _port(process):
    port = MeshCentralCliCommandPort(
        command_runner=lambda *a, **kw: None,
        meshctrl_js="meshctrl.js", login_user="test",
        password_provider=lambda: "secret",
        popen_factory=lambda *a, **kw: process,
    )
    port._from_transcript = lambda raw, tag: MeshCentralCommandOutcome(
        termination="exited", exit_code=0, output=raw,
    )
    return port


class UserHelperHeartbeatRegression(unittest.TestCase):
    def test_client_emits_transport_progress_not_user_stdout(self):
        delivered = []

        def run_command(*, command, deliver_as_file, **_kwargs):
            self.assertTrue(deliver_as_file)
            delivered.append(command)
            return MeshCentralCommandOutcome(termination="exited", exit_code=0, output=b"reply")

        executor = object.__new__(OracleMeshExecutor)
        executor._command_port = SimpleNamespace(run_command=run_command)
        executor._cancel_probe = lambda _dispatch: lambda: False
        executor._trace_command = lambda *_args, **_kwargs: None
        dispatch = SimpleNamespace(
            node_ref="fixture-node", dispatch_id="dsp_" + "1" * 32,
            command_text='{"shell":"powershell","command":"whoami","timeout_seconds":150}',
        )
        result = run_user_mode_command(
            executor, dispatch, additional_cancel_probe=None,
            outcome_type=OracleMeshExecutionOutcome, channel_refused=RuntimeError,
        )
        self.assertIsInstance(result, UserModeRun)
        self.assertEqual(result.output, b"reply")
        script, = delivered
        self.assertIn("OpenStandardOutput()", script)
        self.assertIn(HEARTBEAT.decode("ascii"), script)
        self.assertIn("'started','running','stdout','stderr'", script)
        self.assertNotIn("Write-Output '__PADIEM_USER_HELPER_ALIVE__'", script)

    def test_detached_client_does_not_write_progress_into_its_result(self):
        executor = object.__new__(OracleMeshExecutor)
        executor._command_port = SimpleNamespace()
        executor._cancel_probe = lambda _dispatch: lambda: False
        executor._trace_command = lambda *_args, **_kwargs: None
        executor._node_execution_lock = lambda _dispatch: None
        executor.active_dispatch_ids = lambda: ()
        dispatch = SimpleNamespace(
            node_ref="fixture-node", dispatch_id="dsp_" + "1" * 32, nonce="fixture",
            command_text='{"shell":"powershell","command":"whoami"}', shell_detached=True,
        )
        port_result = MeshCentralCommandOutcome(termination="exited", exit_code=0, output=b"reply")
        with patch("kagent.local_agent_meshcentral_detached.run_detached_shell",
                   return_value=port_result) as detached:
            result = run_user_mode_command(
                executor, dispatch, additional_cancel_probe=None,
                outcome_type=OracleMeshExecutionOutcome, channel_refused=RuntimeError,
            )
        self.assertIsInstance(result, UserModeRun)
        self.assertEqual(result.output, b"reply")
        self.assertNotIn(HEARTBEAT.decode("ascii"), detached.call_args.kwargs["command"])

    def test_standalone_client_emits_only_its_reply(self):
        script = OracleMeshExecutor.build_user_helper_pipe_client_ps(
            request_id="req_" + "0" * 32, shell="powershell",
            command="whoami", cwd=None, timeout_seconds=150, distro=None,
        )
        self.assertNotIn(HEARTBEAT.decode("ascii"), script)

    def test_two_minutes_without_command_output_survives_heartbeat(self):
        process = _FakeProcess()
        clock = [0.0]
        phases = []

        def read_some(*_):
            clock[0] += 5
            if process.finished:
                return b""
            if clock[0] == 5:
                return HEARTBEAT[:10]
            if clock[0] == 10:
                return HEARTBEAT[10:]
            if clock[0] < 120:
                return HEARTBEAT
            process.finished = True
            return HEARTBEAT + b"final-user-answer"

        with patch.object(port_module, "_read_some", side_effect=read_some), \
             patch("time.monotonic", side_effect=lambda: clock[0]):
            answer, sweep = _port(process)._run_streaming(
                ["meshctrl"], "password", None, phases.append,
                silent_wait_seconds=80,
            )
        self.assertIsNone(sweep)
        self.assertFalse(process.killed)
        self.assertEqual(answer.termination, "exited")
        self.assertEqual(answer.output, b"final-user-answer")
        self.assertGreaterEqual(clock[0], 120)
        self.assertEqual(phases.count("helper_heartbeat"), 1)

    def test_heartbeat_loss_still_returns_uncertain_timeout(self):
        process = _FakeProcess()
        clock = [0.0]

        def read_some(*_):
            clock[0] += 5
            return HEARTBEAT if clock[0] <= 20 else b""

        with patch.object(port_module, "_read_some", side_effect=read_some), \
             patch("time.monotonic", side_effect=lambda: clock[0]):
            answer, sweep = _port(process)._run_streaming(
                ["meshctrl"], "password", None, lambda phase: None,
                silent_wait_seconds=80,
            )
        self.assertIsNone(sweep)
        self.assertTrue(process.killed)
        self.assertEqual(answer.termination, "timed_out")
        self.assertNotIn(HEARTBEAT, answer.output)


if __name__ == "__main__":
    unittest.main()

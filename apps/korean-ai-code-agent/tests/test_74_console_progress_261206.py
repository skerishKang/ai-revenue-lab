"""#74 — a system console command that talks is not judged a silent console.

Measured 2026-12-06 (system ``pc_shell``, not detached): a command printing one
line every 2 s for 60 s ended ``timed_out`` with ``pc_console_silent`` and no
output, while the same command as ``pc_shell_start`` returned all of it. The
console wrapper collects the whole run with one ``Out-String`` and prints one
envelope at the end, so the console emits nothing between the pid handshake and
the envelope; the 60 s silence bound then ended a command that was talking the
whole time, and its buffered output could never arrive.

The wrapper now optionally emits one short ``PADIEM_PROGRESS=<n>`` line per
output record (at most one a second, counter changing) while passing every
record through unchanged, so the envelope bytes do not change. A command that
prints nothing emits no progress line and is still a silent console.
"""
from __future__ import annotations

import base64
import shutil
import subprocess
import sys
import unittest

from kagent.local_agent_meshcentral_command_port import _wrap, parse_transcript
from kagent.local_agent_oracle_mesh_executor import OracleMeshDispatch
from kagent.pc_share_deadline import command_run_kwargs

POWERSHELL = shutil.which("powershell.exe")
WINDOWS_ONLY = unittest.skipUnless(
    POWERSHELL is not None and sys.platform == "win32", "requires Windows PowerShell")
TAG = "dsp_" + "a" * 32 + ":" + "b" * 32


def _run(script: str) -> bytes:
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    completed = subprocess.run(
        [POWERSHELL, "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
        capture_output=True, timeout=60, creationflags=subprocess.CREATE_NO_WINDOW,
    )
    return completed.stdout


class WrapProgressTests(unittest.TestCase):
    def test_progress_tap_is_added_only_when_asked(self):
        plain = _wrap("Write-Output 1", envelope_tag=TAG)
        tapped = _wrap("Write-Output 1", envelope_tag=TAG, progress=True)
        self.assertNotIn("PADIEM_PROGRESS=", plain)
        self.assertIn("PADIEM_PROGRESS=", tapped)
        # The capture itself stays the one Out-String over the untouched records.
        self.assertIn("2>&1 | Out-String)", plain)
        self.assertIn("$_ } | Out-String)", tapped)
        self.assertIn("[Console]::Out.Flush()", tapped)

    @WINDOWS_ONLY
    def test_a_talking_command_prints_progress_and_the_same_envelope_body(self):
        command = "Write-Output 1; Start-Sleep -Milliseconds 1500; Write-Output 2"
        plain = _run(_wrap(command, envelope_tag=TAG))
        tapped = _run(_wrap(command, envelope_tag=TAG, progress=True))

        plain_termination, plain_code, plain_body = parse_transcript(plain, TAG)
        tapped_termination, tapped_code, tapped_body = parse_transcript(tapped, TAG)
        self.assertEqual((plain_termination, plain_code), ("no_exit_code", None))
        self.assertEqual((tapped_termination, tapped_code), ("no_exit_code", None))
        # Whole output, same bytes: the tap never changes what the envelope carries.
        self.assertEqual(plain_body, b"1\r\n2\r\n")
        self.assertEqual(tapped_body, plain_body)

        progress = [line for line in tapped.splitlines() if b"PADIEM_PROGRESS=" in line]
        self.assertGreaterEqual(len(progress), 2)
        self.assertNotEqual(progress[0], progress[1])
        self.assertFalse(any(b"PADIEM_PROGRESS=" in line for line in plain.splitlines()))

    @WINDOWS_ONLY
    def test_a_silent_command_emits_no_progress_line(self):
        command = "Start-Sleep -Milliseconds 700"
        tapped = _run(_wrap(command, envelope_tag=TAG, progress=True))
        self.assertFalse(any(b"PADIEM_PROGRESS=" in line for line in tapped.splitlines()))
        termination, code, body = parse_transcript(tapped, TAG)
        self.assertEqual(termination, "no_exit_code")
        self.assertIsNone(code)
        self.assertEqual(body, b"")


class _Executor:
    def __init__(self, port):
        self._command_port = port

    def active_dispatch_ids(self):
        return ()

    def _line_guard(self, dispatch):
        return None


class _PortWithProgress:
    def run_command(self, *, node_ref, command, timeout_seconds=None, phase_observer=None,
                    dispatch_id=None, keep_dispatch_ids=(), line_guard=None,
                    console_progress=False):
        raise AssertionError("not executed by this test")


class _PortWithoutProgress:
    def run_command(self, *, node_ref, command, timeout_seconds=None, phase_observer=None,
                    dispatch_id=None, keep_dispatch_ids=(), line_guard=None):
        raise AssertionError("not executed by this test")


class CommandKwargsTests(unittest.TestCase):
    def _dispatch(self):
        return OracleMeshDispatch(
            dispatch_id="dsp_" + "c" * 32, nonce="n", node_ref="node", file_path="",
            command_id="cmd", run_id="run", kind="command",
            command_text="Write-Output 1",
        )

    def test_only_a_port_that_names_console_progress_receives_it(self):
        with_progress = command_run_kwargs(
            executor=_Executor(_PortWithProgress()), dispatch=self._dispatch(),
            phase=lambda name: None, deadline_kwargs={},
        )
        without = command_run_kwargs(
            executor=_Executor(_PortWithoutProgress()), dispatch=self._dispatch(),
            phase=lambda name: None, deadline_kwargs={},
        )
        self.assertIs(with_progress.get("console_progress"), True)
        self.assertNotIn("console_progress", without)


if __name__ == "__main__":
    unittest.main()

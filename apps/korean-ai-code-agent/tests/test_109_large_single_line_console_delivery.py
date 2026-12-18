"""#109 — a wrapped single console line past the Windows stdin ceiling still runs.

2026-12-18 incident: a 44,520-byte pc_write command (65,233 chars) made a
68,446-byte wrapped line; the PC console produced zero bytes for 60 s twice.
The command port now keeps any line over the console ceiling on the existing
short-line staged-file delivery, and staged pieces also fit that ceiling.
"""
from __future__ import annotations

import base64
import re
import unittest

from kagent.local_agent_meshcentral_console_io import (
    CONSOLE_STDIN_LINE_LIMIT_BYTES,
    console_line_too_long,
)
from kagent.local_agent_meshcentral_command_port import (
    BROWSER_CONSOLE_INPUT_LIMIT_BYTES,
    ENVELOPE_PREFIX,
    EXIT_SENTINEL,
    _MAX_ARGV_ELEMENT_BYTES,
    _wrap,
    MeshCentralCliCommandPort,
)
from kagent.local_agent_meshcentral_staged_command import (
    STAGE_PIECE_CHARS,
    append_script,
)

NODE = "wYx8HR9Ou4C96Ys63dY8lYktUiTPf7PwRM8lclcOvW3V4KTM1Auk@Dd2cdXxSOwp"
DID = "dsp_" + "a" * 32
TAG = DID + ":" + "b" * 16
TOKEN = "c" * 16


class _Completed:
    def __init__(self):
        self.returncode = 0
        self.stdout = (ENVELOPE_PREFIX + base64.b64encode(b"{}").decode() + "\n"
                       + EXIT_SENTINEL + "0\n").encode()
        self.stderr = b""


def _capturing_port(calls):
    def runner(argv, **kwargs):
        calls.append(list(argv))
        return _Completed()

    return MeshCentralCliCommandPort(
        command_runner=runner, meshctrl_js="/opt/meshcentral/meshctrl.js",
        login_user="padiemadmin", password_provider=lambda: "fixture",
        url="wss://127.0.0.1:4443")


def _run_value(argv):
    return argv[argv.index("--run") + 1]


def _incident_command(content_bytes=44_520, total_chars=65_233):
    text = ("슬라이드 글자 추출 내용입니다. abc 123\n" * (content_bytes // 40 + 1))
    raw = text.encode("utf-8")[:content_bytes].decode("utf-8", "ignore").encode("utf-8")
    payload = base64.b64encode(raw).decode("ascii")
    head = "$payload = [Convert]::FromBase64String('" + payload + "'); $pad = '"
    tail = "'; 'PADIEM_PC_ACCOUNT=done'"
    command = head + ("x" * (total_chars - len(head) - len(tail))) + tail
    assert len(command) == total_chars
    return command


class ConsoleLineLimitTests(unittest.TestCase):
    def test_the_ceiling_counts_each_utf8_line_separately(self):
        limit = CONSOLE_STDIN_LINE_LIMIT_BYTES
        self.assertFalse(console_line_too_long("x" * limit))
        self.assertTrue(console_line_too_long("x" * (limit + 1)))
        self.assertTrue(console_line_too_long("short\n" + "x" * (limit + 1)))
        self.assertFalse(console_line_too_long("x" * limit + "\nshort"))

    def test_the_incident_sized_write_uses_short_line_file_delivery(self):
        command = _incident_command()
        wrapped = _wrap(command, DID, "fixture-host", envelope_tag=TAG,
                         pid_token=TOKEN, progress=True)
        self.assertGreater(len(wrapped.encode("utf-8")), CONSOLE_STDIN_LINE_LIMIT_BYTES)
        calls = []
        outcome = _capturing_port(calls).run_command(
            node_ref=NODE, command=command, timeout_seconds=30, dispatch_id=DID,
            deliver_as_file=False, console_progress=True)
        self.assertEqual(len(calls), 1)
        sent = _run_value(calls[0])
        self.assertIn("-File $__fp", sent)
        self.assertNotIn("& { ", sent)
        chunks = re.findall(r"^\$__s\+='([^']*)'$", sent, re.M)
        self.assertEqual(base64.b64decode("".join(chunks)), command.encode("utf-8"))
        self.assertLessEqual(max(len(line.encode("utf-8")) for line in sent.split("\n")),
                             BROWSER_CONSOLE_INPUT_LIMIT_BYTES)
        self.assertLessEqual(len(sent.encode("utf-8")) + 1, _MAX_ARGV_ELEMENT_BYTES)

    def test_a_small_command_keeps_the_single_wrapped_block(self):
        calls = []
        _capturing_port(calls).run_command(
            node_ref=NODE, command="whoami", timeout_seconds=30, dispatch_id=DID)
        sent = _run_value(calls[0])
        self.assertIn("& { whoami }", sent)
        self.assertNotIn("-File $__fp", sent)

    def test_a_staged_piece_stays_under_both_console_and_argv_ceilings(self):
        script = append_script("fixturetoken", 0, "A" * STAGE_PIECE_CHARS)
        wrapped = _wrap(script, DID, "fixture-host", envelope_tag=TAG, pid_token=TOKEN)
        self.assertLessEqual(len(wrapped.encode("utf-8")), CONSOLE_STDIN_LINE_LIMIT_BYTES)
        self.assertLessEqual(len(wrapped.encode("utf-8")) + 1, _MAX_ARGV_ELEMENT_BYTES)


if __name__ == "__main__":
    unittest.main()

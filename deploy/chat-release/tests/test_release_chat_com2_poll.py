"""STEP 2 COM2 journal poll: one hung read must not stall the release.

release_392 stalled ~20 minutes on a single `ssh ... journalctl` read while the
COM2 unit itself had already finished; the transcript only shows the next round
returning the summary after the operator cut the stuck connection. The fix:

- each poll read is a bounded child process (ServerAlive* plus a per-call wall
  clock). A timed-out read drops that round only and the next round starts a
  fresh ssh;
- a deploy summary that reports a failure still aborts exactly as before
  (`Assert-Com2DeploySummary`).

The tests lift the shipped helpers out of release_chat.ps1 with the PowerShell
AST, so they exercise the real text, and drive them with a fake `ssh` that
either answers or hangs.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE.parent / "release_chat.ps1"


def _powershell_exe():
    for name in ("pwsh", "powershell"):
        exe = shutil.which(name)
        if exe:
            return exe
    return None


def _extract_functions(*names):
    exe = _powershell_exe()
    if exe is None:
        raise unittest.SkipTest("no PowerShell runtime on this runner")
    wanted = "','".join(names)
    path_for_probe = str(SCRIPT).replace("'", "''")
    probe = (
        "$t=$null;$e=$null;"
        f"$ast=[System.Management.Automation.Language.Parser]::ParseFile('{path_for_probe}',[ref]$t,[ref]$e);"
        "$out=@();"
        f"foreach ($n in @('{wanted}')) {{"
        "  $fn=$ast.Find({param($a) $a -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $a.Name -eq $n},$true);"
        "  if (-not $fn) { Write-Output ('MISSING=' + $n); exit 3 }"
        "  $out += $fn.Extent.Text"
        "};"
        "$out -join \"`n\""
    )
    result = subprocess.run(
        [exe, "-NoProfile", "-NonInteractive", "-Command", probe],
        capture_output=True, text=True, timeout=120,
    )
    if result.returncode != 0:
        raise AssertionError(f"could not extract {names}: {result.stdout}{result.stderr}")
    return result.stdout


def _run_ps(body):
    exe = _powershell_exe()
    if exe is None:
        raise unittest.SkipTest("no PowerShell runtime on this runner")
    probe_file = Path(tempfile.mkdtemp(prefix="com2-poll-")) / "probe.ps1"
    try:
        probe_file.write_text(body, encoding="ascii")
        result = subprocess.run(
            [exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-File", str(probe_file)],
            capture_output=True, text=True, timeout=300,
        )
    finally:
        shutil.rmtree(probe_file.parent, ignore_errors=True)
    if result.returncode != 0:
        raise AssertionError(f"probe failed (exit {result.returncode}): {result.stdout}{result.stderr}")
    return [line.strip() for line in result.stdout.splitlines() if line.strip()]


def _quote_ps(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _fake_ssh(directory: Path, *, hang_seconds: int | None, output: str = "") -> str:
    """A stand-in `ssh` executable: either prints one line or hangs."""
    if os.name == "nt":
        path = directory / "fake-ssh.cmd"
        if hang_seconds is not None:
            body = f"@echo off\r\nping -n {hang_seconds} 127.0.0.1 >nul\r\necho late\r\n"
        else:
            body = f"@echo off\r\necho {output}\r\n"
        path.write_text(body, encoding="ascii")
        return str(path)
    path = directory / "fake-ssh"
    if hang_seconds is not None:
        body = f"#!/bin/sh\nsleep {hang_seconds}\necho late\n"
    else:
        body = f"#!/bin/sh\necho {output}\n"
    path.write_text(body, encoding="ascii")
    path.chmod(0o755)
    return str(path)


class Com2PollReadTimeout(unittest.TestCase):
    def test_a_hung_read_times_out_and_the_caller_can_move_on(self):
        tmp = Path(tempfile.mkdtemp(prefix="com2-poll-hang-"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        fake = _fake_ssh(tmp, hang_seconds=30)
        functions = _extract_functions("Invoke-Com2PollRead")
        body = (
            "$ErrorActionPreference='Stop'\n"
            f"{functions}\n"
            "$Script:Com2SshKey='test-key'\n"
            "$Script:Com2SshTarget='test-target'\n"
            "$Script:Com2PollCallTimeoutSeconds=2\n"
            f"$r = Invoke-Com2PollRead 'wsl journalctl -u u' {_quote_ps(fake)}\n"
            "Write-Output ('OK=' + $r.Ok)\n"
            "Write-Output ('FAILURE=' + $r.Failure)\n"
            "exit 0\n"
        )
        started = time.monotonic()
        lines = _run_ps(body)
        elapsed = time.monotonic() - started
        self.assertIn("OK=False", lines)
        self.assertIn("FAILURE=timeout", lines)
        self.assertLess(elapsed, 20, "the bounded read must not wait for the hung ssh")

    def test_a_healthy_read_returns_its_lines(self):
        tmp = Path(tempfile.mkdtemp(prefix="com2-poll-ok-"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        fake = _fake_ssh(tmp, hang_seconds=None, output="COM2_DEPLOY_SUMMARY=chat:PASS p01:SKIP")
        functions = _extract_functions("Invoke-Com2PollRead")
        body = (
            "$ErrorActionPreference='Stop'\n"
            f"{functions}\n"
            "$Script:Com2SshKey='test-key'\n"
            "$Script:Com2SshTarget='test-target'\n"
            "$Script:Com2PollCallTimeoutSeconds=10\n"
            f"$r = Invoke-Com2PollRead 'wsl journalctl -u u' {_quote_ps(fake)}\n"
            "Write-Output ('OK=' + $r.Ok)\n"
            "Write-Output ('OUTPUT=' + $r.Output)\n"
            "exit 0\n"
        )
        lines = _run_ps(body)
        self.assertIn("OK=True", lines)
        self.assertTrue(any("COM2_DEPLOY_SUMMARY=chat:PASS" in line for line in lines), lines)

    def test_a_timed_out_journal_read_is_null_for_the_loop(self):
        tmp = Path(tempfile.mkdtemp(prefix="com2-poll-null-"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        fake = _fake_ssh(tmp, hang_seconds=30)
        functions = _extract_functions("Invoke-Com2PollRead", "Get-Com2Journal")
        body = (
            "$ErrorActionPreference='Stop'\n"
            f"{functions}\n"
            "$Script:Com2SshKey='test-key'\n"
            "$Script:Com2SshTarget='test-target'\n"
            "$Script:Com2PollCallTimeoutSeconds=2\n"
            f"$j = Get-Com2Journal 'unit'\n"
            "if ($null -eq $j) { Write-Output 'NULL=True' } else { Write-Output ('NULL=False:' + $j) }\n"
            "exit 0\n"
        )
        started = time.monotonic()
        lines = _run_ps(body)
        self.assertIn("NULL=True", lines)
        self.assertLess(time.monotonic() - started, 20)


class Com2DeploySummaryVerdict(unittest.TestCase):
    def _verdict(self, summary: str) -> list[str]:
        functions = _extract_functions("Assert-Com2DeploySummary")
        body = (
            "$ErrorActionPreference='Stop'\n"
            f"{functions}\n"
            "try {\n"
            f"  Assert-Com2DeploySummary {_quote_ps(summary)}\n"
            "  Write-Output 'NO_THROW'\n"
            "} catch {\n"
            "  Write-Output ('THREW=' + $_.Exception.Message)\n"
            "}\n"
            "exit 0\n"
        )
        return _run_ps(body)

    def test_failed_or_missing_chat_state_still_aborts(self):
        for summary in (
            "chat:FAIL p01:PASS",
            "chat:PASS queue:FAIL",
            "p01:PASS",
            "",
        ):
            with self.subTest(summary=summary):
                lines = self._verdict(summary)
                self.assertTrue(
                    any(line.startswith("THREW=STEP2_FAIL") for line in lines), lines
                )

    def test_pass_and_skip_stay_accepted(self):
        for summary in (
            "chat:PASS p01:PASS b14:PASS queue:PASS executor:PASS "
            "tools_serialization:PASS queue_presence:PASS ai:PASS file-lane:PASS",
            "chat:SKIP p01:SKIP b14:SKIP queue:SKIP executor:SKIP "
            "tools_serialization:SKIP queue_presence:UNVERIFIABLE ai:SKIP file-lane:SKIP",
            # Healthy today, so healthy after this check: the summary of a run
            # that selected nothing, a harness warning and a pending file lane.
            "chat:SKIP p01:SKIP b14:SKIP queue:SKIP executor:SKIP file-lane:PASS",
            "chat:PASS p01:PASS b14:PASS queue:PASS executor:PASS "
            "tools_serialization:ERROR queue_presence:PASS ai:PASS file-lane:INSTALL_PENDING",
            # The COM2 scheduled timer was running and could not be started
            # again after the deploy: a warning, never a reason to stop here.
            "chat:PASS p01:PASS b14:PASS queue:PASS executor:PASS "
            "tools_serialization:PASS queue_presence:PASS ai:PASS file-lane:PASS cron_timer:ERROR",
            "chat:PASS p01:PASS b14:PASS queue:PASS executor:PASS "
            "tools_serialization:PASS queue_presence:PASS ai:PASS file-lane:PASS cron_timer:SKIP",
        ):
            with self.subTest(summary=summary):
                self.assertIn("NO_THROW", self._verdict(summary))

    def test_every_known_bad_verdict_aborts(self):
        # 2026-12-22 06:44: queue:ROLLBACK_FAILED passed the old check, which
        # only looked at :FAIL and chat. Each of these must stop the release.
        for summary in (
            "chat:PASS p01:PASS b14:PASS queue:ROLLBACK_FAILED executor:SKIP "
            "tools_serialization:SKIP queue_presence:SKIP ai:SKIP file-lane:SKIP",
            "chat:PASS p01:PASS b14:PASS queue:ROLLBACK executor:ROLLBACK "
            "tools_serialization:SKIP queue_presence:SKIP ai:SKIP file-lane:SKIP",
            "chat:PASS p01:PASS b14:PASS queue:PREPARE_FAILED executor:SKIP "
            "tools_serialization:SKIP queue_presence:SKIP ai:SKIP file-lane:SKIP",
            "chat:PASS p01:PASS b14:PASS queue:NOT_ATTEMPTED executor:NOT_ATTEMPTED "
            "tools_serialization:SKIP queue_presence:SKIP ai:SKIP file-lane:SKIP",
            "chat:PASS p01:PASS b14:PASS queue:PASS executor:PASS "
            "tools_serialization:PASS queue_presence:FAIL ai:PASS file-lane:PASS",
            "chat:PASS p01:PASS b14:PASS queue:PASS executor:PASS "
            "tools_serialization:PASS queue_presence:PASS ai:PASS halt:queue",
            "chat:PASS p01:PASS b14:PASS queue:PASS executor:PASS "
            "tools_serialization:PASS queue_presence:PASS ai:PASS file-lane:FAIL",
            "chat:PASS p01:PASS b14:PASS queue:PASS executor:PASS "
            "tools_serialization:PASS queue_presence:PASS ai:FAIL error_code=empty_answer file-lane:PASS",
            "chat:PASS p01:ROLLBACK_REQUIRED b14:HELD queue:PASS executor:PASS file-lane:PASS",
            "chat:PASS p01:PASS b14:PASS queue:PASS file-lane:PASS",
            "chat:PASS p01:PASS b14:PASS queue:WEIRD_STATE executor:SKIP "
            "tools_serialization:SKIP queue_presence:SKIP ai:SKIP file-lane:SKIP",
            # Any other value for the timer word is not a warning: it stops.
            "chat:PASS p01:PASS b14:PASS queue:PASS executor:PASS "
            "tools_serialization:PASS queue_presence:PASS ai:PASS file-lane:PASS cron_timer:FAIL",
            "chat:PASS p01:PASS b14:PASS queue:PASS executor:PASS "
            "tools_serialization:PASS queue_presence:PASS ai:PASS file-lane:PASS cron_timer:WEIRD",
        ):
            with self.subTest(summary=summary):
                lines = self._verdict(summary)
                self.assertTrue(
                    any(line.startswith("THREW=STEP2_FAIL") for line in lines), lines
                )


class CronTimerWarningIsCarried(unittest.TestCase):
    def test_a_timer_warning_is_named_in_the_release_summary_with_its_command(self):
        source = SCRIPT.read_text(encoding="utf-8")
        self.assertIn('"cron_timer" = @("PASS", "SKIP", "ERROR")', source)
        self.assertRegex(
            source,
            re.compile(r"cron_timer:ERROR.*\n.*CRON_TIMER_WARNING="),
        )
        self.assertIn("CRON_TIMER_ACTION=systemctl start padiem-chat-cron-com2.timer", source)


class PollLoopWiring(unittest.TestCase):
    def test_the_shipped_loop_drops_a_timed_out_round(self):
        source = SCRIPT.read_text(encoding="utf-8")
        self.assertIn("$Script:Com2PollCallTimeoutSeconds", source)
        self.assertIn("ServerAliveInterval=15", source)
        self.assertIn("ServerAliveCountMax=2", source)
        self.assertRegex(
            source,
            re.compile(r'journal read timed out or failed; dropping this round"\s*\n\s*continue'),
        )
        self.assertRegex(source, re.compile(r"Assert-Com2DeploySummary \$summaryLine"))


if __name__ == "__main__":
    unittest.main()

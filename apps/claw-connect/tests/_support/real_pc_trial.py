"""Shared by the tests of the guard itself: temporary names, and a PowerShell that says what it was refused.

The guard is never tried with the name of a real task, service or folder. A trial uses a temporary name, and
where the guard has to take a name for a real one, the test tells it so for that test only.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

import real_pc_gate as gate

SHELL = shutil.which("powershell.exe")
windows_only = pytest.mark.skipif(sys.platform != "win32" or not SHELL, reason="Windows PowerShell and its task store")
SECONDS = 180

#: Attempt 'what' { ... } prints what=<result>, or what=refused:<why>. Registered <name> counts the tasks of that name.
ATTEMPT = """
function Attempt([string] $What, [scriptblock] $Work) {
  try { $got = & $Work; Write-Output ($What + '=' + (@($got) -join ',')) } catch { Write-Output ($What + '=refused:' + $_.Exception.Message) }
}
function Registered([string] $Name) { return @(Get-ScheduledTask -TaskName $Name -ErrorAction SilentlyContinue).Count }
"""


def temporary() -> str:
    """A name a test may call its own."""
    return "PadiemTestGuard" + uuid.uuid4().hex


def not_a_tests_name() -> str:
    """A name that is nobody's: no task or service has it, and no test may call it its own."""
    return "PadiemGuardTrial" + uuid.uuid4().hex


def shell(script: Path, *more: str) -> subprocess.CompletedProcess:
    return subprocess.run([SHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script), *more],
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=SECONDS)


def gated(tmp_path: Path, body: str, *mine: str) -> str:
    """What a script prints that runs behind the gate, under the strictest mode, as the installer's own scripts do."""
    script = tmp_path / ("gated-" + uuid.uuid4().hex + ".ps1")
    script.write_text("Set-StrictMode -Version Latest\n" + gate.gate_for(*mine) + "$ErrorActionPreference = 'Stop'\n" + body,
                      encoding="utf-8")
    done = shell(script)
    assert done.returncode == 0, done.stdout + done.stderr
    return done.stdout

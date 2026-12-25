"""The updater's run log: each run leaves one short line, a failure leaves its reason.

A line carries a time, a step, a result word and an exception type name. A message
that is not a fixed refusal word, a path, a device id and any secret never reaches
the file. The log sits in the locked updater root, so a refused lock writes nothing.
A log name that is a link, or whose data is shared with another name, is never
written to. A run whose log cannot be written keeps its exit code.
"""
from __future__ import annotations

import os
import re
import runpy
import shutil
import subprocess
import sys
from pathlib import Path, PureWindowsPath

import pytest

ROOT = Path(__file__).resolve().parents[3]
UPDATER = runpy.run_path(str(ROOT / "apps/padiem-chat/app/pc_helper_update.py"))
sys.path.insert(0, str(Path(__file__).resolve().parent / "_support"))

from install_sandbox import sandboxed_updater  # noqa: E402
LINE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z step=[a-z_]+ result=[a-z_]+ exception=[A-Za-z_]+$")

_DRIVER = r'''
param([string]$Source,[string]$TestRoot,[string]$Case)
$ErrorActionPreference = 'Stop'
. $Source -LibraryOnly
$script:Root = $TestRoot
$script:Exe = Join-Path $TestRoot 'helper.exe'
$script:Status = Join-Path $TestRoot 'status.json'
$script:Journal = Join-Path $TestRoot 'journal.json'
$script:LogPath = Join-Path $TestRoot 'updater.log'
function Assert-Locked { param($path,[switch]$Private) }
# The helper of this PC is running, as on any healthy PC: a run then has nothing to start and adds no line of its own.
function Get-HelperTask { [PSCustomObject]@{State='Running'} }
function Write-AtomicJson { param($path,$value) }
function Get-UpdateAcl { param($path) $null }
function Test-UpdateAcl { param($path,$sddl) $true }
switch ($Case) {
    'success' { function Invoke-HelperUpdate { Set-Result ([PSCustomObject]@{status='installed'}) 'current' } }
    'download' { function Invoke-HelperUpdate { Set-Result ([PSCustomObject]@{status='installed'}) 'download_failed' } }
    'digest' {
        # #9293: a recorded hash that differs from the file is repaired, no longer a refusal. A record that is not a
        # valid install record still stops the run with its fixed refusal word.
        [IO.File]::WriteAllText($script:Exe,'current bytes')
        [IO.File]::WriteAllText($script:Status, (@{status='installed'; sha256='not-a-hash'; device_id='fixture-device-secret'} | ConvertTo-Json))
    }
    'exception' { function Invoke-HelperUpdate { throw [System.IO.IOException]::new('refused at C:\secret\helper.exe') } }
    'unwritable' {
        $script:LogPath = Join-Path $TestRoot 'missing-folder\updater.log'
        function Invoke-HelperUpdate { }
    }
    'locked' {
        function Assert-Locked { param($path,[switch]$Private) throw 'unsafe_owner_or_inheritance' }
        function Invoke-HelperUpdate { [IO.File]::WriteAllText((Join-Path $TestRoot 'helper-called.txt'),'x') }
    }
    'rotate' {
        $script:LogMaxBytes = 120
        [IO.File]::WriteAllText($script:LogPath, ('x' * 200) + [Environment]::NewLine)
        Write-UpdateLog 'run' 'finished' 'none'
        exit 0
    }
}
Invoke-UpdateRun
'''

_PATHS = r'''
param([string]$Source)
$ErrorActionPreference = 'Stop'
. $Source -LibraryOnly
Write-Output ('ROOT=' + $script:Root)
Write-Output ('LOG=' + $script:LogPath)
'''


def _powershell(driver, *args):
    shell = shutil.which("powershell.exe")
    assert shell
    return subprocess.run(
        [shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(driver), *args],
        env={key: value for key, value in os.environ.items() if key.upper() != "PSMODULEPATH"},
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
    )


def _run(tmp_path, case):
    source = tmp_path / "update.ps1"
    driver = tmp_path / "driver.ps1"
    source.write_text(sandboxed_updater(UPDATER["helper_update_script"]()), encoding="utf-8")
    driver.write_text(_DRIVER, encoding="utf-8")
    return _powershell(driver, "-Source", str(source), "-TestRoot", str(tmp_path), "-Case", case)


def _lines(tmp_path):
    path = tmp_path / "updater.log"
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def _facts(tmp_path):
    """The log lines without their time stamp: the step, result and exception words."""
    return [line.split(" ", 1)[1] for line in _lines(tmp_path)]


def _symlink_or_skip(link: Path, target: Path) -> None:
    try:
        os.symlink(target, link)
    except OSError as error:
        pytest.skip(f"creating a symbolic link needs a privilege this session lacks ({error.winerror})")


windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell updater")


@windows_only
def test_a_successful_run_logs_start_result_and_finish(tmp_path):
    result = _run(tmp_path, "success")
    assert result.returncode == 0, result.stdout + result.stderr
    lines = _lines(tmp_path)
    assert all(LINE.match(line) for line in lines), lines
    assert _facts(tmp_path) == [
        "step=run result=started exception=none",
        "step=result result=current exception=none",
        "step=run result=finished exception=none",
    ]


@windows_only
def test_a_download_failure_is_logged_as_its_result_word(tmp_path):
    result = _run(tmp_path, "download")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "step=result result=download_failed exception=none" in _facts(tmp_path)


@windows_only
def test_an_invalid_install_record_block_is_logged_and_keeps_exit_code_one(tmp_path):
    result = _run(tmp_path, "digest")
    assert result.returncode == 1, result.stdout + result.stderr
    lines = _lines(tmp_path)
    assert all(LINE.match(line) for line in lines), lines
    assert "step=run result=invalid_install_record exception=RuntimeException" in _facts(tmp_path)
    text = "\n".join(lines)
    assert "fixture-device-secret" not in text and str(tmp_path) not in text and "helper.exe" not in text


@windows_only
def test_an_unexpected_exception_logs_only_its_type_name(tmp_path):
    result = _run(tmp_path, "exception")
    assert result.returncode == 1, result.stdout + result.stderr
    lines = _lines(tmp_path)
    assert "step=run result=unexpected exception=IOException" in _facts(tmp_path)
    text = "\n".join(lines)
    assert "secret" not in text and "C:" not in text and "refused" not in text


@windows_only
def test_the_log_rotates_once_past_its_size_limit(tmp_path):
    result = _run(tmp_path, "rotate")
    assert result.returncode == 0, result.stdout + result.stderr
    assert (tmp_path / "updater.log.1").read_text(encoding="utf-8").startswith("x" * 200)
    assert _facts(tmp_path) == ["step=run result=finished exception=none"]


@windows_only
def test_a_log_that_cannot_be_written_does_not_change_the_run(tmp_path):
    result = _run(tmp_path, "unwritable")
    assert result.returncode == 0, result.stdout + result.stderr
    assert not (tmp_path / "missing-folder").exists()


@windows_only
def test_the_default_log_sits_in_the_locked_root(tmp_path):
    driver = tmp_path / "paths.ps1"
    source = tmp_path / "update.ps1"
    driver.write_text(_PATHS, encoding="utf-8")
    source.write_text(sandboxed_updater(UPDATER["helper_update_script"]()), encoding="utf-8")
    result = _powershell(driver, "-Source", str(source))
    assert result.returncode == 0, result.stdout + result.stderr
    values = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
    assert PureWindowsPath(values["LOG"]).name == "updater.log"
    assert PureWindowsPath(values["LOG"]).parent == PureWindowsPath(values["ROOT"])


@windows_only
def test_a_refused_lock_writes_no_log_and_keeps_exit_code_one(tmp_path):
    result = _run(tmp_path, "locked")
    assert result.returncode == 1, result.stdout + result.stderr
    assert not (tmp_path / "helper-called.txt").exists()
    assert not (tmp_path / "updater.log").exists()


@windows_only
def test_a_hard_linked_log_is_skipped_and_the_shared_file_is_untouched(tmp_path):
    victim = tmp_path / "victim.txt"
    victim.write_text("keep", encoding="utf-8")
    os.link(victim, tmp_path / "updater.log")
    result = _run(tmp_path, "success")
    assert result.returncode == 0, result.stdout + result.stderr
    assert victim.read_text(encoding="utf-8") == "keep"
    assert (tmp_path / "updater.log").read_text(encoding="utf-8") == "keep"


@windows_only
def test_a_symbolic_link_log_is_skipped_and_the_target_is_untouched(tmp_path):
    victim = tmp_path / "victim.txt"
    victim.write_text("keep", encoding="utf-8")
    _symlink_or_skip(tmp_path / "updater.log", victim)
    result = _run(tmp_path, "success")
    assert result.returncode == 0, result.stdout + result.stderr
    assert victim.read_text(encoding="utf-8") == "keep"


@windows_only
def test_a_hard_linked_previous_log_blocks_rotation_and_the_shared_file_is_untouched(tmp_path):
    victim = tmp_path / "victim.txt"
    victim.write_text("keep", encoding="utf-8")
    (tmp_path / "updater.log").write_text("x" * 200 + "\n", encoding="utf-8")
    os.link(victim, tmp_path / "updater.log.1")
    result = _run(tmp_path, "rotate")
    assert result.returncode == 0, result.stdout + result.stderr
    assert victim.read_text(encoding="utf-8") == "keep"
    assert (tmp_path / "updater.log").read_text(encoding="utf-8") == "x" * 200 + "\n"


def test_the_shipped_script_drops_only_comments_and_wire_whitespace():
    """The PC runs the reviewed source plus the paired block, minus what PowerShell does not execute.

    Code tokens are unchanged. The wire copy drops whole-line comments, blank
    lines, indentation and the trailing review note, because the merged source
    has to fit one 32767-character Mesh command.
    """
    reviewed = UPDATER["_compose_paired_updater"]().split("\n")
    expected = []
    for line in reviewed:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        expected.append(re.sub(r"\s+#\s*tier-limit-keep:.*$", "", line).strip())
    shipped = UPDATER["helper_update_script"]().split("\n")
    assert shipped == expected + [""]
    assert len(shipped) - 1 < len(reviewed)

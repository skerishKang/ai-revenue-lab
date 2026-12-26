"""#9311 - stopping the helper ends its child process too, so an update or a rollback does not wait on a process nobody stops.

The helper is a single-file EXE: the process the scheduled task starts is its bootloader, and the program runs as a child
with the same path that keeps the named pipe. Stop-ScheduledTask ends only the bootloader. Here two real processes with
the same path stand in for that pair (copies of powershell.exe named like the helper, in a temporary folder): the parent
starts the child. Windows only.
"""
from __future__ import annotations

import os
import runpy
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
UPDATER = runpy.run_path(str(ROOT / "apps/padiem-chat/app/pc_helper_update.py"))
sys.path.insert(0, str(Path(__file__).resolve().parent / "_support"))

from install_sandbox import sandboxed_updater  # noqa: E402
PAIRED = runpy.run_path(str(ROOT / "apps/padiem-chat/app/pc_helper_paired_update.py"))
pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell and processes")

_DRIVER = r'''
param([string]$Source,[string]$Dir,[string]$Case)
$ErrorActionPreference = 'Stop'
. $Source -LibraryOnly
$exe = Join-Path $Dir 'padiem-user-helper.exe'
Copy-Item -LiteralPath (Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe') -Destination $exe
$script:Exe = $exe
$script:LogPath = Join-Path $Dir 'updater.log'
# CI runners can run other helper-named processes with no readable path; the production listing refuses those (fail closed).
# This test lists only the fixture's own copy, by its path.
function Get-HelperProcesses { @(Get-CimInstance Win32_Process -Filter "Name='padiem-user-helper.exe'" | Where-Object { $_.ExecutablePath -eq $script:Exe }) }
Set-Content -LiteralPath (Join-Path $Dir 'child.ps1') -Value 'Start-Sleep -Seconds 300'
Set-Content -LiteralPath (Join-Path $Dir 'parent.ps1') -Value @(
    ('Start-Process -FilePath "' + $exe + '" -ArgumentList "-NoProfile","-NonInteractive","-File","' + (Join-Path $Dir 'child.ps1') + '" -WindowStyle Hidden'),
    'Start-Sleep -Seconds 300')
$parent = Start-Process -FilePath $exe -ArgumentList @('-NoProfile','-NonInteractive','-File',(Join-Path $Dir 'parent.ps1')) -WindowStyle Hidden -PassThru
$script:TaskParentId = $parent.Id
# What the task stop does: it ends the process the task started (the bootloader), and nothing else.
function Stop-ScheduledTask { param($TaskName,$TaskPath) Stop-Process -Id $script:TaskParentId -Force -ErrorAction SilentlyContinue }
function Get-UpdateNow { [DateTime]::UtcNow }
Start-Sleep -Seconds 8
try {
    if ($Case -eq 'tree') {
        $before = @(Get-HelperProcesses).Count
        Stop-ScheduledTask -TaskName $script:HelperTask -TaskPath $script:TaskFolder
        Start-Sleep -Seconds 2
        $afterTask = @(Get-HelperProcesses).Count
        $ok = Stop-HelperTree
        "BEFORE=$before"
        "AFTER_TASK_STOP=$afterTask"
        "TREE_STOP=$ok"
        "LEFT=" + @(Get-HelperProcesses).Count
    } elseif ($Case -eq 'rollback' -or $Case -eq 'busy') {
        function Wait-HelperReady { param($status,$ready,$deadline) $false }
        function Disable-OriginalHelper { }
        function Enable-OriginalHelper { }
        function Start-OriginalHelper { }
        function Get-HelperTask { [PSCustomObject]@{State='Ready'} }
        function Wait-HelperIdle { param($drain,$deadline) $false }
        function Restore-Previous { param($journal) 'RESTORED=yes' }
        $drain = [PSCustomObject]@{}
        $drain | Add-Member ScriptMethod Reset { $true }
        $ready = [PSCustomObject]@{}
        $readyNow = ($Case -eq 'busy')
        $ready | Add-Member ScriptMethod WaitOne { param($t) $readyNow }
        if ($Case -eq 'rollback') { Stop-ScheduledTask -TaskName $script:HelperTask -TaskPath $script:TaskFolder; Start-Sleep -Seconds 2 }
        $journal = [PSCustomObject]@{paired=$false; next=[PSCustomObject]@{}}
        try { Complete-PendingUpdate $journal $drain $ready; 'RESULT=ok' } catch { 'RESULT=error:' + $_.Exception.Message }
        "LEFT=" + @(Get-HelperProcesses).Count
    }
} finally {
    foreach ($p in @(Get-HelperProcesses)) {
        Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
    }
}
'''


def _run(tmp_path, case):
    source = tmp_path / "update.ps1"
    driver = tmp_path / "driver.ps1"
    work = tmp_path / "work"
    work.mkdir()
    source.write_text(sandboxed_updater(UPDATER["helper_update_script"]()), encoding="utf-8")
    driver.write_text(_DRIVER, encoding="utf-8")
    done = subprocess.run(
        [shutil.which("powershell.exe"), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
         str(driver), "-Source", str(source), "-Dir", str(work), "-Case", case],
        env={k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"},
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=240)
    out = {line.split("=", 1)[0]: line.split("=", 1)[1] for line in done.stdout.splitlines() if "=" in line}
    out["_raw"] = done.stdout + done.stderr
    return out


def test_the_fixture_reproduces_a_child_left_behind_by_the_task_stop(tmp_path):
    out = _run(tmp_path, "tree")
    # Two processes of the program are running, and the task stop ends only one of them.
    assert out["BEFORE"] == "2", out["_raw"]
    assert out["AFTER_TASK_STOP"] == "1", out["_raw"]


def test_the_tree_stop_leaves_no_helper_process(tmp_path):
    out = _run(tmp_path, "tree")
    assert out["TREE_STOP"] == "True", out["_raw"]
    assert out["LEFT"] == "0", out["_raw"]


def test_a_rollback_whose_new_helper_never_announced_ready_stops_the_leftover_and_restores(tmp_path):
    out = _run(tmp_path, "rollback")
    assert out["RESULT"] == "ok", out["_raw"]
    assert out["RESTORED"] == "yes" and out["LEFT"] == "0", out["_raw"]


def test_a_rollback_with_a_ready_but_busy_helper_is_left_alone(tmp_path):
    out = _run(tmp_path, "busy")
    assert out["RESULT"] == "error:rollback_waiting", out["_raw"]
    assert out["LEFT"] == "2", out["_raw"]


def test_the_forced_update_branches_stop_the_tree_instead_of_only_the_task():
    source = UPDATER["helper_update_script"]()
    assert "$idle = Stop-HelperTree" in source
    assert "Stop-ScheduledTask -TaskName $script:HelperTask -TaskPath $script:TaskFolder\n                    $idle = Wait-HelperIdle" not in source
    paired = PAIRED["PAIRED_PS_BLOCK"]
    assert "$idle=Stop-HelperTree" in paired
    assert "Stop-ScheduledTask -TaskName $script:HelperTask -TaskPath $script:TaskFolder\n                $idle=Wait-HelperIdle" not in paired


def test_the_rollback_branch_stops_the_tree_only_when_the_new_helper_never_announced_ready():
    source = UPDATER["helper_update_script"]()
    assert "if (-not $ready.WaitOne(0)) {" in source
    assert "if (-not (Stop-HelperTree)) { throw 'rollback_waiting' }" in source

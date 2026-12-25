"""#8961 - the replace ends the running helper, swaps the two names, and a failed run says where it stopped.

The reported PC kept an rc2 helper while the rollout said nothing failed: the run exited 1, no helper was
stopped, and the install record never carried a failure. These cases run the real updater with the network,
the scheduler and the ACL ports replaced by fixtures, and read the install record and the run log afterwards.
Windows only.
"""
from __future__ import annotations

import json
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
pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell updater")

OLD = b"old helper bytes"
NEW = b"new helper bytes"

_DRIVER = r'''
param([string]$Source,[string]$TestRoot,[string]$Case)
$ErrorActionPreference = 'Stop'
. $Source -LibraryOnly
$script:Root = $TestRoot
$script:LogPath = Join-Path $TestRoot 'updater.log'
$script:Exe = Join-Path $TestRoot 'padiem-user-helper.exe'
$script:Status = Join-Path $TestRoot 'helper-status.json'
$script:Candidate = Join-Path $TestRoot 'candidate.exe'
$script:Backup = Join-Path $TestRoot 'previous.exe'
$script:Journal = Join-Path $TestRoot 'pending.json'
$script:starts = 0; $script:stops = 0; $script:killed = 0; $script:downloads = 0
$oldSha = (Get-FileHash -LiteralPath $script:Exe -Algorithm SHA256).Hash.ToLowerInvariant()
$script:targetSha = (Get-FileHash -LiteralPath (Join-Path $TestRoot 'target.bin') -Algorithm SHA256).Hash.ToLowerInvariant()
[IO.File]::WriteAllText($script:Status, (@{status='installed'; sha256=$oldSha; version='0.3.0-rc2'; device_id='fixture'; auto_update=$true} | ConvertTo-Json -Compress))
function Assert-Locked { param($path,[switch]$Private) }
function Get-UpdateAcl { param($path) 'acl' }
function Test-UpdateAcl { param($path,$sddl) $true }
function Set-UpdateAcl { param($path,$sddl) }
function Get-HelperTask { if ($Case -eq 'running_once') { [PSCustomObject]@{State='Running'} } else { [PSCustomObject]@{State='Ready'} } }
function Get-TaskSid($task) { [Security.Principal.WindowsIdentity]::GetCurrent().User }
function Get-CimInstance { [PSCustomObject]@{UserName='fixture'} }
function Start-ScheduledTask { param($TaskName,$TaskPath) $script:starts++ }
function Stop-ScheduledTask { param($TaskName,$TaskPath) $script:stops++ }
function Disable-OriginalHelper { }
function Enable-OriginalHelper { }
function Test-LockedLeftover { param($path) $true }
function Stop-Process { param($Id,[switch]$Force) $script:killed++ }
function Wait-UpdateTick { }
function Wait-HelperReady { param($status,$ready,$deadline) $true }
function Get-AuthenticodeSignature { param($LiteralPath) [PSCustomObject]@{Status='NotSigned'} }
function New-UpdateEvent {
    param($name,$userSid,[switch]$SignalByUser)
    $event = [PSCustomObject]@{signaled=$false}
    $event | Add-Member ScriptMethod Set { $this.signaled = $true }
    $event | Add-Member ScriptMethod Reset { $this.signaled = $false }
    $event | Add-Member ScriptMethod WaitOne { param($t) $true }
    $event | Add-Member ScriptMethod Dispose { }
    return $event
}
$script:processCalls = 0
function Get-HelperProcesses {
    # 'stopped': one process answers twice after the task stop, then none. 'running_once': one process stays.
    if ($Case -eq 'running_once') { return [PSCustomObject]@{ProcessId=4243; ExecutablePath=$script:Exe} }
    if ($Case -eq 'stopped') {
        $script:processCalls++
        if ($script:processCalls -le 2) { return [PSCustomObject]@{ProcessId=4242; ExecutablePath=$script:Exe} }
    }
    return @()
}
if ($Case -eq 'stopped') { function Wait-HelperIdle { param($drain,$deadline) $false } }
function Get-Manifest($deviceId) {
    [PSCustomObject]@{version='0.3.0-rc5'; sha256=$script:targetSha; min_supported_version='0.3.0-rc1';
        download_url='https://downloads.padiem.net/pc-helper/0.3.0-rc5/padiem-user-helper.exe'}
}
function Receive-UpdateFile($url,$hostName,$path,$maxBytes,$deviceId) {
    $script:downloads++
    [IO.File]::Copy((Join-Path $TestRoot 'target.bin'), $path, $true)
}
function Move-Item {
    param($LiteralPath,$Destination,[switch]$Force)
    # The second rename of the swap is refused in 'swap_refused'; every other move is the real one.
    if ($Case -eq 'swap_refused' -and $LiteralPath -eq $script:Candidate -and $Destination -eq $script:Exe) {
        throw 'sharing_violation'
    }
    Microsoft.PowerShell.Management\Move-Item -LiteralPath $LiteralPath -Destination $Destination -Force:$Force
}
if ($Case -eq 'running_once') {
    Start-OriginalHelper
    Start-OriginalHelper
} else {
    try { Invoke-UpdateRun; 'RESULT=ok' } catch { 'RESULT=error:' + $_.Exception.Message }
}
'DOWNLOADS=' + $script:downloads
'STARTS=' + $script:starts
'STOPS=' + $script:stops
'KILLED=' + $script:killed
'EXE_SHA=' + (Get-FileHash -LiteralPath $script:Exe -Algorithm SHA256).Hash.ToLowerInvariant()
'CANDIDATE_LEFT=' + (Test-Path -LiteralPath $script:Candidate)
'BACKUP_LEFT=' + (Test-Path -LiteralPath $script:Backup)
'STATUS=' + (Get-Content -LiteralPath $script:Status -Raw)
'LOG=' + ((Get-Content -LiteralPath $script:LogPath -ErrorAction SilentlyContinue) -join '|')
'''


def _run(tmp_path, case, *, leftover=None):
    work = tmp_path / "work"
    work.mkdir()
    source = tmp_path / "update.ps1"
    driver = tmp_path / "driver.ps1"
    source.write_text(sandboxed_updater(UPDATER["helper_update_script"]()), encoding="utf-8")
    driver.write_text(_DRIVER, encoding="utf-8")
    (work / "padiem-user-helper.exe").write_bytes(OLD)
    (work / "target.bin").write_bytes(NEW)
    if leftover is not None:
        (work / "candidate.exe").write_bytes(leftover)
    done = subprocess.run(
        [shutil.which("powershell.exe"), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
         str(driver), "-Source", str(source), "-TestRoot", str(work), "-Case", case],
        env={k: v for k, v in __import__("os").environ.items() if k.upper() != "PSMODULEPATH"},
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
    out = {line.split("=", 1)[0]: line.split("=", 1)[1] for line in done.stdout.splitlines() if "=" in line}
    out["_raw"] = done.stdout + done.stderr
    out["status"] = json.loads(out["STATUS"]) if out.get("STATUS") else {}
    return out


def _new_sha():
    import hashlib
    return hashlib.sha256(NEW).hexdigest()


def _old_sha():
    import hashlib
    return hashlib.sha256(OLD).hexdigest()


def test_a_running_helper_is_stopped_and_waited_for_before_the_names_change(tmp_path):
    out = _run(tmp_path, "stopped")
    assert out["RESULT"] == "ok", out["_raw"]
    assert out["STOPS"] == "1" and out["KILLED"] == "1", out["_raw"]
    assert out["EXE_SHA"] == _new_sha(), out["_raw"]
    assert "step=helper result=stopped exception=none" in out["LOG"], out["LOG"]
    assert out["status"]["update_result"] == "success", out["status"]


def test_a_refused_swap_puts_the_old_helper_back_and_reports_the_replace_stage(tmp_path):
    out = _run(tmp_path, "swap_refused")
    assert out["RESULT"] == "error:replace_failed", out["_raw"]
    # The old bytes are still the installed file and the refused replacement left nothing behind.
    assert out["EXE_SHA"] == _old_sha(), out["_raw"]
    assert out["CANDIDATE_LEFT"] == "False" and out["BACKUP_LEFT"] == "False", out["_raw"]
    assert "step=replace result=restored exception=none" in out["LOG"], out["LOG"]
    assert "step=run result=replace_failed exception=RuntimeException" in out["LOG"], out["LOG"]


def test_a_failed_run_records_its_stage_and_release_where_the_server_reads_them(tmp_path):
    out = _run(tmp_path, "swap_refused")
    status = out["status"]
    # The result word the rollout count maps to `failed`, with the release the run was installing.
    assert status["update_result"] == "run_failed", status
    assert status["update_target_sha256"] == _new_sha(), status
    assert status["update_failed_step"] == "replace", status
    assert status["update_failed_error"] == "replace_failed", status
    # The record keeps the installed file's own digest: nothing is claimed as installed.
    assert status["sha256"] == _old_sha(), status
    # No path, device id or free text may ride in the failure words.
    assert str(tmp_path).lower() not in json.dumps(status).lower(), status


def test_a_leftover_candidate_that_is_already_the_target_is_not_downloaded_again(tmp_path):
    out = _run(tmp_path, "reuse", leftover=NEW)
    assert out["RESULT"] == "ok", out["_raw"]
    assert out["DOWNLOADS"] == "0", out["_raw"]
    assert "step=download result=reused exception=none" in out["LOG"], out["LOG"]
    assert out["EXE_SHA"] == _new_sha(), out["_raw"]


def test_a_leftover_candidate_that_is_not_the_target_is_removed_and_fetched_again(tmp_path):
    out = _run(tmp_path, "stale", leftover=b"an older candidate")
    assert out["RESULT"] == "ok", out["_raw"]
    assert out["DOWNLOADS"] == "1", out["_raw"]
    assert "step=download result=discarded exception=none" in out["LOG"], out["LOG"]
    assert "step=download result=finished exception=none" in out["LOG"], out["LOG"]
    assert out["EXE_SHA"] == _new_sha(), out["_raw"]


def test_a_helper_that_is_already_running_is_not_started_a_second_time(tmp_path):
    out = _run(tmp_path, "running_once")
    assert out["STARTS"] == "0", out["_raw"]
    assert "step=restart result=already_running exception=none" in out["LOG"], out["LOG"]


def test_the_shipped_script_swaps_by_rename_and_keeps_one_start_per_run():
    source = UPDATER["helper_update_script"]()
    # Rename swap with the rollback name, not a copy over the live image.
    assert "Swap-InByRename $script:Candidate $script:Exe $m.sha256 $acl" in source
    assert "Move-Item -LiteralPath $target -Destination $script:Backup -Force" in source
    assert "Move-Item -LiteralPath $newPath -Destination $target -Force" in source
    assert "Copy-Item -LiteralPath $script:Exe -Destination $script:Backup" not in source
    # The running helper is ended before the names change, and only a helper that will not end defers.
    assert "$stopped = Stop-HelperForReplace" in source
    assert "if (-not $stopped) { Set-Result $status 'deferred'; return }" in source
    # One start per run.
    assert "if ($script:HelperStarted) { return }" in source
    # A failed run writes its stage and error into the install record.
    assert "Set-RunFailure $script:Step" in source
    assert "update_failed_step" in source and "update_failed_error" in source

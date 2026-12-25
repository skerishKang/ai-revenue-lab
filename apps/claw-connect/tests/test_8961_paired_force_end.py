"""#8961 - the paired release path ends a helper that will not drain, then swaps the trio.

The paired updater used to defer silently whenever the running helper did not
drain within the grace window, so a helper that never drains never received the
release. These cases run the real rendered updater with the network, scheduler
and ACL ports replaced by fixtures, and read the install record and the run log
afterwards: graceful drain, stop request, forced stop, and a helper that will
not end at all. Windows only.
"""
from __future__ import annotations

import hashlib
import json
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
pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell updater")

VERSION = "0.3.0-rc6"
OLD_HELPER = b"old paired helper bytes"
NEW_HELPER = b"new paired helper bytes"
OLD_PARSER = b"old paired parser bytes"
NEW_PARSER = b"new paired parser bytes"
OLD_MANIFEST = b"old paired manifest bytes"

_DRIVER = r'''
param([string]$Source,[string]$TestRoot,[string]$Case)
$ErrorActionPreference = 'Stop'
. $Source -LibraryOnly
$script:Root = $TestRoot
$script:LogPath = Join-Path $TestRoot 'updater.log'
$script:Exe = Join-Path $TestRoot 'padiem-user-helper.exe'
$script:ParserExe = Join-Path $TestRoot 'padiem-document-parser.exe'
$script:BundleManifest = Join-Path $TestRoot 'pc-helper-manifest.json'
$script:Candidate = Join-Path $TestRoot 'candidate.exe'
$script:ParserCandidate = Join-Path $TestRoot 'candidate-parser.exe'
$script:ManifestCandidate = Join-Path $TestRoot 'candidate-manifest.json'
$script:Backup = Join-Path $TestRoot 'previous.exe'
$script:ParserBackup = Join-Path $TestRoot 'previous-parser.exe'
$script:ManifestBackup = Join-Path $TestRoot 'previous-manifest.json'
$script:Journal = Join-Path $TestRoot 'pending.json'
$script:Status = Join-Path $TestRoot 'helper-status.json'
$script:starts = 0; $script:stops = 0; $script:killed = 0; $script:downloads = 0
$script:calls = 0
$script:clock = 0
if ($Case -in @('force_needed','still_running')) { $Force = $true }
if ($Case -eq 'still_running') { $Force = $false }
function Get-UpdateNow {
    if ($Case -in @('force_needed','still_running')) {
        return ([DateTime]::UtcNow).AddMinutes([double]$script:clock)
    }
    return [DateTime]::UtcNow
}
function Wait-UpdateTick { if ($Case -in @('force_needed','still_running')) { $script:clock += 1 } }
function Assert-Locked { param($path,[switch]$Private) }
function Get-UpdateAcl { param($path) 'acl' }
function Test-UpdateAcl { param($path,$sddl) $true }
function Set-UpdateAcl { param($path,$sddl) }
function Get-HelperTask { [PSCustomObject]@{State='Ready'} }
function Get-TaskSid($task) { [Security.Principal.WindowsIdentity]::GetCurrent().User }
function Get-CimInstance { [PSCustomObject]@{UserName='fixture'} }
function Start-ScheduledTask { param($TaskName,$TaskPath) $script:starts++ }
function Stop-ScheduledTask { param($TaskName,$TaskPath) $script:stops++ }
function Disable-OriginalHelper { }
function Enable-OriginalHelper { }
function Stop-Process { param($Id,[switch]$Force) $script:killed++ }
function Wait-HelperReady { param($status,$ready,$deadline) $true }
function Get-AuthenticodeSignature { param($LiteralPath) [PSCustomObject]@{Status='NotSigned'} }
function Read-UpdatePreference { param($sid) [PSCustomObject]@{auto=$true} }
function Get-ParserVersion { param($path) @('0.3.0-rc6') }
function New-UpdateEvent {
    param($name,$userSid,[switch]$SignalByUser)
    $event = [PSCustomObject]@{signaled=$false}
    $event | Add-Member ScriptMethod Set { $this.signaled = $true }
    $event | Add-Member ScriptMethod Reset { $this.signaled = $false }
    $event | Add-Member ScriptMethod WaitOne { param($t) $true }
    $event | Add-Member ScriptMethod Dispose { }
    return $event
}
function Get-HelperProcesses {
    # idle_exit / stop_request: one paired process answers the first call, then the helper is gone.
    # force_needed: the process survives the stop request and the force inside Stop-HelperForReplace
    # (two kills) and only ends when Stop-HelperTree lands its own kill (third kill).
    # still_running: the process never ends.
    $script:calls++
    if ($Case -eq 'idle_exit') { if ($script:calls -le 1) { return @([PSCustomObject]@{ProcessId=51; ExecutablePath=$script:Exe}, [PSCustomObject]@{ProcessId=52; ExecutablePath=$script:Exe}) } return @() }
    if ($Case -eq 'stop_request') { if ($script:killed -eq 0 -and $script:stops -le 1) { return @([PSCustomObject]@{ProcessId=51; ExecutablePath=$script:Exe}, [PSCustomObject]@{ProcessId=52; ExecutablePath=$script:Exe}) } return @() }
    if ($Case -eq 'force_needed') { if ($script:killed -ge 3) { return @() } return @([PSCustomObject]@{ProcessId=61; ExecutablePath=$script:Exe}) }
    if ($Case -eq 'still_running') { return @([PSCustomObject]@{ProcessId=71; ExecutablePath=$script:Exe}) }
    return @()
}
if ($Case -in @('stop_request','force_needed','still_running')) { function Wait-HelperIdle { param($drain,$deadline) $false } }
function Get-Manifest($deviceId) {
    $root = 'https://downloads.padiem.net/pc-helper/0.3.0-rc6/'
    [PSCustomObject]@{version='0.3.0-rc6'; sha256=$script:targetSha; parser_sha256=$script:targetParserSha;
        release_manifest_sha256=$script:targetManifestSha; min_supported_version='0.3.0-rc1';
        download_url=$root + 'padiem-user-helper.exe'; parser_download_url=$root + 'padiem-document-parser.exe';
        release_manifest_url=$root + 'pc-helper-manifest.json'}
}
function Receive-UpdateFile($url,$hostName,$path,$maxBytes,$deviceId) {
    $script:downloads++
    $map = @{ $script:Candidate = 'new-helper.bin'; $script:ParserCandidate = 'new-parser.bin'; $script:ManifestCandidate = 'new-manifest.json' }
    [IO.File]::Copy((Join-Path $TestRoot $map[$path]), $path, $true)
}
$oldSha = (Get-FileHash -LiteralPath $script:Exe -Algorithm SHA256).Hash.ToLowerInvariant()
$oldParserSha = (Get-FileHash -LiteralPath $script:ParserExe -Algorithm SHA256).Hash.ToLowerInvariant()
[IO.File]::WriteAllText($script:BundleManifest, 'old-manifest-bytes', [Text.UTF8Encoding]::new($false))
$oldManifestSha = (Get-FileHash -LiteralPath $script:BundleManifest -Algorithm SHA256).Hash.ToLowerInvariant()
$script:targetSha = (Get-FileHash -LiteralPath (Join-Path $TestRoot 'new-helper.bin') -Algorithm SHA256).Hash.ToLowerInvariant()
$script:targetParserSha = (Get-FileHash -LiteralPath (Join-Path $TestRoot 'new-parser.bin') -Algorithm SHA256).Hash.ToLowerInvariant()
$manifestPayload = @{schema=1; version='0.3.0-rc6'; artifacts=@(
    @{filename='padiem-user-helper.exe'; sha256=$script:targetSha; size_bytes=42},
    @{filename='padiem-document-parser.exe'; sha256=$script:targetParserSha; size_bytes=43})} | ConvertTo-Json -Depth 5 -Compress
[IO.File]::WriteAllText((Join-Path $TestRoot 'new-manifest.json'), $manifestPayload, [Text.UTF8Encoding]::new($false))
$script:targetManifestSha = (Get-FileHash -LiteralPath (Join-Path $TestRoot 'new-manifest.json') -Algorithm SHA256).Hash.ToLowerInvariant()
[IO.File]::WriteAllText($script:Status, (@{status='installed'; sha256=$oldSha; parser_sha256=$oldParserSha;
    release_manifest_sha256=$oldManifestSha; version='0.3.0-rc5'; device_id='fixture'; auto_update=$true} | ConvertTo-Json -Compress))
$script:Repair = $null
$script:Offered = $null
# The status OBJECT must not collide with the template's $script:Status path
# (PowerShell names are case-insensitive), so it travels under a different name.
$recordStatus = Get-Content -LiteralPath $script:Status -Raw | ConvertFrom-Json
$sid = [Security.Principal.WindowsIdentity]::GetCurrent().User
$drain = New-UpdateEvent 'Global\PadiemHelperUpdateDrainFixture' $sid
$ready = New-UpdateEvent 'Global\PadiemHelperUpdateReadyFixture' $sid -SignalByUser
$m = Get-Manifest 'fixture'
try { Invoke-PairedUpdate $m $recordStatus $sid $drain $ready; 'RESULT=ok' } catch { 'RESULT=error:' + $_.Exception.Message }
'DOWNLOADS=' + $script:downloads
'STARTS=' + $script:starts
'STOPS=' + $script:stops
'KILLED=' + $script:killed
'EXE_SHA=' + (Get-FileHash -LiteralPath $script:Exe -Algorithm SHA256).Hash.ToLowerInvariant()
'PARSER_SHA=' + (Get-FileHash -LiteralPath $script:ParserExe -Algorithm SHA256).Hash.ToLowerInvariant()
'MANIFEST_SHA=' + (Get-FileHash -LiteralPath $script:BundleManifest -Algorithm SHA256).Hash.ToLowerInvariant()
'STATUS=' + (Get-Content -LiteralPath $script:Status -Raw)
'LOG=' + ((Get-Content -LiteralPath $script:LogPath -ErrorAction SilentlyContinue) -join '|')
'''


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _run(tmp_path, case):
    work = tmp_path / "work"
    work.mkdir()
    source = tmp_path / "update.ps1"
    driver = tmp_path / "driver.ps1"
    source.write_text(sandboxed_updater(UPDATER["helper_update_script"]()), encoding="utf-8")
    driver.write_text(_DRIVER, encoding="utf-8")
    (work / "padiem-user-helper.exe").write_bytes(OLD_HELPER)
    (work / "padiem-document-parser.exe").write_bytes(OLD_PARSER)
    (work / "pc-helper-manifest.json").write_bytes(OLD_MANIFEST)
    (work / "new-helper.bin").write_bytes(NEW_HELPER)
    (work / "new-parser.bin").write_bytes(NEW_PARSER)
    done = subprocess.run(
        [shutil.which("powershell.exe"), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-File", str(driver), "-Source", str(source), "-TestRoot", str(work), "-Case", case],
        env={k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"},
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
    out = {line.split("=", 1)[0]: line.split("=", 1)[1] for line in done.stdout.splitlines() if "=" in line}
    out["_raw"] = done.stdout + done.stderr
    out["status"] = json.loads(out["STATUS"]) if out.get("STATUS") else {}
    return out


def test_a_helper_that_drains_during_the_grace_is_never_force_stopped(tmp_path):
    out = _run(tmp_path, "idle_exit")
    assert out["RESULT"] == "ok", out["_raw"]
    assert out["KILLED"] == "0" and out["STOPS"] == "0", out["_raw"]
    assert out["EXE_SHA"] == _sha(NEW_HELPER) and out["PARSER_SHA"] == _sha(NEW_PARSER), out["_raw"]
    assert out["status"]["update_result"] == "success", out["status"]
    assert out["status"]["version"] == VERSION, out["status"]


def test_a_helper_that_ignores_the_drain_is_ended_by_the_stop_request(tmp_path):
    out = _run(tmp_path, "stop_request")
    assert out["RESULT"] == "ok", out["_raw"]
    assert out["STOPS"] == "1" and int(out["KILLED"]) >= 1, out["_raw"]
    assert "step=helper result=stopped exception=none" in out["LOG"], out["LOG"]
    assert "step=helper result=idle_wait_timeout" in out["LOG"], out["LOG"]
    assert out["EXE_SHA"] == _sha(NEW_HELPER) and out["PARSER_SHA"] == _sha(NEW_PARSER), out["_raw"]
    assert out["status"]["update_result"] == "success", out["status"]


def test_a_helper_that_survives_the_stop_request_is_force_ended_when_forced(tmp_path):
    out = _run(tmp_path, "force_needed")
    assert out["RESULT"] == "ok", out["_raw"]
    assert "step=helper result=still_running exception=none" in out["LOG"], out["LOG"]
    assert int(out["KILLED"]) >= 3, out["_raw"]
    assert out["EXE_SHA"] == _sha(NEW_HELPER) and out["PARSER_SHA"] == _sha(NEW_PARSER), out["_raw"]
    assert out["status"]["update_result"] == "success", out["status"]


def test_a_helper_that_will_not_end_defers_with_the_journal_and_keeps_the_release(tmp_path):
    out = _run(tmp_path, "still_running")
    assert out["RESULT"] == "ok", out["_raw"]
    assert "step=helper result=idle_wait_timeout" in out["LOG"], out["LOG"]
    assert "step=helper result=still_running exception=none" in out["LOG"], out["LOG"]
    assert out["status"]["update_result"] == "deferred", out["status"]
    # The installed trio keeps the old release; the candidate never became the release.
    assert out["EXE_SHA"] == _sha(OLD_HELPER) and out["PARSER_SHA"] == _sha(OLD_PARSER), out["_raw"]
    assert out["status"]["sha256"] == _sha(OLD_HELPER), out["status"]

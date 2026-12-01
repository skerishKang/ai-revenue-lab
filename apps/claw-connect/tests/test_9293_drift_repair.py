"""#9293 - the updater repairs a recorded-hash drift from the official release, and -Force is an administrator key.

Real Windows PowerShell runs the real updater functions on a temporary folder; only the network, the
scheduler, the ACL calls and the helper process are replaced by fixtures. What is checked:

* a recorded hash that is not the installed file is repaired (not refused) from the offered official file,
  the old file is kept, and the log and status carry drift_repaired with the old and new hash;
* a PC with automatic updates off is only brought back to the version written in its record;
* a repair whose download does not match the published hash leaves the PC untouched;
* more than three drift repairs inside 24 hours stop and report a failure;
* -Force replaces from the same verified official file for SYSTEM/Administrators only; an ordinary user is
  refused before anything is read, and -Force never skips the hash check.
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

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell updater")

BASE = "https://downloads.padiem.net/pc-helper/"
OFF2 = "official helper 0.3.0-rc2"
OFF3 = "official helper 0.3.0-rc3"
DEV = "developer build that is not a release"
URL2 = BASE + "0.3.0-rc2/padiem-user-helper.exe"
URL3 = BASE + "0.3.0-rc3/padiem-user-helper.exe"


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


_DRIVER = r'''
param([string]$Source,[string]$TestRoot,[string]$ConfigPath)
$ErrorActionPreference = 'Stop'
. $Source -LibraryOnly
$cfg = Get-Content -LiteralPath $ConfigPath -Raw | ConvertFrom-Json
$script:Root = $TestRoot
$script:Exe = Join-Path $TestRoot 'helper.exe'
$script:Status = Join-Path $TestRoot 'status.json'
$script:Journal = Join-Path $TestRoot 'journal.json'
$script:LogPath = Join-Path $TestRoot 'updater.log'
$script:Backup = Join-Path $TestRoot 'previous.exe'
$script:Candidate = Join-Path $TestRoot 'candidate.exe'
$script:DriftLog = Join-Path $TestRoot 'drift-repairs.json'
$script:DriftBackup = Join-Path $TestRoot 'drifted.exe'
$script:Urls = New-Object System.Collections.ArrayList
$Force = [bool]$cfg.force
function Assert-Locked { param($path,[switch]$Private) }
function Get-UpdateAcl { param($path) 'acl' }
function Test-UpdateAcl { param($path,$sddl) $true }
function Set-UpdateAcl { param($path,$sddl) }
function Test-LockedLeftover { param($path) $false }
function Get-HelperTask { [PSCustomObject]@{State='Running'} }
function Get-TaskSid { param($task) 'sid' }
function New-UpdateEvent {
    param($name,$sid,[switch]$SignalByUser)
    $o = New-Object PSObject
    $o | Add-Member ScriptMethod Set { $true }
    $o | Add-Member ScriptMethod Reset { $true }
    $o | Add-Member ScriptMethod WaitOne { param($t) $true }
    $o | Add-Member ScriptMethod Dispose { }
    $o
}
function Wait-HelperIdle { param($d,$deadline) $true }
function Wait-HelperReady { param($s,$r,$d) $true }
function Disable-OriginalHelper { }
function Enable-OriginalHelper { }
function Start-OriginalHelper { }
function Stop-ScheduledTask { param($TaskName,$TaskPath) }
function Get-HelperProcesses { @() }
function Get-CimInstance { param($ClassName) [PSCustomObject]@{UserName='fixture\user'} }
function Get-AuthenticodeSignature { param($LiteralPath) [PSCustomObject]@{Status='NotSigned';SignerCertificate=$null} }
function Read-UpdatePreference { param($sid) [PSCustomObject]@{auto=[bool]$cfg.auto;manual=$null} }
function Get-Manifest { param($deviceId) $cfg.manifest }
function Get-UpdateNow { [DateTime]::Parse([string]$cfg.now,[Globalization.CultureInfo]::InvariantCulture,[Globalization.DateTimeStyles]::AdjustToUniversal) }
function Get-PrincipalKind { [string]$cfg.principal }
function Receive-UpdateFile {
    param($url,$hostName,$path,$maxBytes,$deviceId)
    [void]$script:Urls.Add($url)
    $hit = @($cfg.files.PSObject.Properties | Where-Object { $_.Name -ceq $url })
    if ($hit.Count -ne 1) { throw 'download_failed_fixture' }
    [IO.File]::WriteAllText($path, [string]$hit[0].Value)
}
try { Invoke-UpdateRun; Write-Output 'RESULT=ok' } catch { Write-Output ('RESULT=error:' + $_.Exception.Message) }
Write-Output ('URLS=' + ($script:Urls -join ','))
'''


class Box:
    def __init__(self, tmp_path):
        self.root = tmp_path
        self.source = tmp_path / "update.ps1"
        self.driver = tmp_path / "driver.ps1"
        self.source.write_text(UPDATER["helper_update_script"](), encoding="utf-8")
        self.driver.write_text(_DRIVER, encoding="utf-8")

    def prepare(self, *, exe=DEV, recorded=OFF2, version="0.3.0-rc2"):
        (self.root / "helper.exe").write_text(exe, encoding="utf-8")
        for name in ("journal.json", "previous.exe", "drifted.exe", "updater.log", "status.json.new"):
            (self.root / name).unlink(missing_ok=True)
        (self.root / "status.json").write_text(json.dumps({
            "status": "installed", "sha256": sha(recorded), "device_id": "fixture-device", "version": version}),
            encoding="utf-8")

    def run(self, *, auto=True, force=False, principal="system", now="2026-12-01T10:00:00Z",
            manifest_version="0.3.0-rc3", manifest_text=OFF3, served=None, paired=False):
        url = BASE + manifest_version + "/padiem-user-helper.exe"
        manifest = {"version": manifest_version, "sha256": sha(manifest_text), "download_url": url,
                    "min_supported_version": "0.3.0-rc1"}
        if paired:
            manifest["parser_sha256"] = "b" * 64
        files = {URL3: OFF3 if served is None else served, URL2: OFF2,
                 URL2 + ".sha256": sha(OFF2) + "  padiem-user-helper.exe\n"}
        config = self.root / "config.json"
        config.write_text(json.dumps({"auto": auto, "force": force, "principal": principal, "now": now,
                                      "manifest": manifest, "files": files}), encoding="utf-8")
        shell = shutil.which("powershell.exe")
        done = subprocess.run(
            [shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(self.driver),
             "-Source", str(self.source), "-TestRoot", str(self.root), "-ConfigPath", str(config)],
            env={k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"},
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
        out = {line.split("=", 1)[0]: line.split("=", 1)[1] for line in done.stdout.splitlines() if "=" in line}
        out["_raw"] = done.stdout + done.stderr
        return out

    def exe(self):
        return (self.root / "helper.exe").read_text(encoding="utf-8")

    def status(self):
        return json.loads((self.root / "status.json").read_text(encoding="utf-8-sig"))

    def log(self):
        path = self.root / "updater.log"
        return path.read_text(encoding="utf-8") if path.exists() else ""


@pytest.fixture()
def box(tmp_path):
    return Box(tmp_path)


def test_a_recorded_hash_that_is_not_the_installed_file_is_repaired_from_the_offered_release(box):
    box.prepare()
    out = box.run()
    assert out["RESULT"] == "ok", out["_raw"]
    assert box.exe() == OFF3
    status = box.status()
    assert status["sha256"] == sha(OFF3) and status["version"] == "0.3.0-rc3"
    assert status["update_result"] == "drift_repaired"
    assert status["drift_old_sha256"] == sha(DEV) and status["drift_new_sha256"] == sha(OFF3)
    assert (box.root / "drifted.exe").read_text(encoding="utf-8") == DEV
    assert not (box.root / "journal.json").exists() and not (box.root / "previous.exe").exists()
    line = next(item for item in box.log().splitlines() if "step=drift result=drift_repaired" in item)
    assert f"step=drift result=drift_repaired exception=none forced=false new={sha(OFF3)} old={sha(DEV)} principal=system" in line


def test_a_pc_with_automatic_updates_off_is_only_set_back_to_its_recorded_version(box):
    box.prepare()
    out = box.run(auto=False)
    assert out["RESULT"] == "ok", out["_raw"]
    assert box.exe() == OFF2
    urls = out["URLS"].split(",")
    assert URL3 not in urls and URL2 in urls and URL2 + ".sha256" in urls
    status = box.status()
    assert status["version"] == "0.3.0-rc2" and status["sha256"] == sha(OFF2)
    assert status["update_result"] == "drift_repaired" and status["drift_old_sha256"] == sha(DEV)


def test_automatic_updates_off_and_the_offered_version_is_the_recorded_one_uses_the_offer(box):
    box.prepare()
    out = box.run(auto=False, manifest_version="0.3.0-rc2", manifest_text=OFF2, served=OFF2)
    assert out["RESULT"] == "ok", out["_raw"]
    assert box.exe() == OFF2
    assert not any(url.endswith(".sha256") for url in out["URLS"].split(","))


def test_a_download_that_does_not_match_the_published_hash_leaves_the_pc_untouched(box):
    box.prepare()
    box.run(served="tampered bytes")
    assert box.exe() == DEV
    assert box.status()["sha256"] == sha(OFF2)
    assert box.status()["update_result"] == "hash_mismatch"
    assert not (box.root / "drifted.exe").exists() and not (box.root / "journal.json").exists()
    assert "drift_repaired" not in box.log()


def test_a_paired_release_is_not_repaired_by_this_path(box):
    box.prepare()
    out = box.run(paired=True)
    assert out["RESULT"] == "error:drift_repair_paired_unsupported"
    assert box.exe() == DEV and not (box.root / "journal.json").exists()


def test_the_fourth_repair_inside_24_hours_stops_and_reports_a_failure(box):
    for hour in (0, 1, 2):
        box.prepare()
        out = box.run(now=f"2026-12-01T0{hour}:30:00Z")
        assert out["RESULT"] == "ok", out["_raw"]
        assert box.status()["update_result"] == "drift_repaired"
    box.prepare()
    out = box.run(now="2026-12-01T03:30:00Z")
    assert out["RESULT"] == "error:drift_repair_limited"
    assert box.exe() == DEV
    assert box.status()["update_result"] == "drift_repair_limited"
    assert "step=drift result=drift_repair_limited" in box.log()
    assert not (box.root / "journal.json").exists()


def test_the_repair_count_is_a_24_hour_window(box):
    for hour in (0, 1, 2):
        box.prepare()
        assert box.run(now=f"2026-12-01T0{hour}:30:00Z")["RESULT"] == "ok"
    box.prepare()
    out = box.run(now="2026-12-02T03:00:00Z")
    assert out["RESULT"] == "ok", out["_raw"]
    assert box.exe() == OFF3


def test_force_by_an_administrator_replaces_with_the_verified_official_file(box):
    box.prepare(exe=OFF2, recorded=OFF2)
    out = box.run(force=True, principal="administrator")
    assert out["RESULT"] == "ok", out["_raw"]
    assert box.exe() == OFF3
    status = box.status()
    assert status["sha256"] == sha(OFF3) and status["update_result"] == "success"
    log = box.log()
    assert "step=force result=forced_run exception=none forced=true principal=administrator" in log
    assert f"step=force result=forced_replaced exception=none forced=true new={sha(OFF3)} old={sha(OFF2)} principal=administrator" in log


def test_force_by_system_on_a_drifted_pc_is_logged_as_forced_drift_repair(box):
    box.prepare()
    out = box.run(force=True, principal="system")
    assert out["RESULT"] == "ok", out["_raw"]
    assert box.exe() == OFF3
    assert f"step=drift result=drift_repaired exception=none forced=true new={sha(OFF3)} old={sha(DEV)} principal=system" in box.log()


def test_force_by_an_ordinary_user_is_refused_before_anything_is_touched(box):
    box.prepare()
    out = box.run(force=True, principal="user")
    assert out["RESULT"] == "error:force_not_permitted"
    assert out["URLS"] == ""
    assert box.exe() == DEV and box.log() == ""
    assert box.status()["sha256"] == sha(OFF2)


def test_force_does_not_skip_the_hash_check(box):
    box.prepare(exe=OFF2, recorded=OFF2)
    box.run(force=True, principal="administrator", served="tampered bytes")
    assert box.exe() == OFF2
    assert not (box.root / "journal.json").exists() and not (box.root / "drifted.exe").exists()
    assert box.status()["update_result"] == "hash_mismatch"
    assert "forced_replaced" not in box.log()


def test_force_clears_a_leftover_staging_file_that_otherwise_stops_the_run(box):
    box.prepare()
    (box.root / "status.json.new").write_text("stale", encoding="utf-8")
    out = box.run(force=False)
    assert out["RESULT"] == "error:unexpected_staging_file", out["_raw"]
    assert box.exe() == DEV                      # stopped before the executable was touched
    out = box.run(force=True, principal="administrator")
    assert out["RESULT"] == "ok", out["_raw"]
    assert box.exe() == OFF3 and not (box.root / "status.json.new").exists()


def test_a_matching_record_without_force_does_not_repair(box):
    box.prepare(exe=OFF2, recorded=OFF2)
    out = box.run(manifest_version="0.3.0-rc2", manifest_text=OFF2, served=OFF2)
    assert out["RESULT"] == "ok", out["_raw"]
    assert box.exe() == OFF2 and out["URLS"] == ""
    assert box.status()["update_result"] == "current"


_REGISTER_DRIVER = r'''
param([string]$Source,[string]$TestRoot)
$ErrorActionPreference = 'Stop'
. $Source -LibraryOnly
$script:Root = $TestRoot
$script:Exe = Join-Path $TestRoot 'helper.exe'
$script:Status = Join-Path $TestRoot 'status.json'
$script:ScriptFile = Join-Path $TestRoot 'update.ps1'
function Assert-Locked { param($path,[switch]$Private) }
function New-PrivateRoot { }
function Get-HelperTask { [PSCustomObject]@{State='Ready'} }
function Get-TaskSid { param($task) 'sid' }
function Get-ScheduledTask { param($TaskPath,$TaskName,$ErrorAction) $null }
function Get-UpdateAcl { param($path) 'acl' }
function Test-UpdateAcl { param($path,$sddl) $true }
function Get-Acl { param($LiteralPath) $o = New-Object PSObject; $o | Add-Member ScriptMethod SetAccessRuleProtection { param($a,$b) }; $o | Add-Member ScriptMethod SetOwner { param($a) }; $o }
function Set-Acl { param($LiteralPath,$AclObject) }
function New-ScheduledTaskAction { param($Execute,$Argument) $script:ActionArgument = $Argument }
function New-ScheduledTaskTrigger { param([switch]$AtStartup,[switch]$AtLogOn,[switch]$Once,$At,$RepetitionInterval) 'trigger' }
function New-ScheduledTaskPrincipal { param($UserId,$LogonType,$RunLevel) 'principal' }
function New-ScheduledTaskSettingsSet { param($MultipleInstances,[switch]$AllowStartIfOnBatteries,[switch]$DontStopIfGoingOnBatteries,$ExecutionTimeLimit) 'settings' }
function Register-ScheduledTask { param($TaskPath,$TaskName,$Action,$Trigger,$Principal,$Settings,[switch]$Force) $script:Registered = $TaskName }
function Grant-UpdateTaskRun { param($sid) }
try { Register-HelperUpdater 'registered script text'; Write-Output 'RESULT=ok' } catch { Write-Output ('RESULT=error:' + $_.Exception.Message) }
Write-Output ('REGISTERED=' + $script:Registered)
'''


def test_registration_is_not_refused_by_a_recorded_hash_that_is_not_the_installed_file(tmp_path):
    # #9293 follow-up: the server's refresh registers this script on a PC whose record has drifted. Refusing there
    # (installed_digest_mismatch) kept the repair from ever reaching that PC.
    source = tmp_path / "source.ps1"
    driver = tmp_path / "register.ps1"
    source.write_text(UPDATER["helper_update_script"](), encoding="utf-8")
    driver.write_text(_REGISTER_DRIVER, encoding="utf-8")
    (tmp_path / "helper.exe").write_text(DEV, encoding="utf-8")
    (tmp_path / "status.json").write_text(json.dumps({
        "status": "installed", "sha256": sha(OFF2), "device_id": "fixture-device", "version": "0.3.0-rc2"}),
        encoding="utf-8")
    done = subprocess.run(
        [shutil.which("powershell.exe"), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
         str(driver), "-Source", str(source), "-TestRoot", str(tmp_path)],
        env={k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"},
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    assert "RESULT=ok" in done.stdout, done.stdout + done.stderr
    assert "REGISTERED=PadiemUserHelperUpdater" in done.stdout
    assert (tmp_path / "update.ps1").read_text(encoding="utf-8") == "registered script text"

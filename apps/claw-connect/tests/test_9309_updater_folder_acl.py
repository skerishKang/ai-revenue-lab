"""#9309 - registering over an existing updater folder keeps SYSTEM able to use what is inside it.

An earlier registration applied the folder descriptor as a FileSecurity, which drops the inherit flags: the folder
kept its entries but passed none of them down, and every file that only inherited (updater.log, pending.json, the
backups) ended with an empty list, so even SYSTEM could not open them and the updater died at once without a word.
Real Windows ACLs on a temporary folder (needs an elevated session: the folder is owned by Administrators); a run
that cannot leave its log says why in the install record and by exit code.
"""
from __future__ import annotations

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

_DRIVER = r'''
param([string]$Source,[string]$TestRoot,[string]$Case)
$ErrorActionPreference = 'Stop'
. $Source -LibraryOnly
$admin = (New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) { 'SKIP=not_elevated'; exit 0 }
$script:Root = Join-Path $TestRoot 'PadiemHelperUpdater'
$script:LogPath = Join-Path $script:Root 'updater.log'
$script:Status = Join-Path $TestRoot 'helper-status.json'
$script:ScriptFile = Join-Path $script:Root 'update.ps1'
$ba = 'S-1-5-32-544'
function Apply($path,$kind,$sddl) {
    $s = New-Object ('Security.AccessControl.' + $kind)
    $s.SetSecurityDescriptorSddlForm($sddl,[Security.AccessControl.AccessControlSections]'Owner,Group,Access')
    Set-Acl -LiteralPath $path -AclObject $s
}
function Sddl($path) { (Get-Acl -LiteralPath $path).GetSecurityDescriptorSddlForm('Access') }
New-Item -ItemType Directory -Path $script:Root | Out-Null
# The descriptor an earlier registration left: SYSTEM and Administrators with the inherit flags.
Apply $script:Root 'DirectorySecurity' ('O:BAG:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)')
$names = @('updater.log','pending.json','previous.exe','drifted.exe')
foreach ($n in $names) { [IO.File]::WriteAllText((Join-Path $script:Root $n),'x') }
[IO.File]::WriteAllText($script:ScriptFile,'old script')
Apply $script:ScriptFile 'FileSecurity' 'O:BAG:BAD:P(A;;FA;;;SY)(A;;FA;;;BA)'
if ($Case -ne 'old_descriptor') {
    # The state the broken registration left: the folder without inherit flags, and files that inherit nothing.
    Apply $script:Root 'FileSecurity' 'O:BAG:BAD:P(A;;FA;;;SY)(A;;FA;;;BA)(A;;0x1200a9;;;BU)'
}
if ($Case -eq 'empty_protected_file') {
    $f = Join-Path $script:Root 'previous.exe'
    $a = Get-Acl -LiteralPath $f
    $a.SetAccessRuleProtection($true,$false)
    foreach ($r in @($a.Access)) { [void]$a.RemoveAccessRule($r) }
    Set-Acl -LiteralPath $f -AclObject $a
}
Write-Output ('BEFORE_CHILD=' + (Sddl (Join-Path $script:Root 'updater.log')))
New-PrivateRoot
Write-Output ('ROOT=' + (Sddl $script:Root))
foreach ($n in $names) { Write-Output ('CHILD_' + $n + '=' + (Sddl (Join-Path $script:Root $n))) }
Write-Output ('SCRIPT=' + (Sddl $script:ScriptFile))
function Update-SelfScript { }
function Invoke-HelperUpdate { }
Invoke-UpdateRun
Write-Output ('LOG=' + ((Get-Content -LiteralPath $script:LogPath) -join '|'))
Write-Output ('LOG_FAILED=' + $script:LogFailed)
'''

_NOTE_DRIVER = r'''
param([string]$Source,[string]$TestRoot,[string]$Case)
$ErrorActionPreference = 'Stop'
. $Source -LibraryOnly
$script:Root = $TestRoot
$script:Status = Join-Path $TestRoot 'helper-status.json'
[IO.File]::WriteAllText($script:Status, '{"status":"installed","sha256":"' + ('a' * 64) + '","device_id":"fixture"}')
function Get-UpdateAcl { param($path) 'acl' }
function Test-UpdateAcl { param($path,$sddl) $true }
function Set-UpdateAcl { param($path,$sddl) }
function Update-SelfScript { }
function Invoke-HelperUpdate { }
if ($Case -eq 'log_unwritable') {
    $script:LogPath = Join-Path $TestRoot 'updater.log'
    New-Item -ItemType Directory -Path $script:LogPath | Out-Null   # a folder where the log should be
    function Assert-Locked { param($path,[switch]$Private) }
} else {
    $script:LogPath = Join-Path $TestRoot 'updater.log'
    function Assert-Locked { param($path,[switch]$Private) throw 'unsafe_write_access' }
}
try { Invoke-UpdateRun; 'RESULT=ok' } catch { 'RESULT=error:' + $_.Exception.Message }
'LOG_FAILED=' + $script:LogFailed
'NOTE=' + ((Get-Content -LiteralPath $script:Status -Raw | ConvertFrom-Json).update_run_note)
'''


def _ps(tmp_path, driver_text, case):
    source = tmp_path / "source.ps1"
    driver = tmp_path / "driver.ps1"
    work = tmp_path / "work"
    work.mkdir()
    source.write_text(sandboxed_updater(UPDATER["helper_update_script"]()), encoding="utf-8")
    driver.write_text(driver_text, encoding="utf-8")
    done = subprocess.run(
        [shutil.which("powershell.exe"), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
         str(driver), "-Source", str(source), "-TestRoot", str(work), "-Case", case],
        env={k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"},
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
    out = {line.split("=", 1)[0]: line.split("=", 1)[1] for line in done.stdout.splitlines() if "=" in line}
    out["_raw"] = done.stdout + done.stderr
    return out


def _acl_case(tmp_path, case):
    out = _ps(tmp_path, _DRIVER, case)
    if out.get("SKIP"):
        pytest.skip("needs an elevated session (the folder is owned by Administrators)")
    assert "LOG" in out, out["_raw"]
    return out


@pytest.mark.parametrize("case", ["old_descriptor", "broken_registration", "empty_protected_file"])
def test_files_in_the_folder_keep_full_control_for_system_and_administrators(tmp_path, case):
    out = _acl_case(tmp_path, case)
    # The folder passes SYSTEM and Administrators down (container and object inherit) and Users read-only.
    root = out["ROOT"]
    assert "(A;OICI;FA;;;SY)" in root and "(A;OICI;FA;;;BA)" in root and "(A;OICI;0x1200a9;;;BU)" in root, root
    for name in ("updater.log", "pending.json", "previous.exe", "drifted.exe"):
        child = out["CHILD_" + name]
        assert "FA;;;SY)" in child and "FA;;;BA)" in child, (name, child)
        assert "BU)" in child and "0x1200a9" in child, (name, child)
    # The script file keeps its own protected list: full control for SYSTEM and Administrators (registration writes it).
    assert "FA;;;SY)" in out["SCRIPT"] and "FA;;;BA)" in out["SCRIPT"]


@pytest.mark.parametrize("case", ["old_descriptor", "broken_registration", "empty_protected_file"])
def test_the_updater_run_that_follows_leaves_its_log(tmp_path, case):
    out = _acl_case(tmp_path, case)
    assert "step=run result=started" in out["LOG"] and "step=run result=finished" in out["LOG"], out["LOG"]
    assert out["LOG_FAILED"] == "False"


def test_the_broken_registration_state_is_what_the_test_starts_from(tmp_path):
    # The files really had no list before the repair; otherwise the cases above would prove nothing.
    out = _acl_case(tmp_path, "broken_registration")
    assert out["BEFORE_CHILD"] == "D:AI"


def test_a_run_that_cannot_write_its_log_says_so_in_the_install_record(tmp_path):
    out = _ps(tmp_path, _NOTE_DRIVER, "log_unwritable")
    assert out["RESULT"] == "ok", out["_raw"]
    assert out["LOG_FAILED"] == "True" and out["NOTE"] == "log_unwritable"


def test_a_refused_folder_check_is_recorded_before_the_run_stops(tmp_path):
    out = _ps(tmp_path, _NOTE_DRIVER, "unsafe_folder")
    assert out["RESULT"] == "error:unsafe_write_access", out["_raw"]
    assert out["NOTE"] == "unsafe_write_access"


def test_an_unwritable_log_ends_the_run_with_exit_code_3():
    source = UPDATER["helper_update_script"]()
    assert "Invoke-UpdateRun; if ($script:LogFailed) { exit 3 }" in source

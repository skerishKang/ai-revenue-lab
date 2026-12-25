"""The helper's task now asks every minute. What that means for the updater, and for a PC installed before.

The updater is not changed here (its body is being changed elsewhere). Two things are shown about it as it is:

* its own steps, run with a scheduler and a helper that behave as measured (a task that is switched off starts
  nothing; one that is on starts the helper when the minute comes and none is running; a helper started while an
  update is asked for leaves at once). The updater switches the task off before it changes any file, so the minute
  never comes in the middle of that. It can come in the short stretch before, while the updater asks the server
  once more: then that run says "deferred", nothing is changed, and the next run does the update.
* the updater also starts a helper that had stopped, and switches the task on again after a replacement that was cut
  off: with the minute coming at any point of that, one helper is started and never a second one.
* what the updater needs so that a PC installed before this gets the same task (FOR_INSTALLED_PCS): tried here on
  a real task of a temporary name, made the way the earlier installer made it.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import runpy
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import real_pc_gate as gate
from install_sandbox import sandboxed_updater
from real_pc_trial import SECONDS, temporary, windows_only

REPO = Path(__file__).resolve().parents[3]
UPDATER = runpy.run_path(str(REPO / "apps/padiem-chat/app/pc_helper_update.py"))["helper_update_script"]()
OLD, NEW = b"old helper bytes", b"new helper bytes"

#: For the updater, when its body is next changed. It uses the updater's own names and one more, $script:AgentService:
#: the name of the service every install registers and every removal takes away. Call it once in a run, after
#: Get-HelperTask has taken the task for the helper's: Add-HelperComeBack returns $true when it changed the task.
FOR_INSTALLED_PCS = r'''
function Add-HelperComeBack {
    # A helper task made by an earlier installer starts the helper only at logon, and some stop it after three days.
    # Give it the trigger that asks every minute and the two settings that make that safe: a second helper is never
    # started beside a running one, and a running one is never stopped for its age. Nothing else of the task changes.
    # An earlier removal program leaves the helper's task behind. On a PC the product was removed from, the task
    # is not given the trigger: it would bring the helper back every minute for someone who removed the product.
    if (-not (Get-Service -Name $script:AgentService -ErrorAction SilentlyContinue)) { return $false }
    $task = Get-HelperTask
    $again = @($task.Triggers | Where-Object { $_.Repetition -and $_.Repetition.Interval -eq 'PT1M' })
    if ($again.Count -ne 0 -and [string]$task.Settings.MultipleInstances -eq 'IgnoreNew' -and
        [string]$task.Settings.ExecutionTimeLimit -eq 'PT0S') { return $false }
    $settings = $task.Settings
    $settings.MultipleInstances = 'IgnoreNew'
    $settings.ExecutionTimeLimit = 'PT0S'
    $triggers = @($task.Triggers)
    if ($again.Count -eq 0) {
        $triggers += New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval ([TimeSpan]::FromMinutes(1))
    }
    Set-ScheduledTask -TaskName $script:HelperTask -TaskPath $script:TaskFolder -Trigger $triggers -Settings $settings | Out-Null
    return $true
}
'''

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
$oldSha = (Get-FileHash -LiteralPath $script:Exe -Algorithm SHA256).Hash.ToLowerInvariant()
$script:targetSha = (Get-FileHash -LiteralPath (Join-Path $TestRoot 'target.bin') -Algorithm SHA256).Hash.ToLowerInvariant()
[IO.File]::WriteAllText($script:Status, (@{status='installed'; sha256=$oldSha; version='0.3.0-rc2'; device_id='fixture'; auto_update=$true} | ConvertTo-Json -Compress))
function Assert-Locked { param($path,[switch]$Private) }
function Get-UpdateAcl { param($path) 'acl' }
function Test-UpdateAcl { param($path,$sddl) $true }
function Set-UpdateAcl { param($path,$sddl) }
function Get-TaskSid($task) { [Security.Principal.WindowsIdentity]::GetCurrent().User }
function Get-CimInstance { [PSCustomObject]@{UserName='fixture'} }
function Test-LockedLeftover { param($path) $true }
function Wait-UpdateTick { }
function Wait-HelperReady { param($status,$ready,$deadline) $true }
function Get-AuthenticodeSignature { param($LiteralPath) [PSCustomObject]@{Status='NotSigned'} }

# The scheduler and the helper, as measured on real tasks. One helper runs when the update begins.
$script:on = $true; $script:helpers = 1; $script:asked = $false
$script:seen = [Collections.Generic.List[string]]::new()
function Disable-ScheduledTask { $script:on = $false; $script:seen.Add('off') }
function Enable-ScheduledTask {
    $script:on = $true; $script:seen.Add('on')
    if ($Case -like '*_as_soon_as_it_is_on') { The-Minute-Comes $false }
}
function Start-ScheduledTask {
    # The minute can come between the updater's last look and its start.
    if ($Case -like '*_between_look_and_start') { The-Minute-Comes $false }
    # IgnoreNew: a start asked for while the task's program runs starts nothing (seen on a real task in the other file).
    if ($script:helpers) { $script:seen.Add('start:ignored') } else { $script:helpers = 1; $script:seen.Add('start') }
}
function Stop-ScheduledTask { $script:helpers = 0; $script:seen.Add('stop') }
function Stop-Process { param($Id,[switch]$Force) $script:helpers = 0 }
function Get-HelperTask { [PSCustomObject]@{ State = $(if ($script:helpers) { 'Running' } else { 'Ready' }) } }
function Get-HelperProcesses { if ($script:helpers) { [PSCustomObject]@{ProcessId=4242; ExecutablePath=$script:Exe} } }
function The-Minute-Comes([bool] $StillLeaving) {
    if (-not $script:on -or $script:helpers) { $script:seen.Add('minute:nothing'); return }
    # It starts, finds the update asked for, and leaves at once. Leaving takes a moment.
    if (-not $script:asked) { $script:helpers = 1; $script:seen.Add('minute:started'); return }
    $script:helpers = [int] $StillLeaving
    $script:seen.Add('minute:started_and_left')
}
function New-UpdateEvent {
    param($name,$userSid,[switch]$SignalByUser)
    $event = [PSCustomObject]@{signaled=$false}
    # The running helper is asked to leave, and does.
    $event | Add-Member ScriptMethod Set { $this.signaled = $true; $script:asked = $true; $script:helpers = 0 }
    $event | Add-Member ScriptMethod Reset { $this.signaled = $false; $script:asked = $false }
    $event | Add-Member ScriptMethod WaitOne { param($t) $true }
    $event | Add-Member ScriptMethod Dispose { }
    return $event
}
function Get-Manifest($deviceId) {
    # Once the helper has been asked to leave, the updater asks the server once more: the task is still on then.
    if ($script:asked -and $Case -like 'before_*') { The-Minute-Comes ($Case -eq 'before_and_still_leaving') }
    [PSCustomObject]@{version='0.3.0-rc5'; sha256=$script:targetSha; min_supported_version='0.3.0-rc1';
        download_url='https://downloads.padiem.net/pc-helper/0.3.0-rc5/padiem-user-helper.exe'}
}
function Receive-UpdateFile($url,$hostName,$path,$maxBytes,$deviceId) { [IO.File]::Copy((Join-Path $TestRoot 'target.bin'), $path, $true) }
function Move-Item {
    param($LiteralPath,$Destination,[switch]$Force)
    if ($Case -eq 'during_the_change' -and $Destination -eq $script:Exe) { The-Minute-Comes $false }
    Microsoft.PowerShell.Management\Move-Item -LiteralPath $LiteralPath -Destination $Destination -Force:$Force
}
function Test-HelperUserLoggedOn($sid) { $true }
if ($Case -like 'stopped_*' -or $Case -like 'cut_off_*') { $script:helpers = 0 }
if ($Case -like 'stopped_*') { $script:targetSha = $oldSha }
if ($Case -like 'cut_off_*') {
    # A run that was cut off in the middle of a paired replacement: the task is off and the new helper is in place.
    $script:on = $false
    $script:ParserExe = Join-Path $TestRoot 'padiem-document-parser.exe'
    $script:BundleManifest = Join-Path $TestRoot 'pc-helper-manifest.json'
    $script:ParserBackup = Join-Path $TestRoot 'previous-parser.exe'
    $script:ManifestBackup = Join-Path $TestRoot 'previous-manifest.json'
    [IO.File]::Copy($script:Exe, $script:Backup)
    [IO.File]::Copy((Join-Path $TestRoot 'target.bin'), $script:Exe, $true)
    $old = Get-Content -LiteralPath $script:Status -Raw | ConvertFrom-Json
    $new = @{status='installed'; sha256=$script:targetSha; version='0.3.0-rc5'; device_id='fixture'; parser_sha256=('b' * 64); release_manifest_sha256=('c' * 64)}
    [IO.File]::WriteAllText($script:Journal, (@{paired=$true; old=$old; next=$new; acl='acl'} | ConvertTo-Json -Compress -Depth 8))
}
if ($Case -like '*_before_the_run') { The-Minute-Comes $false }
try { Invoke-UpdateRun; 'RESULT=ok' } catch { 'RESULT=error:' + $_.Exception.Message }
if ($Case -like '*_after_the_run') { The-Minute-Comes $false }
'SEEN=' + ($script:seen -join ',')
'ON=' + $script:on
'HELPERS=' + $script:helpers
'EXE_SHA=' + (Get-FileHash -LiteralPath $script:Exe -Algorithm SHA256).Hash.ToLowerInvariant()
'JOURNAL_LEFT=' + (Test-Path -LiteralPath $script:Journal)
'STATUS=' + (Get-Content -LiteralPath $script:Status -Raw)
'''


def _update(tmp_path: Path, case: str) -> dict:
    work = tmp_path / "work"
    work.mkdir()
    (tmp_path / "update.ps1").write_text(sandboxed_updater(UPDATER), encoding="utf-8")
    (tmp_path / "driver.ps1").write_text(_DRIVER, encoding="utf-8")
    (work / "padiem-user-helper.exe").write_bytes(OLD)
    (work / "target.bin").write_bytes(NEW)
    done = subprocess.run(
        [shutil.which("powershell.exe"), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
         str(tmp_path / "driver.ps1"), "-Source", str(tmp_path / "update.ps1"), "-TestRoot", str(work), "-Case", case],
        env={key: value for key, value in os.environ.items() if key.upper() != "PSMODULEPATH"},
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=SECONDS)
    out = {line.split("=", 1)[0]: line.split("=", 1)[1] for line in done.stdout.splitlines() if "=" in line}
    assert out.get("RESULT") == "ok", done.stdout + done.stderr
    out["status"] = json.loads(out["STATUS"])
    return out


@windows_only
@pytest.mark.parametrize("case", ["no_minute", "during_the_change", "before_and_already_gone"])
def test_the_update_is_done_whenever_the_minute_comes(tmp_path, case):
    out = _update(tmp_path, case)
    assert out["EXE_SHA"] == hashlib.sha256(NEW).hexdigest()
    assert out["status"]["update_result"] == "success" and out["status"]["version"] == "0.3.0-rc5"
    seen = out["SEEN"].split(",")
    # Off before the file is changed, on after it, and one start by the updater itself.
    assert seen.count("start") == 1 and seen.index("off") < seen.index("on") < seen.index("start")
    assert out["ON"] == "True" and out["HELPERS"] == "1" and out["JOURNAL_LEFT"] == "False"
    if case == "during_the_change":
        assert seen.index("off") < seen.index("minute:nothing") < seen.index("on")
    if case == "before_and_already_gone":
        assert "minute:started_and_left" in seen, seen
        assert seen.index("minute:started_and_left") < seen.index("off")


@windows_only
def test_a_helper_still_leaving_when_the_updater_looks_puts_that_run_off_and_changes_nothing(tmp_path):
    out = _update(tmp_path, "before_and_still_leaving")
    assert out["EXE_SHA"] == hashlib.sha256(OLD).hexdigest() and out["JOURNAL_LEFT"] == "False"
    assert out["status"]["update_result"] == "deferred" and out["status"]["version"] == "0.3.0-rc2"
    seen = out["SEEN"].split(",")
    assert seen.index("minute:started_and_left") < seen.index("off") < seen.index("on")
    # The task is on again, so the helper comes back at the next minute. The updater does the update on its next run.
    assert out["ON"] == "True" and "stop" not in seen


@windows_only
@pytest.mark.parametrize("before", ["stopped", "cut_off"])
@pytest.mark.parametrize("minute", ["before_the_run", "as_soon_as_it_is_on", "between_look_and_start", "after_the_run"])
def test_the_updater_and_the_minute_together_start_one_helper_not_two(tmp_path, before, minute):
    """The updater starts a helper that had stopped, and switches the task on again after a replacement that was cut
    off. Whichever comes first, it or the minute, one helper is started and the other start finds it running."""
    out = _update(tmp_path, before + "_" + minute)
    seen = out["SEEN"].split(",")
    assert out["ON"] == "True" and out["HELPERS"] == "1" and out["JOURNAL_LEFT"] == "False", seen
    assert out["EXE_SHA"] == hashlib.sha256(OLD).hexdigest()
    assert seen.count("start") + seen.count("minute:started") == 1, seen
    by_the_minute = {"stopped": ["before_the_run", "between_look_and_start"],
                     "cut_off": ["as_soon_as_it_is_on", "between_look_and_start"]}[before]
    assert ("minute:started" in seen) is (minute in by_the_minute), seen
    # The updater's own start met the minute's helper only in the last instant; otherwise it did not even ask.
    assert ("start:ignored" in seen) is (minute == "between_look_and_start"), seen
    assert "stop" not in seen and "off" not in seen
    assert out["status"]["update_result"] == ("current" if before == "stopped" else "rollback")


def test_the_helper_leaves_at_once_when_an_update_is_asked_for():
    """The other half of the two tests above, held by the helper itself (test_261225_helper_stays_up.py)."""
    service = (REPO / "apps/claw-connect/claw_connect/user_helper_service.py").read_text(encoding="utf-8")
    main = service[service.index("def _run("):]
    assert re.search(r"if\s+(?:\w+\.)?update_requested\(\)\s*:", main), "the helper no longer looks for an update when it starts"


@windows_only
def test_a_task_made_by_an_earlier_installer_is_given_the_same_shape_and_nothing_else_changes(tmp_path):
    name, exe = temporary(), Path(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "whoami.exe")
    user = os.environ.get("USERDOMAIN", ".") + "\\" + os.environ["USERNAME"]
    get_task = re.search(r"(?ms)^function Get-HelperTask\b.*?^}", UPDATER).group(0)
    script = tmp_path / "scenario.ps1"
    script.write_text(gate.gate_for(name) + "$ErrorActionPreference = 'Stop'\n" + get_task + FOR_INSTALLED_PCS + f"""
$script:HelperTask = '{name}'; $script:TaskFolder = '\\'; $script:Exe = '{exe}'
function Said {{
  $task = Get-HelperTask
  $again = @($task.Triggers | Where-Object {{ $_.Repetition -and $_.Repetition.Interval }})
  @{{ triggers = @($task.Triggers | ForEach-Object {{ $_.CimClass.CimClassName }}); every = [string] $again.Repetition.Interval;
     lasts = [string] $again.Repetition.Duration; second = [string] $task.Settings.MultipleInstances;
     limit = [string] $task.Settings.ExecutionTimeLimit; logon = [string] $task.Principal.LogonType; level = [string] $task.Principal.RunLevel;
     arguments = [string] $task.Actions[0].Arguments; folder = [string] $task.Actions[0].WorkingDirectory; on = [bool] $task.Settings.Enabled;
     battery = [bool] $task.Settings.DisallowStartIfOnBatteries }} | ConvertTo-Json -Compress
}}
try {{
  # As the install file made it until now: at logon only, and with the limit Windows gives a task that names none.
  $action = New-ScheduledTaskAction -Execute '{exe}' -Argument '--device-id "pd-test261225" --secret-file "helper.secret"' -WorkingDirectory $PSScriptRoot
  $principal = New-ScheduledTaskPrincipal -UserId '{user}' -LogonType Interactive -RunLevel Limited
  $settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
  Register-ScheduledTask -TaskName '{name}' -TaskPath '\\' -Action $action -Trigger (New-ScheduledTaskTrigger -AtLogOn -User '{user}') -Principal $principal -Settings $settings | Out-Null
  Said
  # A PC without the product's service: the product was removed, and the task is left as it is.
  $script:AgentService = '{temporary()}'
  Write-Output ('changed=' + (Add-HelperComeBack))
  Said
  # A PC that has it. The name here is a service every Windows has, and it is only looked for.
  $script:AgentService = 'EventLog'
  Write-Output ('changed=' + (Add-HelperComeBack))
  Said
  Write-Output ('changed=' + (Add-HelperComeBack))
  Said
}} finally {{
  if (Get-ScheduledTask -TaskName '{name}' -TaskPath '\\' -ErrorAction SilentlyContinue) {{ Unregister-ScheduledTask -TaskName '{name}' -TaskPath '\\' -Confirm:$false }}
}}
""", encoding="utf-8-sig")
    done = subprocess.run([shutil.which("powershell.exe"), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
                           str(script)], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=SECONDS)
    assert done.returncode == 0, done.stdout + done.stderr
    before, removed, left, first, after, second, again = done.stdout.strip().splitlines()
    before, left, after, again = json.loads(before), json.loads(left), json.loads(after), json.loads(again)
    assert before["triggers"] == ["MSFT_TaskLogonTrigger"] and before["every"] == "" and before["limit"] != "PT0S"
    assert removed == "changed=False" and left == before
    assert first == "changed=True" and second == "changed=False" and again == after
    assert after == dict(before, triggers=["MSFT_TaskLogonTrigger", "MSFT_TaskTimeTrigger"], every="PT1M", lasts="", limit="PT0S")
    assert after["second"] == "IgnoreNew" and after["logon"] == "Interactive" and after["level"] == "Limited" and after["on"] is True

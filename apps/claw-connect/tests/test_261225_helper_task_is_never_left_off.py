"""The updater switches the helper's task off before it asks the helper to leave. Wherever a run ends after that, the
task is on again: at once when the run ended or failed, and with the next run when it was cut off (the power, the time
limit of its task), also when that next run has nothing to install.

The shipped script runs whole. A first run writes down every step it takes while the task is off; then the same update is
done again for each of those steps, failing there once and being cut off there once. After a cut nothing more happens:
no finally block, no log, no file. The files are real; the scheduler and the helper behave as measured on real tasks.
"""
from __future__ import annotations

import json
import os
import runpy
import shutil
import subprocess
from pathlib import Path

import pytest

from install_sandbox import sandboxed_updater
from real_pc_trial import windows_only
from test_261225_updater_choice_result_start import HELPER, MANIFEST, NEXT, PARSER, VERSION, _hashes, _offer, _recorded, _release

REPO = Path(__file__).resolve().parents[3]
SECONDS = 240

_DRIVER = r'''
param([string]$Source,[string]$TestRoot)
$ErrorActionPreference = 'Stop'
. $Source -LibraryOnly
$plan = [IO.File]::ReadAllText((Join-Path $TestRoot 'plan.json'), [Text.Encoding]::UTF8) | ConvertFrom-Json
$sid = [Security.Principal.WindowsIdentity]::GetCurrent().User
function Assert-Locked { param($path,[switch]$Private) }
function Get-UpdateAcl { param($path) 'acl' }
function Test-UpdateAcl { param($path,$sddl) $true }
function Set-UpdateAcl { param($path,$sddl) }
function Test-LockedLeftover { param($path) $true }
function Test-LogTarget { param($path) $true }
function Get-TaskSid { param($task) $sid }
function Test-HelperUserLoggedOn { param($sid) $true }
function Get-CimInstance { [PSCustomObject]@{UserName='fixture'} }
function Get-AuthenticodeSignature { param($LiteralPath) [PSCustomObject]@{Status='NotSigned'} }
function Get-ParserVersion { param($path) @([string]$script:offer.version) }
function Update-SelfScript { }
function Wait-UpdateTick { }
function Start-Sleep { if ($script:gone) { throw 'cut_off' } }
function Wait-HelperReady { param($status,$ready,$deadline) $true }
function Read-UpdatePreference { param($sid)
    [PSCustomObject]@{auto=-not ($script:case -eq 'turned_off_meanwhile' -and $script:asked);manual=$null}
}
function Get-Manifest { param($deviceId)
    if ($script:case -eq 'withdrawn_meanwhile' -and $script:asked) { return $plan.current }
    $script:offer
}
function Receive-UpdateFile { param($url,$hostName,$path,$maxBytes,$deviceId)
    [IO.File]::Copy((Join-Path $TestRoot ('new\' + ([string]$url).Split('/')[-1])), $path)
}
# One helper runs when a run begins; it leaves when it is asked to, unless the case says that it does not.
function Get-HelperTask { [PSCustomObject]@{State=$(if ($script:helpers) { 'Running' } elseif ($script:on) { 'Ready' } else { 'Disabled' })} }
function Get-HelperProcesses { if ($script:helpers) { [PSCustomObject]@{ProcessId=4;ExecutablePath=$script:Exe} } }
function Disable-ScheduledTask { $script:on = $false; $script:off = $true }
function Enable-ScheduledTask { $script:on = $true; $script:off = $false }
function Start-ScheduledTask { if (-not $script:on) { throw 'the_task_is_off' }; $script:helpers = 1 }
function Stop-ScheduledTask { if ($script:case -ne 'will_not_end') { $script:helpers = 0 } }
function Stop-Process { if ($script:case -ne 'will_not_end') { $script:helpers = 0 } }
function New-UpdateEvent { param($name,$userSid,[switch]$SignalByUser)
    $event = New-Object PSObject
    $event | Add-Member ScriptMethod Set { if (-not $script:gone) { $script:asked = $true; if ($script:case -ne 'will_not_end') { $script:helpers = 0 } } }
    $event | Add-Member ScriptMethod Reset { }
    $event | Add-Member ScriptMethod WaitOne { param($t) $true }
    $event | Add-Member ScriptMethod Dispose { }
    $event
}
# Time goes by only while a run waits for a helper that will not end.
$script:minutes = 0
function Get-UpdateNow { if ($script:case -eq 'will_not_end') { $script:minutes += 6 }; ([DateTime]'2026-12-25').AddMinutes($script:minutes) }

# Every function of the updater, and the commands that change files, tell where the run is before they do their work.
function Tell([string]$Name) {
    if ($script:gone) { throw 'cut_off' }
    if (-not $script:off -or $script:quiet) { return }
    $script:told[$Name] = 1 + [int]$script:told[$Name]
    $step = $Name + ':' + $script:told[$Name]
    $script:steps.Add($step)
    if ($step -cne $script:at) { return }
    $script:reached = $true
    if ($script:how -eq 'cut off') { $script:gone = $true }
    throw 'stopped_here'
}
$own = [Management.Automation.Language.Parser]::ParseFile($Source, [ref]$null, [ref]$null).FindAll(
    { param($node) $node -is [Management.Automation.Language.FunctionDefinitionAst] }, $false) | ForEach-Object { $_.Name }
# What only makes a word, a name or a time has nothing to fail at, what writes the log never stops a run, and what only
# reads a file fails like the step that asked for it.
$still = @('Get-UpdateNow','Get-LogToken','Get-LogName','Get-OffMark','Get-UpdateFailureCode','Write-UpdateLog','Invoke-LogRotate',
    'Test-LogTarget','Wait-UpdateTick','Get-VersionParts','Get-HelperProcesses',
    'Compare-Version','Update-Permitted','Get-UpdateDigest','Get-UpdateAcl','Test-UpdateAcl','Assert-PairNotLink')
$inner = @{}
foreach ($name in @($own | Where-Object { $_ -notlike '*PadiemTestGate*' -and $_ -notin $still }) + @('Enable-ScheduledTask','Start-ScheduledTask')) {
    $inner[$name] = (Get-Item -LiteralPath ('Function:' + $name)).ScriptBlock
    Set-Item -LiteralPath ('Function:' + $name) -Value ([scriptblock]::Create("Tell '$name'; & `$inner['$name'] @args"))
}
foreach ($name in @('Copy-Item','Move-Item','Remove-Item')) {
    Set-Item -Path ('Function:' + $name) -Value ([scriptblock]::Create("Tell '$name'; Microsoft.PowerShell.Management\$name @args"))
}

function One-Run {
    $script:Step = 'run'; $script:HelperStarted = $false; $script:Repair = $null; $script:Offered = $null; $script:TargetSha = $null
    $script:LogFailed = $false; $script:asked = $false; $script:off = $false; $script:told = @{}
    try { Invoke-UpdateRun; return 'ok' } catch { return $_.Exception.Message }
}
$script:number = 0
function Try-Update([string]$At, [string]$How, [string]$Case) {
    $script:number++
    $script:Root = Join-Path $TestRoot ('updater-' + $script:number)
    $folder = Join-Path $TestRoot ('Padiem-' + $script:number)
    foreach ($place in @($script:Root, $folder)) { [void][IO.Directory]::CreateDirectory($place) }
    foreach ($file in [IO.Directory]::GetFiles((Join-Path $TestRoot 'installed'))) { [IO.File]::Copy($file, (Join-Path $folder ([IO.Path]::GetFileName($file)))) }
    foreach ($pair in @('LogPath=updater.log','Journal=pending.json','Candidate=candidate.exe','Backup=previous.exe','ScriptFile=update.ps1',
            'ParserCandidate=candidate-parser.exe','ManifestCandidate=candidate-manifest.json','ParserBackup=previous-parser.exe',
            'ManifestBackup=previous-manifest.json')) {
        $name, $file = $pair.Split('='); Set-Variable -Scope Script -Name $name -Value (Join-Path $script:Root $file)
    }
    $script:Exe = Join-Path $folder 'padiem-user-helper.exe'; $script:ParserExe = Join-Path $folder 'padiem-document-parser.exe'
    $script:BundleManifest = Join-Path $folder 'pc-helper-manifest.json'; $script:Status = Join-Path $folder 'helper-status.json'
    $script:at = $At; $script:how = $How; $script:case = $Case
    $script:reached = $false; $script:gone = $false; $script:quiet = $false; $script:minutes = 0
    $script:on = $true; $script:helpers = 1; $script:offer = $plan.next
    $script:steps = New-Object Collections.Generic.List[string]
    $first = One-Run
    $said = [ordered]@{at=$At;how=$How;case=$Case;reached=$script:reached;first=$first;on=$script:on;helpers=$script:helpers
        journal=[IO.File]::Exists($script:Journal);result=$script:ResultWord}
    $steps = $script:steps.ToArray()
    # The next run: the release is no longer offered, so nothing but the repair of what was left can switch the task on.
    $script:gone = $false; $script:quiet = $true; $script:case = ''; $script:offer = $plan.current
    $said.second = One-Run
    $said.on_after = $script:on; $said.helpers_after = $script:helpers; $said.mark_after = [IO.File]::Exists((Join-Path $script:Root 'helper-off'))
    'SAID=' + ($said | ConvertTo-Json -Compress) | Out-Host
    return ,$steps
}
$steps = Try-Update '' '' ''
'STEPS=' + ($steps -join ',')
foreach ($place in $steps) { foreach ($how in @('fails','cut off')) { [void](Try-Update $place $how '') } }
foreach ($case in @('will_not_end','withdrawn_meanwhile','turned_off_meanwhile')) { [void](Try-Update '' '' $case) }
'DONE'
'''


def _everything(tmp_path: Path, *, paired: bool, script: str) -> tuple[list[str], list[dict]]:
    old, new = _release(VERSION), _release(NEXT)
    for name, files in (("installed", old), ("new", new)):
        (tmp_path / name).mkdir()
        for file, data in files.items():
            if paired or file == HELPER:
                (tmp_path / name / file).write_bytes(data)
    record, offers = _recorded(VERSION, old), {"current": _offer(VERSION, _hashes(old)), "next": _offer(NEXT, _hashes(new))}
    if not paired:
        record = {key: value for key, value in record.items() if key not in ("parser_sha256", "release_manifest_sha256")}
        offers = {name: {key: value for key, value in offer.items() if "parser" not in key and "manifest" not in key}
                  for name, offer in offers.items()}
    (tmp_path / "installed" / "helper-status.json").write_text(json.dumps(record), encoding="utf-8")
    (tmp_path / "plan.json").write_text(json.dumps(offers), encoding="utf-8")
    (tmp_path / "source.ps1").write_text(sandboxed_updater(script), encoding="utf-8")
    (tmp_path / "driver.ps1").write_text(_DRIVER, encoding="utf-8")
    done = subprocess.run(
        [shutil.which("powershell.exe"), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
         str(tmp_path / "driver.ps1"), "-Source", str(tmp_path / "source.ps1"), "-TestRoot", str(tmp_path)],
        env={key: value for key, value in os.environ.items() if key.upper() != "PSMODULEPATH"},
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=SECONDS)
    lines = done.stdout.splitlines()
    assert lines and lines[-1] == "DONE", done.stdout[-3000:] + done.stderr
    steps = next(line.removeprefix("STEPS=").split(",") for line in lines if line.startswith("STEPS="))
    return steps, [json.loads(line.removeprefix("SAID=")) for line in lines if line.startswith("SAID=")]


@windows_only
@pytest.mark.parametrize("paired", [True, False], ids=["paired", "one-file"])
def test_the_task_is_on_again_wherever_a_run_ends(tmp_path, paired):
    script = runpy.run_path(str(REPO / "apps/padiem-chat/app/pc_helper_update.py"))["helper_update_script"]()
    steps, said = _everything(tmp_path, paired=paired, script=script)
    whole, stopped, cases = said[0], said[1:-3], {one["case"]: one for one in said[-3:]}
    assert (whole["first"], whole["result"], whole["on"], whole["helpers"]) == ("ok", "success", True, 1)
    # The steps are the whole stretch: waiting for the helper, asking the server and the owner once more, the change, the end.
    assert {name + ":1" for name in ("Wait-HelperIdle", "Get-Manifest", "Read-UpdatePreference", "Write-AtomicJson",
                                     "Install-PairedCandidate" if paired else "Swap-InByRename", "Enable-ScheduledTask")} <= set(steps)
    assert [(one["at"], one["how"]) for one in stopped] == [(step, how) for step in steps for how in ("fails", "cut off")]
    for one in stopped:
        assert one["reached"], one
        if one["how"] == "cut off":
            assert one["first"] == "cut_off" and one["on"] is False, one     # as the power leaves it
        elif not one["at"].startswith("Enable-"):
            assert one["on"] is True, one
        # The next run has nothing to install, and settles it: the task is on, one helper runs, nothing is left over.
        assert (one["second"], one["on_after"], one["helpers_after"], one["mark_after"]) == ("ok", True, 1, False), one
    # A run that ends without the change leaves the task on by itself.
    assert {name: one["result"] for name, one in cases.items()} == {
        "will_not_end": "deferred", "withdrawn_meanwhile": "deferred", "turned_off_meanwhile": "available"}
    assert all((one["first"], one["on"], one["helpers"], one["mark_after"]) == ("ok", True, 1, False) for one in cases.values()), cases

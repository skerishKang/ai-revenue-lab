"""No PowerShell a test starts changes a scheduled task or a service of the PC that runs it.

On 2026-12-25 a test overwrote the helper's real logon task. It had put a stand-in in place of the registering
command; the script under test then used another command of the same Windows module, Windows loaded the module,
and the module's own command replaced the stand-in. Here the same thing is done on purpose and nothing is
registered. Every name below is a temporary one: the gate is never tried with the name of a real task.

What is stopped before a test's process starts at all is in test_261225_tests_are_stopped_before_they_start.py.
"""
from __future__ import annotations

import os
import re
import runpy
import subprocess
import uuid
from pathlib import Path

import pytest

import real_pc_gate as gate
import real_pc_guard as guard
from install_sandbox import HELPER_TASK, REFUSED_EXIT, UPDATE_TASK, sandboxed_program, sandboxed_updater
from real_pc_trial import ATTEMPT, SECONDS, SHELL, gated, not_a_tests_name, shell, temporary, windows_only

REPO = Path(__file__).resolve().parents[3]
COMPILER = Path(os.environ.get("SystemRoot", r"C:\Windows"), "Microsoft.NET", "Framework64", "v4.0.30319", "csc.exe")
REFUSED = "=refused:" + gate.REFUSED


@windows_only
def test_the_module_command_that_replaces_a_stand_in_registers_nothing(tmp_path):
    """What happened on 2026-12-25, with a temporary name."""
    name = temporary()
    out = gated(tmp_path, ATTEMPT + f"""
function Register-ScheduledTask {{ 'STAND-IN' }}
Attempt 'before' {{ Register-ScheduledTask -TaskName '{name}' -Action 'none' }}
$action = New-ScheduledTaskAction -Execute 'cmd.exe' -Argument '/c exit 0'
Write-Output ('now_from=' + (Get-Item -LiteralPath 'function:Register-ScheduledTask').ModuleName)
Attempt 'after' {{ Register-ScheduledTask -TaskName '{name}' -Action $action }}
Write-Output ('registered=' + (Registered '{name}'))
""")
    assert "before=STAND-IN" in out
    assert "now_from=ScheduledTasks" in out, "Windows no longer replaces the stand-in; this test proves nothing: " + out
    assert "after" + REFUSED in out
    assert "registered=0" in out


@windows_only
def test_only_a_task_the_test_said_is_its_own_reaches_windows(tmp_path):
    mine, other = temporary(), temporary()
    out = gated(tmp_path, ATTEMPT + f"""
$action = New-ScheduledTaskAction -Execute 'cmd.exe' -Argument '/c exit 0'
try {{
  Attempt 'other' {{ Register-ScheduledTask -TaskName '{other}' -Action $action }}
  Attempt 'unnamed' {{ Register-ScheduledTask '{mine}' -Action $action }}
  Attempt 'mine' {{ (Register-ScheduledTask -TaskName '{mine}' -Action $action).TaskName }}
  Attempt 'disable' {{ (Disable-ScheduledTask -TaskName '{mine}').State }}
  Attempt 'piped' {{ (Get-ScheduledTask -TaskName '{mine}' | Enable-ScheduledTask).State }}
  Attempt 'tool' {{ schtasks.exe /Change /TN '{mine}' /DISABLE | Out-Null; $LASTEXITCODE }}
  Attempt 'tool_other' {{ schtasks.exe /Change /TN '{other}' /DISABLE }}
  Attempt 'tool_reads' {{ schtasks.exe /Query /TN '{mine}' | Out-Null; $LASTEXITCODE }}
}} finally {{
  Attempt 'remove' {{ Unregister-ScheduledTask -TaskName '{mine}' -Confirm:$false }}
}}
Write-Output ('left=' + ((Registered '{mine}') + (Registered '{other}')))
""", mine)
    assert "other" + REFUSED in out and "unnamed" + REFUSED in out
    assert "mine=" + mine in out and "disable=Disabled" in out and "piped=Ready" in out
    assert "tool=0" in out and "tool_other" + REFUSED in out and "tool_reads=0" in out
    assert "remove=\n" in out.replace("\r", "") and "left=0" in out


@windows_only
def test_a_command_text_that_says_which_task_is_its_own_reaches_windows_for_that_one():
    mine, other = temporary(), temporary()
    text = (gate.gate_line(mine) + ATTEMPT.replace("\n", " ") + "$action = New-ScheduledTaskAction -Execute 'cmd.exe'; "
            f"Attempt 'mine' {{ (Register-ScheduledTask -TaskName '{mine}' -Action $action).TaskName }}; "
            f"Attempt 'other' {{ Register-ScheduledTask -TaskName '{other}' -Action $action }}; "
            f"Attempt 'remove' {{ Unregister-ScheduledTask -TaskName '{mine}' -Confirm:$false }}; "
            f"Write-Output ('left=' + ((Registered '{mine}') + (Registered '{other}')))")
    done = subprocess.run([SHELL, "-NoProfile", "-NonInteractive", "-Command", text], capture_output=True, text=True,
                          errors="replace", timeout=SECONDS)
    assert "mine=" + mine in done.stdout and "other" + REFUSED in done.stdout and "left=0" in done.stdout, done.stdout + done.stderr


@windows_only
def test_a_name_that_is_not_temporary_cannot_be_said_to_be_a_tests_own(tmp_path):
    name = not_a_tests_name()
    with pytest.raises(gate.RealPcChangeRefused):
        gate.gate_for(name)
    out = gated(tmp_path, ATTEMPT + f"""
$global:PadiemTestGateMine = @('{name}')
$action = New-ScheduledTaskAction -Execute 'cmd.exe' -Argument '/c exit 0'
Attempt 'forced' {{ Register-ScheduledTask -TaskName '{name}' -Action $action }}
Write-Output ('registered=' + (Registered '{name}'))
""")
    assert "forced" + REFUSED in out and "registered=0" in out


@windows_only
def test_services_and_the_service_tools_are_held_the_same_way(tmp_path):
    other = temporary()
    out = gated(tmp_path, ATTEMPT + f"""
Attempt 'stop' {{ Stop-Service -Name '{other}' }}
Attempt 'unnamed' {{ Restart-Service '{other}' -Force }}
Attempt 'new' {{ New-Service -Name '{other}' -BinaryPathName 'C:\\none.exe' }}
Attempt 'sc' {{ sc.exe stop '{other}' }}
Attempt 'sc_elsewhere' {{ sc.exe \\\\localhost delete '{other}' }}
Attempt 'net' {{ net.exe stop '{other}' }}
Attempt 'net_short' {{ net stop '{other}' }}
Attempt 'net1' {{ net1 stop '{other}' }}
Attempt 'sc_reads' {{ sc.exe query '{other}' | Out-Null; 'asked' }}
Attempt 'reads' {{ @(Get-Service -Name '{other}' -ErrorAction SilentlyContinue).Count }}
function Stop-Service {{ 'STAND-IN ' + ($args -join ' ') }}
Attempt 'stand_in' {{ Stop-Service -Name '{other}' -Force }}
""")
    for what in ("stop", "unnamed", "new", "sc", "sc_elsewhere", "net", "net_short", "net1"):
        assert what + REFUSED in out, what + "\n" + out
    assert "sc_reads=asked" in out and "reads=0" in out
    assert "stand_in=STAND-IN -Name " + other + " -Force" in out


@windows_only
def test_a_tool_named_by_its_path_and_a_command_named_by_its_module_meet_the_same_gate(tmp_path):
    other = temporary()
    out = gated(tmp_path, ATTEMPT + f"""
$system = [Environment]::GetFolderPath('System')
$tool = Join-Path $system 'schtasks.exe'
Attempt 'path' {{ & $tool /Change /TN '{other}' /DISABLE }}
Attempt 'path_no_ending' {{ & (Join-Path $system 'schtasks') /Delete /TN '{other}' /F }}
Attempt 'path_service' {{ & (Join-Path $system 'sc.exe') stop '{other}' }}
Attempt 'path_reads' {{ $ErrorActionPreference = 'Continue'; & $tool /Query /TN '{other}' 2>$null | Out-Null; 'asked' }}
Attempt 'module' {{ & ('ScheduledTasks' + [char] 92 + 'Stop-ScheduledTask') -TaskName '{other}' }}
Attempt 'module_service' {{ & ('Microsoft.PowerShell.Management' + [char] 92 + 'Stop-Service') -Name '{other}' }}
function Disable-ScheduledTask {{ 'STAND-IN ' + ($args -join ' ') }}
Attempt 'module_stand_in' {{ & ('ScheduledTasks' + [char] 92 + 'Disable-ScheduledTask') -TaskName '{other}' }}
# A tool of the same name in the test's own folder is the test's stand-in, and runs as it is.
$mine = Join-Path $PSScriptRoot 'schtasks.exe'
Copy-Item -LiteralPath (Join-Path $system 'whoami.exe') -Destination $mine
Attempt 'own_tool' {{ $ErrorActionPreference = 'Continue'; & $mine /End /TN '{other}' 2>$null | Out-Null; 'ran ' + $LASTEXITCODE }}
Write-Output ('registered=' + (Registered '{other}'))
""")
    for what in ("path", "path_no_ending", "path_service", "module", "module_service"):
        assert what + REFUSED in out, what + "\n" + out
    assert "path_reads=asked" in out
    assert "module_stand_in=STAND-IN -TaskName " + other in out
    assert "own_tool=ran 1" in out and "registered=0" in out


@windows_only
def test_the_gate_cannot_be_taken_away_and_a_stand_in_keeps_its_callers_variables(tmp_path):
    other = temporary()
    out = gated(tmp_path, ATTEMPT + f"""
Attempt 'remove' {{ Remove-Item -LiteralPath 'alias:Register-ScheduledTask' -Force }}
Attempt 'replace' {{ Set-Alias -Name 'Stop-ScheduledTask' -Value 'Write-Output' -Scope Global -Force }}
Attempt 'still' {{ Stop-ScheduledTask -TaskName '{other}' }}
$seen = [Collections.Generic.List[string]]::new()
function Start-ScheduledTask {{ param([string] $TaskName, [string] $TaskPath, [switch] $AsJob) $seen.Add($TaskName + '|' + $TaskPath + '|' + $AsJob) }}
Start-ScheduledTask -TaskPath '\\x\\' -TaskName '{other}' -AsJob:$false
Start-ScheduledTask -TaskName '{other}' -AsJob
Write-Output ('seen=' + ($seen -join ';'))
""")
    assert "remove=refused:" in out and "replace=refused:" in out
    assert "still" + REFUSED in out
    assert "seen=" + other + "|\\x\\|False;" + other + "||True" in out


@windows_only
def test_the_updater_given_to_tests_knows_only_stand_in_tasks_and_cannot_change_them(tmp_path):
    text = sandboxed_updater(runpy.run_path(str(REPO / "apps/padiem-chat/app/pc_helper_update.py"))["helper_update_script"]())
    assert guard.named_real(text) == [] and gate.MARK in text
    assert "'" + HELPER_TASK + "'" in text and "'" + UPDATE_TASK + "'" in text
    assert "Global\\PadiemHelperUpdate" not in text
    (tmp_path / "update.ps1").write_text(text, encoding="utf-8")
    driver = tmp_path / "driver.ps1"
    driver.write_text(ATTEMPT + r"""
. (Join-Path $PSScriptRoot 'update.ps1') -LibraryOnly
$script:Root = $PSScriptRoot
$script:LogPath = Join-Path $PSScriptRoot 'updater.log'
Attempt 'disable' { Disable-OriginalHelper }
Attempt 'stop' { Stop-ScheduledTask -TaskName $script:HelperTask -TaskPath $script:TaskFolder }
Attempt 'remove' { Unregister-ScheduledTask -TaskPath $script:TaskFolder -TaskName $script:UpdateTask -Confirm:$false }
Write-Output ('tasks=' + $script:HelperTask + ',' + $script:UpdateTask)
""", encoding="utf-8")
    done = shell(driver)
    assert done.returncode == 0, done.stdout + done.stderr
    for what in ("disable", "stop", "remove"):
        assert what + REFUSED in done.stdout, done.stdout
    assert "tasks=" + HELPER_TASK + "," + UPDATE_TASK in done.stdout


HARNESS = """using System;
namespace Padiem.Connect
{
    static class GuardHarness
    {
        static int Main(string[] args)
        {
            Console.WriteLine("STOPPED=" + PadiemPcConnect.StopUserHelper(args[0], args[1]));
            return 0;
        }
    }
}
"""


@windows_only
def test_the_program_given_to_tests_starts_the_task_tool_only_for_a_tests_own_task(tmp_path):
    if not COMPILER.is_file():
        pytest.skip("the .NET Framework compiler the build uses is not on this machine")
    work = tmp_path / "program"
    work.mkdir()
    source = (REPO / "scripts/pc_pairing/connect-exe/PadiemPcConnect.cs").read_text(encoding="utf-8-sig")
    (work / "PadiemPcConnect.cs").write_text(sandboxed_program(source), encoding="utf-8")
    (work / "GuardHarness.cs").write_text(HARNESS, encoding="utf-8")
    built = subprocess.run([
        str(COMPILER), "/nologo", "/noconfig", "/target:exe", "/platform:anycpu", "/codepage:65001", "/reference:System.dll",
        "/reference:System.Management.dll", "/main:Padiem.Connect.GuardHarness", "/out:harness.exe", "PadiemPcConnect.cs",
        "GuardHarness.cs"], cwd=work, capture_output=True, text=True, errors="replace", timeout=SECONDS)
    assert built.returncode == 0, built.stdout + built.stderr
    no_such_program = str(tmp_path / ("no-such-helper-" + uuid.uuid4().hex + ".exe"))

    def stop(task: str) -> subprocess.CompletedProcess:
        return subprocess.run([str(work / "harness.exe"), no_such_program, task], capture_output=True, text=True,
                              errors="replace", timeout=SECONDS)

    refused = stop("\\PadiemGuardTrial\\" + not_a_tests_name())
    assert refused.returncode == REFUSED_EXIT and "SANDBOX=" + gate.REFUSED in refused.stdout, refused.stdout + refused.stderr
    assert "STOPPED=" not in refused.stdout
    own = stop("\\PadiemGuardTrial\\" + temporary())
    assert own.returncode == 0 and "STOPPED=True" in own.stdout, own.stdout + own.stderr


def test_every_folder_of_tests_that_starts_programs_looks_at_them_first():
    text = (REPO / "apps/claw-connect/tests/conftest.py").read_text(encoding="utf-8")
    assert "import real_pc_guard" in text and "real_pc_guard.install()" in text
    # The other folders load the same files by their path, so that their tests import nothing of this app.
    for folder in ("apps/padiem-chat/tests", "apps/padiem-mesh-queue", "apps/korean-ai-code-agent/tests"):
        text = (REPO / folder / "conftest.py").read_text(encoding="utf-8")
        assert '_load_real_pc_guard(' in text and '.modules["real_pc_guard"].install()' in text, folder
        assert '"apps" / "claw-connect" / "tests" / "_support"' in text, folder
    assert (REPO / "apps/claw-connect/tests/_support/real_pc_guard.py").is_file()
    assert getattr(subprocess.Popen, "padiem_looked_at_first", False)


def test_the_names_the_guard_refuses_are_the_ones_the_product_uses():
    program = (REPO / "scripts/pc_pairing/connect-exe/PadiemPcConnect.cs").read_text(encoding="utf-8-sig")
    updater = (REPO / "apps/padiem-chat/app/pc_helper_update.py").read_text(encoding="utf-8")
    watcher = (REPO / "apps/korean-ai-code-agent/src/kagent/pc_self_heal_task.py").read_text(encoding="utf-8")
    used = (re.search(r'const string UserHelperTaskName = "([^"]+)"', program).group(1),
            re.search(r"\$script:UpdateTask = '([^']+)'", updater).group(1),
            re.search(r'^TASK_NAME = "([^"]+)"', watcher, re.M).group(1))
    assert guard.REAL_TASKS == used
    assert guard.REAL_SERVICES == (re.search(r'const string AgentServiceName = "([^"]+)"', program).group(1),)
    for name in guard.REAL_TASKS + guard.REAL_SERVICES:
        assert not gate.TEST_NAME.fullmatch(name)
    assert gate.TEST_NAME.fullmatch(HELPER_TASK) and gate.TEST_NAME.fullmatch(UPDATE_TASK)
    assert {place.name for place in guard.REAL_PLACES} == {"Padiem", "PadiemHelperUpdater"}
    assert re.search(r"Join-Path \$script:ProgramData 'PadiemHelperUpdater'", updater)

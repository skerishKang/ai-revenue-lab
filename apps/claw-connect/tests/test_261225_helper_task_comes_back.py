"""Windows brings a helper that ended back within a minute: never in the middle of an install or an update, and not
at all once the product was removed.

Measured on Windows 10 with tasks of a test's own name before any of this was written: a program that ended with
code 2 was not started again by the task's "restart on failure" setting (one run in three minutes), and was by a
trigger that repeats every minute (about 58 seconds later). While it runs, the same trigger starts nothing more
(IgnoreNew), and a task that is switched off starts nothing at all. So the setting is not used, and the trigger is.

Every task below is a real one with a temporary name, made behind the gate (_support/real_pc_gate.py) by the
installers' own text, and removed again. The program they start is a stand-in in the test's own folder that shows
no window: given the helper's own arguments it ends at once with code 2, and told to stay it stays.
"""
from __future__ import annotations

import json
import os
import re
import runpy
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

import real_pc_gate as gate
from claw_connect import user_helper_registration as registration
from install_sandbox import sandboxed_block, sandboxed_program
from real_pc_trial import SECONDS, shell, temporary, windows_only

REPO = Path(__file__).resolve().parents[3]
for _path in (str(REPO / "apps" / "padiem-chat"), str(REPO / "packages" / "padiem-ai-core")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from app.pc_pairing_agent_install import render_user_helper_install_block  # noqa: E402

COMPILER = Path(os.environ.get("SystemRoot", r"C:\Windows"), "Microsoft.NET", "Framework64", "v4.0.30319", "csc.exe")
PROGRAM_SOURCE = REPO / "scripts" / "pc_pairing" / "connect-exe" / "PadiemPcConnect.cs"
WRAPPER = REPO / "scripts" / "pc_pairing" / "install-padiem-pc.ps1"
BLOCK_START = "# ---- the user-session helper the one-click install also provisions ----\n"
BLOCK_END = "\nfunction Format-PadiemCode {"
_UPDATER = runpy.run_path(str(REPO / "apps/padiem-chat/app/pc_helper_update.py"))
UPDATER = _UPDATER["helper_update_script"]()
#: The same statements as they are written, indented: a function with blocks inside can be taken out of it whole.
UPDATER_SOURCE = _UPDATER["_compose_paired_updater"]()
#: The one period this is about, and how long a real wait for it may take before the test gives up.
PERIOD_SECONDS = 60
WAIT_SECONDS = PERIOD_SECONDS + 30
#: How far behind the clock of the task whose minute comes first is, and how long after a minute it is still looked for.
EARLIER, MARGIN_SECONDS = 45, 10


def _one(script: str, name: str) -> str:
    """One function of a script, as it stands there."""
    return re.search(r"(?ms)^function " + re.escape(name) + r"\b.*?^}", script).group(0)


def _wrapper_block() -> str:
    text = WRAPPER.read_text(encoding="utf-8-sig")
    return text[text.index(BLOCK_START):text.index(BLOCK_END)]


#: The helper block of the install file, and the one the server writes into its install command.
BLOCKS = {"file": lambda: sandboxed_block(_wrapper_block()), "server": lambda: sandboxed_block(render_user_helper_install_block())}

HARNESS = """using System;
using System.IO;
using System.Text;
namespace Padiem.Connect
{
    static class ComeBackHarness
    {
        static int Main(string[] args)
        {
            if (args[0] == "XML")
            {
                File.WriteAllText(args[1], PadiemPcConnect.UserHelperTaskXml(args[2], args[3], "pd-test261225", args[4]), Encoding.Unicode);
            }
            if (args[0] == "STOP") { Console.WriteLine("STOPPED=" + PadiemPcConnect.StopUserHelper(args[1], args[2])); }
            if (args[0] == "REMOVE") { PadiemPcConnect.RemoveUserHelper(args[1], args[2], args[3]); Console.WriteLine("REMOVED"); }
            return 0;
        }
    }
}
"""
SAY = r"""
function Said([string] $Name, [string] $Exe) {
  # What Windows holds for the task, and whether the updater takes it for the helper's task.
  $script:HelperTask = $Name; $script:TaskFolder = '\'; $script:Exe = $Exe
  $task = Get-HelperTask
  $again = @($task.Triggers | Where-Object { $_.Repetition -and $_.Repetition.Interval })
  @{ triggers = @($task.Triggers | ForEach-Object { $_.CimClass.CimClassName }); every = [string] $again[0].Repetition.Interval;
     lasts = [string] $again[0].Repetition.Duration; again = $again.Count; second = [string] $task.Settings.MultipleInstances;
     limit = [string] $task.Settings.ExecutionTimeLimit; logon = [string] $task.Principal.LogonType;
     level = [string] $task.Principal.RunLevel; battery = [bool] $task.Settings.DisallowStartIfOnBatteries;
     on = [bool] $task.Settings.Enabled } | ConvertTo-Json -Compress
}
function Remove-Own([string] $Name) {
  if (Get-ScheduledTask -TaskName $Name -TaskPath '\' -ErrorAction SilentlyContinue) {
    Stop-ScheduledTask -TaskName $Name -TaskPath '\' -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $Name -TaskPath '\' -Confirm:$false
  }
}
"""
WANTED = {"triggers": ["MSFT_TaskLogonTrigger", "MSFT_TaskTimeTrigger"], "every": "PT1M", "lasts": "", "again": 1,
          "second": "IgnoreNew", "limit": "PT0S", "logon": "Interactive", "level": "Limited", "battery": False, "on": True}


def _user() -> str:
    return os.environ.get("USERDOMAIN", ".") + "\\" + os.environ["USERNAME"]


STAND_IN = """using System;
using System.Threading;
static class StandIn
{
    static int Main(string[] args)
    {
        if (args.Length > 0 && args[0] == "stay") { Thread.Sleep(TimeSpan.FromMinutes(10)); return 0; }
        return 2;
    }
}
"""


def _compiled(work: Path, sources: dict[str, str], *options: str) -> Path:
    work.mkdir()
    for name, text in sources.items():
        (work / name).write_text(text, encoding="utf-8")
    built = subprocess.run([str(COMPILER), "/nologo", "/noconfig", "/platform:anycpu", "/codepage:65001", "/reference:System.dll",
                            "/reference:System.Management.dll", *options, "/out:built.exe", *sources], cwd=work,
                           capture_output=True, text=True, errors="replace", timeout=SECONDS)
    assert built.returncode == 0, built.stdout + built.stderr
    return work / "built.exe"


def _stand_ins(folder: Path):
    """Makes copies of the stand-in, each under a name nothing else on the PC has."""
    built = _compiled(folder / "build", {"StandIn.cs": STAND_IN}, "/target:winexe")

    def copy() -> Path:
        path = folder / ("padiem-test-helper-" + uuid.uuid4().hex + ".exe")
        shutil.copyfile(built, path)
        return path
    return copy


@pytest.fixture(scope="module")
def stand_in(tmp_path_factory):
    if sys.platform != "win32" or not COMPILER.is_file():
        pytest.skip("the .NET Framework compiler the build uses is not on this machine")
    return _stand_ins(tmp_path_factory.mktemp("stand-in"))


def _scenario(tmp_path: Path, body: str, *mine: str) -> list[str]:
    """The command that runs a scenario behind the gate, with the updater's own functions for the helper's task."""
    script = tmp_path / ("scenario-" + uuid.uuid4().hex + ".ps1")
    script.write_text(gate.gate_for(*mine) + "$ErrorActionPreference = 'Stop'\n" + _one(UPDATER, "Get-HelperTask") + "\n"
                      + "$script:Root = $PSScriptRoot\n" + "\n".join(_one(UPDATER_SOURCE, name) for name in (
                          "Get-OffMark", "Disable-OriginalHelper", "Enable-OriginalHelper")) + "\n" + SAY + body,
                      encoding="utf-8-sig")
    return [shutil.which("powershell.exe"), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script)]


def _behind_the_gate(tmp_path: Path, body: str, *mine: str) -> list[str]:
    done = subprocess.run(_scenario(tmp_path, body, *mine), capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=SECONDS)
    assert done.returncode == 0, done.stdout + done.stderr
    return done.stdout.strip().splitlines()


def _registers_as_the_block_does(lane: str, name: str, exe: Path) -> str:
    return (_one(BLOCKS[lane](), "Register-PadiemUserHelperTask") + f"""
$PadiemUserHelperTaskName = '{name}'; $PadiemUserHelperTaskFolder = '\\'; $PadiemUserHelperStateDir = $PSScriptRoot
[void](Register-PadiemUserHelperTask -HelperExe '{exe}' -SecretPath (Join-Path $PSScriptRoot 'helper.secret') -DeviceId 'pd-test261225' -ConsoleUser '{_user()}')
""")


@pytest.fixture(scope="module")
def harness(tmp_path_factory) -> Path:
    if sys.platform != "win32" or not COMPILER.is_file():
        pytest.skip("the .NET Framework compiler the build uses is not on this machine")
    return _compiled(tmp_path_factory.mktemp("comeback") / "program", {
        "PadiemPcConnect.cs": sandboxed_program(PROGRAM_SOURCE.read_text(encoding="utf-8-sig")),
        "ComeBackHarness.cs": HARNESS}, "/target:exe", "/main:Padiem.Connect.ComeBackHarness")


def _program(harness: Path, *arguments) -> subprocess.CompletedProcess:
    return subprocess.run([str(harness), *[str(argument) for argument in arguments]], capture_output=True, text=True,
                          errors="replace", timeout=SECONDS)


# ---- what each installer registers ---------------------------------------------------------------------------------

@windows_only
@pytest.mark.parametrize("lane", sorted(BLOCKS))
def test_the_install_files_task_asks_every_minute_and_the_updater_takes_it_for_the_helpers(tmp_path, lane, stand_in):
    name, exe = temporary(), stand_in()
    said = _behind_the_gate(tmp_path, "try {\n" + _registers_as_the_block_does(lane, name, exe)
                            + f"Said '{name}' '{exe}'\n}} finally {{ Remove-Own '{name}' }}\n", name)
    assert json.loads(said[-1]) == WANTED


@windows_only
def test_the_connectors_own_registration_makes_the_same_task(tmp_path, stand_in):
    name, exe = temporary(), stand_in()
    launch = registration.build_launch(python_executable=str(exe), device_id="pd-test261225",
                                       secret_file=str(tmp_path / "helper.secret"), working_directory=str(tmp_path))
    definition = dict(registration.task_definition(launch=launch, user=_user()), TaskName=name, TaskPath="\\")
    said = _behind_the_gate(tmp_path, "try {\n" + registration.register_script(definition) + f"\nSaid '{name}' '{exe}'\n}}"
                            + f" finally {{ Remove-Own '{name}' }}\n", name)
    assert json.loads(said[-1]) == WANTED
    assert registration.task_definition(launch=launch, user=_user())["Trigger"]["AskAgain"] == "PT1M"


@windows_only
def test_the_double_click_programs_task_is_the_same(tmp_path, harness, stand_in):
    name, exe = temporary(), stand_in()
    made = _program(harness, "XML", tmp_path / "task.xml", exe, tmp_path / "helper.secret", _user())
    assert made.returncode == 0, made.stdout + made.stderr
    said = _behind_the_gate(tmp_path, f"""
try {{
  $ErrorActionPreference = 'Continue'
  $made = (schtasks.exe /Create /TN '{name}' /XML (Join-Path $PSScriptRoot 'task.xml') /F 2>&1 | Out-String)
  if ($LASTEXITCODE -ne 0) {{ throw ('Windows did not take the task: ' + $made) }}
  $ErrorActionPreference = 'Stop'
  Said '{name}' '{exe}'
}} finally {{ Remove-Own '{name}' }}
""", name)
    assert json.loads(said[-1]) == WANTED


# ---- an install ends the helper with the task switched off ------------------------------------------------------------

@windows_only
@pytest.mark.parametrize("lane", sorted(BLOCKS))
@pytest.mark.parametrize("ends", [True, False], ids=["ends", "goes-on"])
def test_an_install_switches_the_task_off_before_it_ends_the_helper(tmp_path, lane, ends):
    block, name = BLOCKS[lane](), temporary()
    script = tmp_path / "scenario.ps1"
    # Stand-ins all through: the gate hands each call to them, and would refuse the real command for this name.
    script.write_text(gate.GATE + "$ErrorActionPreference = 'Stop'\n" + f"""
$PadiemUserHelperTaskName = '{name}'; $PadiemUserHelperTaskFolder = '\\'
$script:state = 'Running'
function Disable-ScheduledTask {{ 'off' | Out-Host }}
function Enable-ScheduledTask {{ 'on' | Out-Host }}
function Stop-ScheduledTask {{ 'stop' | Out-Host; if ({"$true" if ends else "$false"}) {{ $script:state = 'Disabled' }} }}
function Get-ScheduledTask {{ [PSCustomObject]@{{ State = $script:state }} }}
function Get-Process {{ }}
function Start-Sleep {{ }}
""" + _one(block, "Set-PadiemUserHelperTaskEnabled") + "\n" + _one(block, "Stop-PadiemUserHelper")
                      + "\n'result=' + (Stop-PadiemUserHelper -HelperExe (Join-Path $PSScriptRoot 'padiem-test-none.exe'))\n",
                      encoding="utf-8-sig")
    done = shell(script)
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.split() == (["off", "stop", "result=True"] if ends else ["off", "stop", "on", "result=False"])
    # The task is switched on again when the folder is good and only the new task could not be made.
    install = _one(block, "Install-PadiemUserHelper")
    failed = install.index("if (-not (Register-PadiemUserHelperTask ")
    assert (failed < install.index("Set-PadiemUserHelperTaskEnabled -Enabled $true", failed)
            < install.index('$status.reason = "task_registration_failed"', failed))


def test_the_connectors_stop_switches_the_task_off_first_and_on_again_when_nothing_ended():
    script = registration.stop_script()
    assert (script.index("Disable-ScheduledTask") < script.index("Stop-ScheduledTask")
            < script.index("Enable-ScheduledTask") < script.index("exit 3"))
    assert "Enable-ScheduledTask" in registration.enable_script() and registration.TASK_NAME in registration.enable_script()




@windows_only
def test_the_program_switches_the_task_off_when_it_ends_the_helper(tmp_path, harness, stand_in):
    name, exe = temporary(), stand_in()
    said = _behind_the_gate(tmp_path, RUNNING + f"""
try {{
{_own_task(name, exe, "stay")}
  Start-ScheduledTask -TaskName '{name}' -TaskPath '\\'
  if (-not (Wait-Running '{exe}')) {{ Write-Output 'never_started'; return }}
  $ErrorActionPreference = 'Continue'
  Write-Output ((& '{harness}' STOP '{exe}' '\\{name}' | Out-String).Trim())
  Write-Output ('running=' + (Running '{exe}'))
  Write-Output ('state=' + (Get-ScheduledTask -TaskName '{name}' -TaskPath '\\').State)
}} finally {{ Remove-Own '{name}'; Get-Process -Name ([IO.Path]::GetFileNameWithoutExtension('{exe}')) -ErrorAction SilentlyContinue | Stop-Process -Force }}
""", name)
    if said[-1] == "never_started":
        pytest.skip("this machine does not start a task in the signed-in user's own session")
    assert said == ["STOPPED=True", "running=0", "state=Disabled"]


@windows_only
def test_removing_the_product_ends_the_helper_and_takes_its_task_and_the_updaters_away(tmp_path, harness, stand_in):
    """A member who removes the product: nothing is left that could start the helper again."""
    helper, updater, exe, idle = temporary(), temporary(), stand_in(), stand_in()
    said = _behind_the_gate(tmp_path, RUNNING + f"""
function Registered([string] $Name) {{ @(Get-ScheduledTask -TaskName $Name -ErrorAction SilentlyContinue).Count }}
try {{
{_own_task(helper, exe, "stay")}
{_own_task(updater, idle, "stay")}
  Disable-ScheduledTask -TaskName '{updater}' -TaskPath '\\' | Out-Null
  Start-ScheduledTask -TaskName '{helper}' -TaskPath '\\'
  if (-not (Wait-Running '{exe}')) {{ Write-Output 'never_started'; return }}
  $ErrorActionPreference = 'Continue'
  Write-Output ((& '{harness}' REMOVE '{exe}' '\\{helper}' '\\{updater}' | Out-String).Trim())
  Write-Output ('running=' + (Running '{exe}'))
  Write-Output ('tasks=' + ((Registered '{helper}') + (Registered '{updater}')))
}} finally {{
  Remove-Own '{helper}'; Remove-Own '{updater}'
  Get-Process -Name ([IO.Path]::GetFileNameWithoutExtension('{exe}')) -ErrorAction SilentlyContinue | Stop-Process -Force
}}
""", helper, updater)
    if said[-1] == "never_started":
        pytest.skip("this machine does not start a task in the signed-in user's own session")
    assert said == ["REMOVED", "running=0", "tasks=0"]
    source = PROGRAM_SOURCE.read_text(encoding="utf-8-sig")
    removal = source[source.index("static int Uninstall()"):source.index("static void DeleteUninstallRegistration()")]
    assert "RemoveUserHelper(UserHelperPath(), UserHelperTaskFolder + UserHelperTaskName," in removal
    assert removal.index("RemoveUserHelper(") < removal.index('RunQuiet(agent, "-fulluninstall")')


def test_the_restart_setting_that_does_not_work_is_not_used():
    """Measured: Windows does not start a program again because it ended with an error. Nothing here relies on it."""
    for text in (_wrapper_block(), render_user_helper_install_block(), PROGRAM_SOURCE.read_text(encoding="utf-8-sig"),
                 registration.register_script(registration.task_definition(
                     launch=registration.build_launch(python_executable="python.exe", device_id="pd-test261225",
                                                      secret_file="helper.secret", working_directory="."), user="PC\\user"))):
        assert "RestartCount" not in text and "RestartOnFailure" not in text and "RestartInterval" not in text


# ---- it comes back, not while the updater has it switched off, and never a second one ----------------------------------

def _own_task(name: str, exe: Path, arguments: str) -> str:
    """A task of the test's own that asks every minute, as the helper's does, for a program that goes on running."""
    return f"""
$action = New-ScheduledTaskAction -Execute '{exe}' -Argument '{arguments}'
$again = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval ([TimeSpan]::FromMinutes(1))
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero)
Register-ScheduledTask -TaskName '{name}' -TaskPath '\\' -Action $action -Trigger $again -Settings $settings -Force | Out-Null
"""


RUNNING = r"""
function Running([string] $Exe) {
  @(Get-CimInstance Win32_Process -Filter ("Name='" + [IO.Path]::GetFileName($Exe) + "'") | Where-Object { $_.ExecutablePath -eq $Exe }).Count
}
function Wait-Running([string] $Exe) {
  $until = (Get-Date).AddSeconds(30)
  do { if ((Running $Exe) -gt 0) { return $true }; Start-Sleep -Milliseconds 250 } while ((Get-Date) -lt $until)
  return $false
}
"""


def _updater_starts(exe: Path) -> str:
    """How the updater starts a helper that had stopped, as it stands in the updater, looking for the stand-in's file."""
    functions = [_one(UPDATER_SOURCE, name) for name in ("Get-HelperProcesses", "Start-OriginalHelper", "Start-StoppedHelper",
                                                         "Add-HelperComeBack")]
    return "\n".join(functions).replace("padiem-user-helper.exe", exe.name) + r"""
function Write-UpdateLog($step, $code) { Write-Output ('log=' + $step + ':' + $code) | Out-Host }
function Get-UpdateFailureCode($failure) { 'unexpected' }
function Test-HelperUserLoggedOn($sid) { $true }
function Get-TaskSid($task) { 'sid' }
function Read-UpdateStatus { }
$script:Journal = Join-Path $PSScriptRoot 'no-transaction.json'
"""


class TheMinute:
    """The one real minute, begun when the test session begins (conftest.py) and read by the test below.

    Nearly all of it is waiting, so it goes by while the other tests run instead of after them. A session that ends
    before the test asks for it tells the scenario to stop, and waits until it has removed its tasks.
    """

    def __init__(self, folder: Path):
        copy = _stand_ins(folder)
        self.stop = folder / "stop"
        body, names = _minute_scenario(self.stop, copy(), copy(), copy())
        self.running = subprocess.Popen(_scenario(folder, body, *names), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                        text=True, encoding="utf-8", errors="replace")

    def said(self) -> list[str]:
        out, _ = self.running.communicate(timeout=4 * WAIT_SECONDS + SECONDS)
        assert self.running.returncode == 0, out
        return out.strip().splitlines()

    def close(self) -> None:
        if self.running.poll() is None:
            self.stop.touch()
            self.running.communicate(timeout=SECONDS)


def _earlier_task(name: str, exe: Path, arguments: str) -> str:
    """The helper's task as an earlier installer made it (at logon only), with its helper just started; then the updater's
    own step gives it the minute. The service it looks for is one every Windows has, and it is only looked for."""
    return f"""
$action = New-ScheduledTaskAction -Execute '{exe}' -Argument '{arguments}'
$principal = New-ScheduledTaskPrincipal -UserId '{_user()}' -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName '{name}' -TaskPath '\\' -Action $action -Trigger (New-ScheduledTaskTrigger -AtLogOn -User '{_user()}') -Principal $principal -Settings $settings | Out-Null
Start-ScheduledTask -TaskName '{name}' -TaskPath '\\'
$earlierSeen = Wait-Start '{name}' $null ((Now) + 30)
As-Updater '{name}' '{exe}'
$script:AgentService = 'EventLog'
Write-Output ('given_the_minute=' + (Add-HelperComeBack))
$earlierMinute = (Now) + {PERIOD_SECONDS}
"""


def _minute_scenario(stop: Path, ends: Path, stays: Path, earlier: Path) -> tuple[str, tuple[str, ...]]:
    """Five real tasks. The first is as the install file makes it: its helper ends with an error and is started again.
    The second is made the same way, by a clock that is {EARLIER} seconds behind, so its minute comes early in the wait:
    the updater has it switched off then, as before it changes the files, and nothing starts; switched on again, its
    next minute brings the helper back. The third is started by the updater, which starts a helper that had stopped,
    and goes on running: neither the updater looking again, nor a start that was already on its way when the helper
    came, nor the minute makes a second one beside it. The last two are as an earlier installer made them, and the
    updater gives them the minute: the helper that had ended is started again, and the one that runs goes on alone.
    """
    back, off, one, old, busy = (temporary() for _ in range(5))
    return (RUNNING + _updater_starts(stays) + f"""
# Counted on a clock of this script's own: the times the scheduler writes down are not always the PC's.
$watch = [Diagnostics.Stopwatch]::StartNew()
function Now {{ if (Test-Path -LiteralPath '{stop}') {{ throw 'the tests ended first' }}; $watch.Elapsed.TotalSeconds }}
$script:Behind = 0
function Get-Date {{ (Microsoft.PowerShell.Utility\\Get-Date).AddSeconds(-$script:Behind) }}
function Start-Seen([string] $Name) {{
  $info = Get-ScheduledTaskInfo -TaskName $Name -TaskPath '\\'
  if ($info.LastRunTime.Year -gt 2000) {{ return $info.LastRunTime }}
}}
function Wait-Start([string] $Name, $Known, [double] $Until) {{
  do {{ $at = Start-Seen $Name; if ($at -and $at -ne $Known) {{ return $at }}; Start-Sleep -Milliseconds 250 }} while ((Now) -lt $Until)
  return $null
}}
function As-Updater([string] $Name, [string] $Exe) {{
  $script:HelperTask = $Name; $script:TaskFolder = '\\'; $script:Exe = $Exe; $script:HelperStarted = $false
}}
try {{
  $script:Behind = {EARLIER}; $offMinute = (Now) - {EARLIER}
{_registers_as_the_block_does("file", off, ends)}
  $script:Behind = 0
  if (-not (Wait-Start '{off}' $null ((Now) + 30))) {{
    Write-Output ('never_started state=' + (Get-ScheduledTask -TaskName '{off}' -TaskPath '\\').State + ' result=' + (Get-ScheduledTaskInfo -TaskName '{off}' -TaskPath '\\').LastTaskResult)
    return
  }}
  As-Updater '{off}' '{ends}'
  Disable-OriginalHelper
  $offSeen = Start-Seen '{off}'
  while ($offMinute -lt (Now)) {{ $offMinute += {PERIOD_SECONDS} }}

{_registers_as_the_block_does("file", back, ends)}
  $first = Wait-Start '{back}' $null ((Now) + 30)
  $firstAt = Now

{_own_task(one, stays, "stay")}
  $oneMinute = (Now) + {PERIOD_SECONDS}
  As-Updater '{one}' '{stays}'
  Start-StoppedHelper
  Write-Output ('updater_started=' + (Wait-Running '{stays}'))
  $script:HelperStarted = $false
  Start-StoppedHelper
  Start-ScheduledTask -TaskName '{one}' -TaskPath '\\'
  Write-Output ('beside_it=' + ((Running '{stays}') - 1))

{_earlier_task(busy, earlier, "stay")}
  Write-Output ('still_runs=' + (Wait-Running '{earlier}'))
{_earlier_task(old, ends, "ends")}

  # The one wait. The minute of the task that is off comes first; then the first task's, and the third's.
  Write-Output ('while_off=' + [bool] (Wait-Start '{off}' $offSeen ($offMinute + {MARGIN_SECONDS})))
  As-Updater '{off}' '{ends}'
  Enable-OriginalHelper
  $second = Wait-Start '{back}' $first ($firstAt + {WAIT_SECONDS})
  Write-Output ('came_back=' + $(if ($second) {{ [int] ((Now) - $firstAt) }} else {{ 'never' }}))
  Write-Output ('ended_with=' + (Get-ScheduledTaskInfo -TaskName '{back}' -TaskPath '\\').LastTaskResult)
  Write-Output ('after_on=' + [bool] (Wait-Start '{off}' $offSeen ($offMinute + {WAIT_SECONDS})))
  Write-Output ('its_own_minute=' + [int] ((Now) - $offMinute))
  Write-Output ('earlier_came_back=' + [bool] (Wait-Start '{old}' $earlierSeen ($earlierMinute + {WAIT_SECONDS - PERIOD_SECONDS})))
  while ((Now) -lt [Math]::Max($oneMinute, $earlierMinute) + {MARGIN_SECONDS}) {{ Start-Sleep -Milliseconds 250 }}
  Write-Output ('beside_it_after_the_minute=' + ((Running '{stays}') - 1))
  Write-Output ('beside_the_earlier_one=' + ((Running '{earlier}') - 1))
}} finally {{
  Remove-Own '{back}'; Remove-Own '{off}'; Remove-Own '{one}'; Remove-Own '{old}'; Remove-Own '{busy}'
  Get-Process -Name ([IO.Path]::GetFileNameWithoutExtension('{stays}')), ([IO.Path]::GetFileNameWithoutExtension('{earlier}')) -ErrorAction SilentlyContinue | Stop-Process -Force
}}
"""), (back, off, one, old, busy)


@windows_only
def test_what_one_minute_brings_back_and_what_it_leaves_alone(started_early):
    """The only test that waits for a real minute, and everything about that minute is seen in the one wait."""
    if started_early is None:
        pytest.skip("the .NET Framework compiler the build uses is not on this machine")
    said = started_early.said()
    if said[-1].startswith("never_started"):
        pytest.skip("this machine did not start a task in the signed-in user's own session: " + said[-1])
    facts = dict(line.split("=", 1) for line in said if "=" in line)
    print("measured on this run:", facts)
    assert facts["came_back"] != "never", said
    assert 1 <= int(facts["came_back"]) <= PERIOD_SECONDS + 15, said
    assert facts["ended_with"] != "0", said
    assert facts["while_off"] == "False" and facts["after_on"] == "True", said
    # It came back at the minute after the one that passed while it was off, so there was one to pass.
    assert abs(int(facts["its_own_minute"]) - PERIOD_SECONDS) < MARGIN_SECONDS, said
    # The updater started it once and saw it running the next time; nobody ever started a second one.
    assert [line for line in said if line.startswith("log=")] == ["log=restart:started"], said
    assert facts["updater_started"] == "True", said
    assert facts["beside_it"] == facts["beside_it_after_the_minute"] == "0", said
    # A PC installed before this: the task was changed while its helper ran, and nothing about that helper changed.
    assert said.count("given_the_minute=True") == 2 and facts["still_runs"] == facts["earlier_came_back"] == "True", said
    assert facts["beside_the_earlier_one"] == "0", said


def _begin_the_minute(folder: Path) -> TheMinute | None:
    return TheMinute(folder) if sys.platform == "win32" and COMPILER.is_file() else None


test_what_one_minute_brings_back_and_what_it_leaves_alone.starts_early = _begin_the_minute

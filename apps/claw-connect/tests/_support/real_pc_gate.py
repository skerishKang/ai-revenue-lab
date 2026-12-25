"""The gate a test's PowerShell starts with: none of its commands reaches a real scheduled task or service.

A test once put its own values into the helper's real logon task. It had replaced the registering command by a
stand-in, the script under test then used another command of the same Windows module, Windows loaded the module,
and the module's own command took the stand-in's place. A stand-in alone is therefore not a guard.

With this text at its head, every command of a script that registers, changes, removes, starts or stops a task
or a service is an alias of a gate. An alias is found before a function or a module's command, whatever is loaded
later, and these aliases cannot be removed. A call that names the command by its module or the tool by its full
path does not go through an alias, so the gate also watches the names PowerShell looks up. The gate hands a call
to the test's own stand-in when there is one. The real command is reached only for a name the test said is its
own (``gate_for``), and only a temporary name can be said so.

A test's own name: ``Padiem<letters>Test<letters>``, for example ``PadiemTest7564NoSuchTask``.

Not held here, because PowerShell offers no place to hold them: a program started through cmd.exe, Start-Process
or .NET, and the task store opened as a COM object. real_pc_guard.py stops a script that names a real task or
service before it starts, whatever way it would have used.
"""
from __future__ import annotations

import hashlib
import re
import tempfile
from pathlib import Path

MARK = "padiem-test-gate:v1"
REFUSED = "real_pc_change_refused"
#: What a test's own task or service is called. Case matters: "Latest" is not "Test".
TEST_NAME = re.compile(r"Padiem[A-Za-z0-9]*Test[A-Za-z0-9_-]*")
TASK_COMMANDS = tuple(verb + "-ScheduledTask" for verb in (
    "Register", "Unregister", "Set", "Start", "Stop", "Enable", "Disable"))
SERVICE_COMMANDS = tuple(verb + "-Service" for verb in (
    "Start", "Stop", "Restart", "Set", "New", "Remove", "Suspend", "Resume"))
#: The tools that change tasks and services, and whose rule each one follows.
TOOLS = (("schtasks", "schtasks"), ("sc", "sc"), ("net", "net"), ("net1", "net"))


class RealPcChangeRefused(AssertionError):
    """A test was about to do something that could change a real task, service or install folder; it was not done."""


_HEAD = r"""
# """ + MARK + r""" - see tests/_support/real_pc_gate.py
if (-not (Get-Variable -Name 'PadiemTestGateLoaded' -Scope Global -ErrorAction SilentlyContinue)) {
$global:PadiemTestGateLoaded = $true
$global:PadiemTestGateName = '^""" + TEST_NAME.pattern + r"""$'
$global:PadiemTestGateMine = @()
$global:PadiemTestGateInside = $false
$global:PadiemTestGateBlocks = @{}
$global:PadiemTestGateTools = @{}
function global:PadiemTestGateRefuse { throw '""" + REFUSED + r"""' }
function global:PadiemTestGateOwn {
  param([string] $Name)
  # Its own: a temporary name, and one the test said it made.
  return ($Name -cmatch $global:PadiemTestGateName -and @($global:PadiemTestGateMine) -ccontains $Name)
}
function global:PadiemTestGateNamed {
  param([object[]] $Given, [object[]] $Piped, [string] $Parameter, [string] $Property)
  Set-StrictMode -Off
  # The names a call gives in full; a call that gives none is refused by its gate.
  $names = @()
  for ($i = 0; $i -lt $Given.Count; $i++) {
    if ($Given[$i] -isnot [string]) { continue }
    if ($Given[$i] -match ('^-' + $Parameter + ':?$')) { $names += @($Given[$i + 1]) }
    if ($Given[$i] -match '^-InputObject:?$') { $names += @($Given[$i + 1] | ForEach-Object { $_.$Property }) }
  }
  $names += @($Piped | ForEach-Object { $_.$Property })
  if (-not $names.Count) { return $false }
  foreach ($name in $names) { if (-not (PadiemTestGateOwn ([string] $name))) { return $false } }
  return $true
}
function global:PadiemTestGateTool {
  param([string] $Rule, [object[]] $Given)
  Set-StrictMode -Off
  # schtasks, sc and net: a call that changes something names a task or a service of a test's own.
  $words = @($Given | ForEach-Object { [string] $_ })
  $name = $null
  if ($Rule -eq 'schtasks') {
    if (-not @($words | Where-Object { $_ -match '^/(Create|Delete|Run|End|Change)$' }).Count) { return $true }
    for ($i = 0; $i -lt $words.Count; $i++) { if ($words[$i] -match '^/TN$') { $name = ($words[$i + 1] -split '\\')[-1] } }
  } else {
    # sc takes the name of another computer first; the word after it is what it is asked to do.
    if ($words.Count -and $words[0].StartsWith('\\')) { $words = @($words | Select-Object -Skip 1) }
    $changing = if ($Rule -eq 'sc') { '^(start|stop|pause|continue|delete|create|config|failure|sdset|control)$' } else { '^(start|stop|pause|continue)$' }
    if ($words.Count -lt 1 -or $words[0] -notmatch $changing) { return $true }
    $name = $words[1]
  }
  return (PadiemTestGateOwn ([string] $name))
}
function global:PadiemTestGateReal {
  param([string] $Name, [string] $Kind)
  # What Windows itself has under this name. While it is looked up, the watch on looked-up names stands aside.
  $global:PadiemTestGateInside = $true
  try {
    if ($Kind) { return (Get-Command -Name $Name -CommandType $Kind | Select-Object -First 1) }
    return (Get-Command -Name $Name | Select-Object -First 1)
  } finally { $global:PadiemTestGateInside = $false }
}
function global:PadiemTestGateToolAt {
  param([string] $Rule, [string] $Path, [object[]] $Given)
  if (-not (PadiemTestGateTool $Rule $Given)) { PadiemTestGateRefuse }
  $padiemGateReal = PadiemTestGateReal $Path 'Application'
  if (-not $padiemGateReal) { PadiemTestGateRefuse }
  & $padiemGateReal @Given
}
"""
_COMMAND = r"""
function global:PadiemTestGate_@ID@ {
  # The names here are long on purpose: a stand-in called from here sees this function's variables.
  $padiemGatePiped = @($input)
  # Handed on as they came. A value given as -Name:value goes by name: Windows PowerShell loses it otherwise.
  $padiemGateRest = @()
  $padiemGateNamed = @{}
  for ($padiemGateAt = 0; $padiemGateAt -lt $args.Count; $padiemGateAt++) {
    if ($args[$padiemGateAt] -is [string] -and $args[$padiemGateAt] -match '^-(\w+):$') {
      $padiemGateNamed[$Matches[1]] = $args[$padiemGateAt + 1]
      $padiemGateAt++
    } else { $padiemGateRest += , $args[$padiemGateAt] }
  }
  $padiemGateOwn = Get-Item -LiteralPath 'function:@NAME@' -ErrorAction SilentlyContinue
  if ($padiemGateOwn -and -not $padiemGateOwn.ModuleName) {
    if ($padiemGatePiped.Count) { $padiemGatePiped | & $padiemGateOwn @padiemGateRest @padiemGateNamed } else { & $padiemGateOwn @padiemGateRest @padiemGateNamed }
    return
  }
  if (-not (PadiemTestGateNamed $args $padiemGatePiped '@PARAMETER@' '@PROPERTY@')) { PadiemTestGateRefuse }
  $padiemGateReal = PadiemTestGateReal ('@MODULE@' + [char] 92 + '@NAME@')
  if (-not $padiemGateReal) { PadiemTestGateRefuse }
  if ($padiemGatePiped.Count) { $padiemGatePiped | & $padiemGateReal @padiemGateRest @padiemGateNamed } else { & $padiemGateReal @padiemGateRest @padiemGateNamed }
}
Set-Alias -Name '@NAME@' -Value 'PadiemTestGate_@ID@' -Scope Global -Option Constant, AllScope -Force
$global:PadiemTestGateBlocks['@LOWER@'] = (Get-Item -LiteralPath 'function:PadiemTestGate_@ID@').ScriptBlock
"""
_TOOL = r"""
function global:PadiemTestGate_@TOOL@ {
  foreach ($padiemGateSpelling in @('@TOOL@', '@FILE@')) {
    $padiemGateOwn = Get-Item -LiteralPath ('function:' + $padiemGateSpelling) -ErrorAction SilentlyContinue
    if ($padiemGateOwn -and -not $padiemGateOwn.ModuleName) { & $padiemGateOwn @args; return }
  }
  PadiemTestGateToolAt '@RULE@' '@FILE@' $args
}
foreach ($padiemGateSpelling in @('@TOOL@', '@FILE@')) {
  $global:PadiemTestGateTools[$padiemGateSpelling] = '@RULE@'
  # "sc" alone is PowerShell's own short name for Set-Content, and stays so.
  if ($padiemGateSpelling -ne 'sc') {
    Set-Alias -Name $padiemGateSpelling -Value 'PadiemTestGate_@TOOL@' -Scope Global -Option Constant, AllScope -Force
  }
}
"""
_WATCH = r"""
# A command named by its module, or a tool named by its path, is not found through an alias. Every name PowerShell
# looks up passes here first, and those two kinds are sent to the same gates. A tool of the same name in a folder
# of the test's own (outside Windows) is a stand-in and runs as it is.
$ExecutionContext.InvokeCommand.PreCommandLookupAction = {
  param($padiemGateName, $padiemGateLookup)
  if ($global:PadiemTestGateInside) { return }
  $padiemGateAt = $padiemGateName.LastIndexOfAny([char[]] (92, 47))
  if ($padiemGateAt -lt 0) { return }
  $padiemGateLeaf = $padiemGateName.Substring($padiemGateAt + 1).ToLowerInvariant()
  $padiemGateBlock = $global:PadiemTestGateBlocks[$padiemGateLeaf]
  if ($padiemGateBlock) {
    $padiemGateLookup.CommandScriptBlock = $padiemGateBlock
    $padiemGateLookup.StopSearch = $true
    return
  }
  $padiemGateRule = $global:PadiemTestGateTools[$padiemGateLeaf]
  if (-not $padiemGateRule) { return }
  $padiemGateWindows = [Environment]::GetFolderPath('Windows') + [char] 92
  if ([IO.Path]::IsPathRooted($padiemGateName) -and -not [IO.Path]::GetFullPath($padiemGateName).StartsWith($padiemGateWindows, [StringComparison]::OrdinalIgnoreCase)) { return }
  $padiemGateLookup.CommandScriptBlock = { PadiemTestGateToolAt $padiemGateRule $padiemGateName $args }.GetNewClosure()
  $padiemGateLookup.StopSearch = $true
}
"""


def _gate() -> str:
    text = _HEAD
    for module, commands, parameter, property_name in (
            ("ScheduledTasks", TASK_COMMANDS, "TaskName", "TaskName"),
            ("Microsoft.PowerShell.Management", SERVICE_COMMANDS, "Name", "Name")):
        for name in commands:
            text += (_COMMAND.replace("@ID@", name.replace("-", "_")).replace("@NAME@", name)
                     .replace("@LOWER@", name.lower()).replace("@MODULE@", module)
                     .replace("@PARAMETER@", parameter).replace("@PROPERTY@", property_name))
    for tool, rule in TOOLS:
        text += _TOOL.replace("@TOOL@", tool).replace("@FILE@", tool + ".exe").replace("@RULE@", rule)
    return text + _WATCH + "}\n"


#: PowerShell text for the head of a test's script, before anything of the test or the product runs. With it alone
#: no real task or service command is reached at all; see gate_for.
GATE = _gate()


def _mine(names: tuple[str, ...]) -> str:
    for name in names:
        if not TEST_NAME.fullmatch(name):
            raise RealPcChangeRefused(REFUSED + ": not a temporary name: " + name)
    return "$global:PadiemTestGateMine = @(" + ", ".join("'" + name + "'" for name in names) + ")"


def gate_for(*names: str) -> str:
    """The gate for a test that makes tasks or services of its own: these names, and no other, reach Windows."""
    return GATE + _mine(names) + "\n"


def gate_line(*names: str) -> str:
    """The same as one line, which loads the gate from a file: for a script that cannot carry all of it (a command
    line, or lines read as if typed). Reading the file as text does not ask the script policy."""
    place = Path(tempfile.gettempdir(), "padiem-test-gate")
    place.mkdir(exist_ok=True)
    path = place / (hashlib.sha256(GATE.encode("utf-8")).hexdigest() + ".txt")
    if not path.is_file():
        path.write_text(GATE, encoding="utf-8")
    return ("$null = '" + MARK + "'; Invoke-Expression ([IO.File]::ReadAllText('"
            + str(path).replace("'", "''") + "')); " + (_mine(names) + "; " if names else ""))


__all__ = ["GATE", "MARK", "REFUSED", "RealPcChangeRefused", "SERVICE_COMMANDS", "TASK_COMMANDS", "TEST_NAME", "TOOLS",
           "gate_for", "gate_line"]

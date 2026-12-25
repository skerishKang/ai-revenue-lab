"""The updater goes by the owner's choice, says how every run ended, and starts a helper that had stopped.

Real Windows PowerShell runs the shipped updater script on an installed pair of files in a temporary
folder. Its lock checks read real descriptors, which this test writes whole, so what a machine puts on a
new folder by itself does not matter. Stood in for are the task store, the network, the events and the two
places in the user's registry hive the script looks at.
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

from install_sandbox import HELPER_TASK, sandboxed_updater  # noqa: E402

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell updater")

OLDER, VERSION, NEXT = "0.3.0-rc14", "0.3.0-rc15", "0.3.0-rc16"
HELPER, PARSER, MANIFEST, RECORD = (
    "padiem-user-helper.exe", "padiem-document-parser.exe", "pc-helper-manifest.json", "helper-status.json")
JOURNAL, BACKUPS = "pending.json", {HELPER: "previous.exe", PARSER: "previous-parser.exe", MANIFEST: "previous-manifest.json"}
TASK = "\\Padiem\\" + HELPER_TASK
ON, OFF = {"auto": 1}, {"auto": 0}

_DRIVER = r'''
param([string]$Source,[string]$TestRoot)
$ErrorActionPreference = 'Stop'
. $Source -LibraryOnly
$plan = [IO.File]::ReadAllText((Join-Path $TestRoot 'plan.json'), [Text.Encoding]::UTF8) | ConvertFrom-Json
$me = [Security.Principal.WindowsIdentity]::GetCurrent().User
$script:Trusted = @($script:Trusted) + $me.Value
$folder = Join-Path $TestRoot 'Padiem'
$script:Root = Join-Path $TestRoot 'updater'
foreach ($name in @('LogPath=updater.log','Journal=pending.json','Candidate=candidate.exe','Backup=previous.exe','ScriptFile=update.ps1',
        'ParserCandidate=candidate-parser.exe','ManifestCandidate=candidate-manifest.json','ParserBackup=previous-parser.exe',
        'ManifestBackup=previous-manifest.json','DriftLog=drift-repairs.json','DriftBackup=drifted.exe')) {
    $pair = $name.Split('='); Set-Variable -Scope Script -Name $pair[0] -Value (Join-Path $script:Root $pair[1])
}
$script:Exe = Join-Path $folder 'padiem-user-helper.exe'
$script:ParserExe = Join-Path $folder 'padiem-document-parser.exe'
$script:BundleManifest = Join-Path $folder 'pc-helper-manifest.json'
$script:Status = Join-Path $folder 'helper-status.json'
# The whole list of rights is written, not edited: only this account, nothing inherited, nothing left over.
function Lock($path) {
    $isFolder = Test-Path -LiteralPath $path -PathType Container
    $list = if ($isFolder) { New-Object Security.AccessControl.DirectorySecurity } else { New-Object Security.AccessControl.FileSecurity }
    $list.SetSecurityDescriptorSddlForm('D:P(A;' + $(if ($isFolder) { 'OICI' }) + ';FA;;;' + $me.Value + ')', 'Access')
    if ($isFolder) { [IO.Directory]::SetAccessControl($path, $list) } else { [IO.File]::SetAccessControl($path, $list) }
}
function Set-UpdateAcl($path,$sddl) { Lock $path }
# Every test starts from the worst a machine may have put there: entries of their own for the owner and for other accounts.
$places = @(Get-ChildItem -LiteralPath $folder -File | ForEach-Object { $_.FullName }) +
    @(Get-ChildItem -LiteralPath $script:Root -File | ForEach-Object { $_.FullName }) + @($folder, $script:Root)
foreach ($path in $places) {
    & icacls.exe $path /grant '*S-1-3-4:F' '*S-1-5-32-545:M' | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'fixture_acl' }
}
foreach ($path in $places) { Lock $path }
function Test-Path { param([Parameter(Position=0)]$Path,$LiteralPath,$PathType)
    if ([string]$LiteralPath -like 'Registry::*') {
        if ($LiteralPath -cne ('Registry::HKEY_USERS\' + $me.Value + '\Volatile Environment')) { throw 'another_place_was_asked' }
        return [bool]$plan.logged_on
    }
    Microsoft.PowerShell.Management\Test-Path @PSBoundParameters
}
$script:Asked = 0
function Get-ItemProperty { param($LiteralPath)
    if ($LiteralPath -cne ('Registry::HKEY_USERS\' + $me.Value + '\Software\PADIEM\PCConnect')) { throw 'another_place_was_asked' }
    $all = @($plan.choices)
    $choice = $all[[Math]::Min($script:Asked, $all.Count - 1)]
    $script:Asked++
    if ($null -eq $choice) { throw 'the_hive_is_not_loaded' }
    [PSCustomObject]@{AutoUpdate=$(if ($null -ne $choice.auto) { [int]$choice.auto });ManualVersion=$choice.manual}
}
# The helper's task: what the scheduler says of it, and every call that would change it.
$script:TaskState = [string]$plan.task
function Get-ScheduledTask { param($TaskName,$TaskPath)
    [PSCustomObject]@{State=$script:TaskState;Actions=@([PSCustomObject]@{Execute=$script:Exe;Arguments=''});
        Principal=[PSCustomObject]@{RunLevel='Limited';LogonType='Interactive';UserId=$me.Value}}
}
function Start-ScheduledTask { param($TaskName,$TaskPath) 'STARTED=' + $TaskPath + $TaskName | Out-Host; $script:TaskState = 'Running' }
function Enable-ScheduledTask { param($TaskName,$TaskPath)
    if (-not $plan.replacing) { throw 'the_helper_is_left_alone' }
    'ENABLED=' + $script:TaskState | Out-Host
    if ($script:TaskState -eq 'Disabled') { $script:TaskState = 'Ready' }
}
function Disable-ScheduledTask { param($TaskName,$TaskPath)
    if (-not $plan.replacing) { throw 'the_helper_is_left_alone' }
    'DISABLED=' + $script:TaskState | Out-Host
    $script:TaskState = 'Disabled'
}
foreach ($name in @('Stop-ScheduledTask','Stop-Process')) { Set-Item -Path ('Function:' + $name) -Value { throw 'the_helper_is_left_alone' } }
function Get-CimInstance { param([Parameter(Position=0)]$ClassName,$Filter)
    if ($ClassName -eq 'Win32_Process') { if ($plan.process) { [PSCustomObject]@{ExecutablePath=$script:Exe;ProcessId=4} }; return }
    [PSCustomObject]@{UserName=$(if ($plan.logged_on) { 'fixture' })}
}
function New-UpdateEvent($name,$userSid,[switch]$SignalByUser) { [Threading.EventWaitHandle]::new($false,'ManualReset') }
function Wait-HelperReady($status,$ready,$deadline) { $true }
function Get-ParserVersion($path) { @([string]$plan.offer.version) }
function Get-AuthenticodeSignature { param($LiteralPath) [PSCustomObject]@{Status='NotSigned';SignerCertificate=$null} }
function Get-Manifest($deviceId) { if ($plan.offline) { throw 'offline' }; $plan.offer }
function Receive-UpdateFile { param($url,$hostName,$path,$maxBytes,$deviceId)
    'URL=' + $url | Out-Host
    $served = @($plan.served.PSObject.Properties | Where-Object { $_.Name -ceq $url })
    if ($served.Count -ne 1) { throw 'nothing_is_served_there' }
    [IO.File]::WriteAllBytes($path, [Text.Encoding]::UTF8.GetBytes([string]$served[0].Value))
}
if ($plan.started_before) { $script:HelperStarted = $true }
try { Invoke-UpdateRun; 'RESULT=ok' } catch { 'RESULT=error:' + $_.Exception.Message }
'''


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _release(version: str) -> dict[str, bytes]:
    """The three files of one paired release, as the release build makes them."""
    files = {HELPER: f"helper of {version}".encode(), PARSER: f"parser of {version}".encode()}
    files[MANIFEST] = json.dumps({"schema": 1, "version": version, "artifacts": [
        {"filename": name, "sha256": _sha(files[name]), "size_bytes": len(files[name])} for name in (HELPER, PARSER)
    ]}).encode("utf-8")
    return files


def _offer(version: str, hashes: dict[str, str]) -> dict:
    base = f"https://downloads.padiem.net/pc-helper/{version}/"
    return {"version": version, "min_supported_version": "0.3.0-rc1", "sha256": hashes[HELPER],
            "download_url": base + HELPER, "parser_sha256": hashes[PARSER], "parser_download_url": base + PARSER,
            "release_manifest_sha256": hashes[MANIFEST], "release_manifest_url": base + MANIFEST}


def _hashes(files: dict[str, bytes]) -> dict[str, str]:
    return {name: _sha(data) for name, data in files.items()}


def _recorded(version: str, files: dict[str, bytes], **more) -> dict:
    hashes = _hashes(files)
    return {"status": "installed", "device_id": "fixture-1", "version": version, "sha256": hashes[HELPER],
            "parser_sha256": hashes[PARSER], "release_manifest_sha256": hashes[MANIFEST], **more}


class PC:
    """One PC with a whole paired release, its helper running and its owner signed in, until a test says otherwise."""

    def __init__(self, tmp_path: Path):
        self.root, self.folder, self.updater = tmp_path, tmp_path / "Padiem", tmp_path / "updater"
        self.folder.mkdir()
        self.updater.mkdir()
        self.installed = _release(VERSION)
        self.put(self.installed)
        self.plan = {"offer": _offer(VERSION, _hashes(self.installed)), "choices": [{}], "logged_on": True,
                     "task": "Running", "process": True, "offline": False, "started_before": False,
                     "replacing": False, "served": {}}
        (self.folder / RECORD).write_text(json.dumps(_recorded(VERSION, self.installed)), encoding="utf-8")

    def put(self, files: dict[str, bytes]) -> None:
        for name, data in files.items():
            (self.folder / name).write_bytes(data)

    def record(self, **fields) -> None:
        (self.folder / RECORD).write_text(json.dumps({**self.read(), **fields}), encoding="utf-8")

    def offers(self, version: str, *, served: bool = False) -> dict[str, str]:
        """The server offers this release. Its files can be fetched only when ``served``."""
        files = _release(version)
        self.plan["offer"] = offer = _offer(version, _hashes(files))
        if served:
            self.plan["served"] = {offer[key]: files[name].decode() for key, name in (
                ("download_url", HELPER), ("parser_download_url", PARSER), ("release_manifest_url", MANIFEST))}
        return _hashes(files)

    def one_file_only(self) -> None:
        """The release kind before the document parser: the helper alone."""
        record = {key: value for key, value in self.read().items() if key not in ("parser_sha256", "release_manifest_sha256")}
        (self.folder / RECORD).write_text(json.dumps(record), encoding="utf-8")
        self.plan["offer"] = {key: value for key, value in self.plan["offer"].items() if "parser" not in key and "manifest" not in key}

    def run(self, **plan) -> dict:
        self.plan.update(plan)
        (self.root / "plan.json").write_text(json.dumps(self.plan), encoding="utf-8")
        (self.updater / "updater.log").unlink(missing_ok=True)
        (self.root / "source.ps1").write_text(sandboxed_updater(UPDATER["helper_update_script"]()), encoding="utf-8")
        (self.root / "driver.ps1").write_text(_DRIVER, encoding="utf-8")
        self.done = subprocess.run(
            [shutil.which("powershell.exe"), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
             str(self.root / "driver.ps1"), "-Source", str(self.root / "source.ps1"), "-TestRoot", str(self.root)],
            env={key: value for key, value in os.environ.items() if key.upper() != "PSMODULEPATH"},
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
        assert self.said("RESULT") == ["ok"], self.done.stdout + self.done.stderr + "\n".join(self.log())
        return self.read()

    def said(self, word: str) -> list[str]:
        return [line.split("=", 1)[1] for line in self.done.stdout.splitlines() if line.startswith(word + "=")]

    def read(self) -> dict:
        return json.loads((self.folder / RECORD).read_text(encoding="utf-8"))

    def files(self) -> dict[str, str]:
        return {name: _sha((self.folder / name).read_bytes()) for name in (HELPER, PARSER, MANIFEST)}

    def left_alone(self) -> bool:
        """No file of the installed release was changed and the helper's task was not touched."""
        return self.files() == _hashes(self.installed) and not any(
            self.said(word) for word in ("STARTED", "ENABLED", "DISABLED"))

    def log(self) -> list[str]:
        path = self.updater / "updater.log"
        return [line.split(" ", 1)[1] for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []

    def results(self) -> list[str]:
        return [line.split("result=")[1].split(" ")[0] for line in self.log() if line.startswith("step=result ")]


@pytest.fixture()
def pc(tmp_path):
    return PC(tmp_path)


@pytest.fixture(params=["paired", "one-file"])
def either(request, tmp_path):
    made = PC(tmp_path)
    made.one = made.one_file_only if request.param == "one-file" else lambda: None
    return made


# -- the owner's choice ---------------------------------------------------------------------------------------------

def test_an_opt_out_read_while_up_to_date_holds_before_the_next_logon(either):
    either.one()
    assert either.run(choices=[OFF])["auto_update"] is False
    assert either.results() == ["current"]
    # The PC was restarted: nobody is signed in, so the owner's own setting cannot be read, and there is a new release.
    either.offers(NEXT)
    either.one()
    record = either.run(choices=[None], logged_on=False, task="Ready", process=False)
    assert either.said("URL") == [] and either.left_alone()
    assert (record["update_result"], record["update_available_version"], record["auto_update"]) == ("available", NEXT, False)


def test_turning_it_on_again_is_kept_the_same_way(either):
    either.one()
    either.run(choices=[OFF])
    assert either.run(choices=[ON])["auto_update"] is True
    either.offers(NEXT)
    either.one()
    assert either.run(choices=[None], logged_on=False)["update_result"] == "download_failed"
    assert either.said("URL")[0].endswith(f"/{NEXT}/{HELPER}") and either.left_alone()


def test_the_choice_is_kept_even_when_the_server_cannot_be_asked(either):
    either.one()
    record = either.run(choices=[OFF], offline=True)
    assert (record["update_result"], record["auto_update"]) == ("manifest_rejected", False)
    either.offers(NEXT)
    either.one()
    assert either.run(choices=[None], offline=False)["update_result"] == "available"


@pytest.mark.parametrize("allowed,result,asked", [(NEXT, "download_failed", 1), (OLDER, "available", 0)])
def test_with_updates_off_only_the_release_the_owner_named_is_fetched(pc, allowed, result, asked):
    pc.offers(NEXT)
    pc.record(update_available_version=NEXT)        # what an earlier run had found
    record = pc.run(choices=[{"auto": 0, "manual": allowed}])
    assert record["update_result"] == result and len(pc.said("URL")) == asked and pc.left_alone()
    assert record.get("update_available_version") == (NEXT if result == "available" else None)


def test_an_offer_that_was_withdrawn_is_no_longer_called_available(either):
    either.one()
    either.record(update_available_version=NEXT)
    record = either.run()
    assert record["update_result"] == "current" and "update_available_version" not in record


def test_a_release_is_installed_whole_and_the_record_says_what_the_pc_goes_by(pc):
    wanted = pc.offers(NEXT, served=True)
    record = pc.run(choices=[ON], task="Ready", process=False, replacing=True)
    assert pc.files() == wanted and pc.results() == ["pending", "success"]
    assert (record["version"], record["sha256"], record["update_result"], record["auto_update"]) == (
        NEXT, wanted[HELPER], "success", True)
    assert "update_available_version" not in record
    # Switched off for the replacement, on again, started once; nothing of the transaction is left.
    assert pc.said("DISABLED") == ["Ready"] and pc.said("STARTED") == [TASK] and pc.said("ENABLED")[0] == "Disabled"
    assert sorted(path.name for path in pc.updater.iterdir()) == ["policy.json", "updater.log"]


def test_turned_off_while_the_run_waited_the_release_is_not_installed(pc):
    pc.offers(NEXT, served=True)
    # On when the run began and when it fetched; off by the time the helper had gone quiet.
    record = pc.run(choices=[ON, ON, OFF], task="Ready", process=False, replacing=True)
    assert len(pc.said("URL")) == 3 and pc.files() == _hashes(pc.installed)
    # The helper had ended for the replacement that did not come. Its task, off while the run waited, is on again, and it
    # is started again.
    assert pc.said("DISABLED") == ["Ready"] and pc.said("ENABLED") == ["Disabled"] and pc.said("STARTED") == [TASK]
    assert (record["update_result"], record["update_available_version"], record["auto_update"], record["version"]) == (
        "available", NEXT, False, VERSION)
    assert [path.name for path in pc.updater.iterdir() if path.name.startswith("candidate")] == []


# -- how a run ended ------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("failed", ["rollback", "hash_mismatch", "signature_mismatch"])
def test_a_release_that_failed_is_not_tried_again_and_the_run_says_so(either, failed):
    target = either.offers(NEXT)[HELPER]
    either.one()
    either.record(update_result=failed, update_target_sha256=target)
    record = either.run()
    assert either.results() == [failed] and either.said("URL") == [] and either.left_alone()
    assert (record["update_result"], record["update_target_sha256"], record["version"]) == (failed, target, VERSION)


def test_an_offer_that_is_not_newer_ends_with_a_result(pc):
    pc.offers(OLDER)
    pc.one_file_only()
    assert pc.run()["update_result"] == "current" and pc.results() == ["current"] and pc.said("URL") == []


def test_an_older_offer_for_a_paired_release_is_put_off_as_before(pc):
    pc.offers(OLDER)
    assert pc.run()["update_result"] == "deferred" and pc.said("URL") == [] and pc.left_alone()


# -- a helper that stopped ------------------------------------------------------------------------------------------

def test_a_run_on_a_pc_whose_helper_is_running_leaves_three_lines_and_touches_nothing(either):
    either.one()
    either.run()
    assert either.left_alone() and either.log() == [
        "step=run result=started exception=none", "step=result result=current exception=none",
        "step=run result=finished exception=none"]


def test_a_stopped_helper_is_started_once_when_its_owner_is_signed_in(either):
    either.one()
    assert either.run(task="Ready", process=False)["update_result"] == "current"
    assert either.said("STARTED") == [TASK] and "step=restart result=started exception=none" in either.log()


@pytest.mark.parametrize("why", [
    {"task": "Running", "process": False}, {"task": "Ready", "process": True}, {"task": "Disabled", "process": False},
    {"task": "Ready", "process": False, "logged_on": False}, {"task": "Ready", "process": False, "started_before": True},
], ids=["task-runs", "process-runs", "disabled", "nobody-signed-in", "started-in-this-run"])
def test_a_helper_is_not_started_a_second_time_or_without_its_owner(pc, why):
    pc.run(**why)
    assert pc.left_alone()


def test_a_program_that_is_not_the_recorded_one_is_not_started(pc):
    (pc.folder / HELPER).write_bytes(b"another program")
    assert pc.run(task="Ready", process=False, offline=True)["update_result"] == "manifest_rejected"
    assert pc.said("STARTED") == []
    assert any(line.startswith("step=restart result=installed_digest_mismatch ") for line in pc.log())


def _cut_off(pc: PC) -> None:
    """A replacement that was cut off: the new helper is in place, the parser is not, and the task is switched off."""
    coming = _release(NEXT)
    old = pc.read()
    (pc.updater / JOURNAL).write_text(json.dumps({
        "paired": True, "old": old, "next": _recorded(NEXT, coming), "acl": "", "repair": None}), encoding="utf-8")
    for name, backup in BACKUPS.items():
        (pc.updater / backup).write_bytes(pc.installed[name])
    pc.put({HELPER: coming[HELPER]})


@pytest.mark.parametrize("logged_on", [True, False], ids=["owner-signed-in", "nobody-signed-in"])
def test_after_a_replacement_that_was_cut_off_the_helper_can_run_again(pc, logged_on):
    _cut_off(pc)
    record = pc.run(task="Disabled", process=False, replacing=True, logged_on=logged_on)
    assert pc.files() == _hashes(pc.installed) and (record["update_result"], record["version"]) == ("rollback", VERSION)
    assert sorted(path.name for path in pc.updater.iterdir()) == ["updater.log"]
    # The task the cut-off run had switched off is on again, so the next logon starts the helper; now only with its owner there.
    assert pc.said("DISABLED") == [] and pc.said("ENABLED") == ["Disabled"]
    assert pc.said("STARTED") == ([TASK] if logged_on else [])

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
pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell updater")

OLDER, VERSION, NEXT = "0.3.0-rc14", "0.3.0-rc15", "0.3.0-rc16"
HELPER, PARSER, MANIFEST, RECORD = (
    "padiem-user-helper.exe", "padiem-document-parser.exe", "pc-helper-manifest.json", "helper-status.json")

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
        'ParserCandidate=candidate-parser.exe','ManifestCandidate=candidate-manifest.json')) {
    $pair = $name.Split('='); Set-Variable -Scope Script -Name $pair[0] -Value (Join-Path $script:Root $pair[1])
}
$script:Exe = Join-Path $folder 'padiem-user-helper.exe'
$script:ParserExe = Join-Path $folder 'padiem-document-parser.exe'
$script:BundleManifest = Join-Path $folder 'pc-helper-manifest.json'
$script:Status = Join-Path $folder 'helper-status.json'
function Lock($path) {
    # The whole list of rights, not a change to it: only this account, nothing inherited, nothing left over.
    if (Test-Path -LiteralPath $path -PathType Container) {
        $acl = New-Object Security.AccessControl.DirectorySecurity
        $acl.SetSecurityDescriptorSddlForm('D:P(A;OICI;FA;;;' + $me.Value + ')', 'Access')
        [IO.Directory]::SetAccessControl($path, $acl)
    } else {
        $acl = New-Object Security.AccessControl.FileSecurity
        $acl.SetSecurityDescriptorSddlForm('D:P(A;;FA;;;' + $me.Value + ')', 'Access')
        [IO.File]::SetAccessControl($path, $acl)
    }
}
function Set-UpdateAcl($path,$sddl) { Lock $path }
foreach ($item in @(Get-ChildItem -LiteralPath $folder -File) + @(Get-ChildItem -LiteralPath $script:Root -File)) { Lock $item.FullName }
Lock $folder
Lock $script:Root
function Test-Path { param([Parameter(Position=0)]$Path,$LiteralPath,$PathType)
    if ([string]$LiteralPath -like 'Registry::*') {
        if ($LiteralPath -cne ('Registry::HKEY_USERS\' + $me.Value + '\Volatile Environment')) { throw 'another_place_was_asked' }
        return [bool]$plan.logged_on
    }
    Microsoft.PowerShell.Management\Test-Path @PSBoundParameters
}
function Get-ItemProperty { param($LiteralPath)
    if ($LiteralPath -cne ('Registry::HKEY_USERS\' + $me.Value + '\Software\PADIEM\PCConnect')) { throw 'another_place_was_asked' }
    if ($null -eq $plan.choice) { throw 'the_hive_is_not_loaded' }
    [PSCustomObject]@{AutoUpdate=$(if ($null -ne $plan.choice.auto) { [int]$plan.choice.auto });ManualVersion=$plan.choice.manual}
}
function Get-ScheduledTask { param($TaskName,$TaskPath)
    [PSCustomObject]@{State=$plan.task;Actions=@([PSCustomObject]@{Execute=$script:Exe;Arguments=''});
        Principal=[PSCustomObject]@{RunLevel='Limited';LogonType='Interactive';UserId=$me.Value}}
}
function Get-CimInstance { param([Parameter(Position=0)]$ClassName,$Filter)
    if ($ClassName -eq 'Win32_Process') { if ($plan.process) { [PSCustomObject]@{ExecutablePath=$script:Exe;ProcessId=4} }; return }
    [PSCustomObject]@{UserName='fixture'}
}
function New-UpdateEvent($name,$userSid,[switch]$SignalByUser) { [Threading.EventWaitHandle]::new($false,'ManualReset') }
function Get-Manifest($deviceId) { if ($plan.offline) { throw 'offline' }; $plan.offer }
function Receive-UpdateFile { param($url) 'URL=' + $url | Out-Host; throw 'no_download_in_this_test' }
function Start-ScheduledTask { param($TaskName,$TaskPath) 'STARTED=' + $TaskPath + $TaskName | Out-Host }
foreach ($name in @('Stop-ScheduledTask','Disable-ScheduledTask','Enable-ScheduledTask','Stop-Process')) {
    Set-Item -Path ('Function:' + $name) -Value { throw 'the_helper_is_left_alone' }
}
if ($plan.started_before) { $script:HelperStarted = $true }
try { Invoke-UpdateRun; 'RESULT=ok' } catch { 'RESULT=error:' + $_.Exception.Message }
'''


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _offer(version: str, files: dict[str, str]) -> dict:
    base = f"https://downloads.padiem.net/pc-helper/{version}/"
    return {"version": version, "min_supported_version": "0.3.0-rc1", "sha256": files[HELPER],
            "download_url": base + HELPER, "parser_sha256": files[PARSER], "parser_download_url": base + PARSER,
            "release_manifest_sha256": files[MANIFEST], "release_manifest_url": base + MANIFEST}


class PC:
    """One PC with a whole paired release, its helper running and its owner signed in, until a test says otherwise."""

    def __init__(self, tmp_path: Path):
        self.root, self.folder = tmp_path, tmp_path / "Padiem"
        self.folder.mkdir()
        (tmp_path / "updater").mkdir()
        files = {HELPER: b"helper of the installed release", PARSER: b"parser of the installed release"}
        files[MANIFEST] = json.dumps({"schema": 1, "version": VERSION, "artifacts": [
            {"filename": name, "sha256": _sha(files[name]), "size_bytes": len(files[name])} for name in (HELPER, PARSER)
        ]}).encode("utf-8")
        for name, data in files.items():
            (self.folder / name).write_bytes(data)
        self.files = {name: _sha(data) for name, data in files.items()}
        self.plan = {"offer": _offer(VERSION, self.files), "choice": {}, "logged_on": True, "task": "Running",
                     "process": True, "offline": False, "started_before": False}
        self.record(sha256=self.files[HELPER], parser_sha256=self.files[PARSER],
                    release_manifest_sha256=self.files[MANIFEST])

    def record(self, **fields) -> None:
        kept = self.read() if (self.folder / RECORD).exists() else {"status": "installed", "device_id": "fixture-1", "version": VERSION}
        (self.folder / RECORD).write_text(json.dumps({**kept, **fields}), encoding="utf-8")

    def offers(self, version: str, letter: str = "b") -> str:
        self.plan["offer"] = _offer(version, {name: letter * 64 for name in (HELPER, PARSER, MANIFEST)})
        return letter * 64

    def one_file_only(self) -> None:
        """The release kind before the document parser: the helper alone."""
        record = {key: value for key, value in self.read().items() if key not in ("parser_sha256", "release_manifest_sha256")}
        (self.folder / RECORD).write_text(json.dumps(record), encoding="utf-8")
        self.plan["offer"] = {key: value for key, value in self.plan["offer"].items() if "parser" not in key and "manifest" not in key}

    def run(self, **plan) -> dict:
        self.plan.update(plan)
        (self.root / "plan.json").write_text(json.dumps(self.plan), encoding="utf-8")
        (self.root / "updater" / "updater.log").unlink(missing_ok=True)
        # The one place the script reads by itself is replaced too, so nothing here can reach the installed helper.
        script = UPDATER["helper_update_script"]()
        place = "[Environment]::GetFolderPath('CommonApplicationData')"
        assert script.count(place) == 1
        (self.root / "source.ps1").write_text(script.replace(place, "$PSScriptRoot"), encoding="utf-8")
        (self.root / "driver.ps1").write_text(_DRIVER, encoding="utf-8")
        self.done = subprocess.run(
            [shutil.which("powershell.exe"), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
             str(self.root / "driver.ps1"), "-Source", str(self.root / "source.ps1"), "-TestRoot", str(self.root)],
            env={key: value for key, value in os.environ.items() if key.upper() != "PSMODULEPATH"},
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
        assert self.said("RESULT") == ["ok"], self.done.stdout + self.done.stderr + "\n".join(self.log())
        assert {name: _sha((self.folder / name).read_bytes()) for name in self.files} == self.files, "a file was changed"
        return self.read()

    def said(self, word: str) -> list[str]:
        return [line.split("=", 1)[1] for line in self.done.stdout.splitlines() if line.startswith(word + "=")]

    def read(self) -> dict:
        return json.loads((self.folder / RECORD).read_text(encoding="utf-8"))

    def log(self) -> list[str]:
        path = self.root / "updater" / "updater.log"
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
    assert either.run(choice={"auto": 0})["auto_update"] is False
    assert either.results() == ["current"]
    # The PC was restarted: nobody is signed in, so the owner's own setting cannot be read, and there is a new release.
    either.offers(NEXT)
    either.one()
    record = either.run(choice=None, logged_on=False, task="Ready", process=False)
    assert either.said("URL") == [] and either.said("STARTED") == []
    assert (record["update_result"], record["update_available_version"], record["auto_update"]) == ("available", NEXT, False)


def test_turning_it_on_again_is_kept_the_same_way(either):
    either.one()
    either.run(choice={"auto": 0})
    assert either.run(choice={"auto": 1})["auto_update"] is True
    either.offers(NEXT)
    either.one()
    assert either.run(choice=None, logged_on=False)["update_result"] == "download_failed"
    assert either.said("URL")[0].endswith(f"/{NEXT}/{HELPER}")


def test_the_choice_is_kept_even_when_the_server_cannot_be_asked(either):
    either.one()
    record = either.run(choice={"auto": 0}, offline=True)
    assert (record["update_result"], record["auto_update"]) == ("manifest_rejected", False)
    either.offers(NEXT)
    either.one()
    assert either.run(choice=None, offline=False)["update_result"] == "available"


@pytest.mark.parametrize("allowed,result,asked", [(NEXT, "download_failed", 1), (OLDER, "available", 0)])
def test_with_updates_off_only_the_release_the_owner_named_is_fetched(pc, allowed, result, asked):
    pc.offers(NEXT)
    record = pc.run(choice={"auto": 0, "manual": allowed})
    assert record["update_result"] == result and len(pc.said("URL")) == asked
    assert ("update_available_version" in record) is (result == "available")


# -- how a run ended ------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("failed", ["rollback", "hash_mismatch", "signature_mismatch"])
def test_a_release_that_failed_is_not_tried_again_and_the_run_says_so(either, failed):
    target = either.offers(NEXT)
    either.one()
    either.record(update_result=failed, update_target_sha256=target)
    record = either.run()
    assert either.results() == [failed] and either.said("URL") == []
    assert (record["update_result"], record["update_target_sha256"], record["version"]) == (failed, target, VERSION)


def test_an_offer_that_is_not_newer_ends_with_a_result(pc):
    pc.offers(OLDER)
    pc.one_file_only()
    assert pc.run()["update_result"] == "current" and pc.results() == ["current"] and pc.said("URL") == []


def test_a_failure_of_a_release_that_was_taken_back_stays_visible(either):
    either.one()
    either.record(update_result="rollback", update_target_sha256="c" * 64)
    assert either.run()["update_result"] == "rollback" and either.results() == ["rollback"]


# -- a helper that stopped ------------------------------------------------------------------------------------------

TASK = "\\Padiem\\PadiemUserSessionHelper"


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
    assert pc.said("STARTED") == []


def test_a_program_that_is_not_the_recorded_one_is_not_started(pc):
    (pc.folder / HELPER).write_bytes(b"another program")
    pc.files[HELPER] = _sha(b"another program")
    assert pc.run(task="Ready", process=False, offline=True)["update_result"] == "manifest_rejected"
    assert pc.said("STARTED") == []
    assert any(line.startswith("step=restart result=installed_digest_mismatch ") for line in pc.log())

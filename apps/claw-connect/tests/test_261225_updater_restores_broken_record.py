"""A broken install record no longer stops a PC's updates when its installed files are proven whole.

Real Windows PowerShell runs the shipped updater script: its own lock check on real descriptors in a
temporary folder, its own task check, its own reads and writes. Stood in for are the task store, the
network, the events, and the owner-changing calls an unelevated test may not make. This account stands
beside SYSTEM and the Administrators as an owner the script trusts.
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

VERSION, NEXT = "0.3.0-rc15", "0.3.0-rc16"
DEVICE = "fixture-device-1"
HELPER, PARSER, MANIFEST, RECORD = (
    "padiem-user-helper.exe", "padiem-document-parser.exe", "pc-helper-manifest.json", "helper-status.json")
TEST_VALUES = {"status": "not_installed", "task": "PadiemUserSessionHelper", "device_id": "pd-other", "sha256": "a" * 64,
               "user": "PADIEMTEST\\console", "reason": "task_registration_failed"}

_DRIVER = r'''
param([string]$Source,[string]$TestRoot)
$ErrorActionPreference = 'Stop'
. $Source -LibraryOnly
$plan = [IO.File]::ReadAllText((Join-Path $TestRoot 'plan.json'), [Text.Encoding]::UTF8) | ConvertFrom-Json
$me = [Security.Principal.WindowsIdentity]::GetCurrent().User
$script:Trusted = @($script:Trusted) + $me.Value
$folder = Join-Path $TestRoot 'Padiem'
$script:Root = Join-Path $TestRoot 'updater'
foreach ($name in @('LogPath=updater.log','Journal=pending.json','Candidate=candidate.exe','Backup=previous.exe','ScriptFile=update.ps1')) {
    $pair = $name.Split('='); Set-Variable -Scope Script -Name $pair[0] -Value (Join-Path $script:Root $pair[1])
}
$script:Exe = Join-Path $folder 'padiem-user-helper.exe'
$script:ParserExe = Join-Path $folder 'padiem-document-parser.exe'
$script:BundleManifest = Join-Path $folder 'pc-helper-manifest.json'
$script:Status = Join-Path $folder 'helper-status.json'
# The whole list is written, not edited: a folder made with mode 0o700 (Python 3.12 and later, so pytest's own) names
# OWNER RIGHTS, and on some Windows its children keep that as an entry of their own. Cutting inheritance leaves such
# an entry, and the script rightly refuses it as somebody else's.
function Lock($path) {
    $folderPath = Test-Path -LiteralPath $path -PathType Container
    $list = if ($folderPath) { New-Object Security.AccessControl.DirectorySecurity } else { New-Object Security.AccessControl.FileSecurity }
    $list.SetSecurityDescriptorSddlForm('D:P(A;' + $(if ($folderPath) { 'OICI' }) + ';FA;;;' + $me.Value + ')', 'Access')
    if ($folderPath) { [IO.Directory]::SetAccessControl($path, $list) } else { [IO.File]::SetAccessControl($path, $list) }
}
function Set-UpdateAcl($path,$sddl) { Lock $path }
# Every test starts from the worst case: entries of their own for the owner and for other accounts.
foreach ($path in @(Get-ChildItem -LiteralPath $folder -File | ForEach-Object { $_.FullName }) + @($folder, $script:Root)) {
    & icacls.exe $path /grant '*S-1-3-4:F' '*S-1-5-32-545:M' | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'fixture_acl' }
}
foreach ($item in @(Get-ChildItem -LiteralPath $folder -File)) { Lock $item.FullName }
Lock $folder
Lock $script:Root
if ($plan.loose) { & icacls.exe (Join-Path $folder $plan.loose) /grant '*S-1-5-32-545:(M)' | Out-Null }
function Get-ScheduledTask { param($TaskName,$TaskPath)
    [PSCustomObject]@{State='Running';Actions=@([PSCustomObject]@{Execute=$script:Exe;Arguments=[string]$plan.arguments.Replace('<folder>',$folder)});
        Principal=[PSCustomObject]@{RunLevel='Limited';LogonType='Interactive';UserId=$me.Value}}
}
function Get-CimInstance { [PSCustomObject]@{UserName='fixture'} }
function New-UpdateEvent($name,$userSid,[switch]$SignalByUser) { [Threading.EventWaitHandle]::new($false,'ManualReset') }
function Read-UpdatePreference($sid) { [PSCustomObject]@{auto=$false;manual=$null} }
function Get-Manifest($deviceId) {
    if ($null -ne $deviceId) { 'ASKED_FOR=' + $deviceId | Out-Host }
    $root = 'https://downloads.padiem.net/pc-helper/' + $plan.offer.version + '/'
    [PSCustomObject]@{version=$plan.offer.version;sha256=$plan.offer.sha256;parser_sha256=$plan.offer.parser_sha256;
        release_manifest_sha256=$plan.offer.release_manifest_sha256;min_supported_version='0.3.0-rc1';
        download_url=$root + 'padiem-user-helper.exe';parser_download_url=$root + 'padiem-document-parser.exe';
        release_manifest_url=$root + 'pc-helper-manifest.json'}
}
function Receive-UpdateFile { throw 'no_download_in_this_test' }
foreach ($name in @('Start-ScheduledTask','Stop-ScheduledTask','Disable-ScheduledTask','Enable-ScheduledTask','Stop-Process')) {
    Set-Item -Path ('Function:' + $name) -Value { throw 'the_helper_is_left_alone' }
}
try { Invoke-UpdateRun; 'RESULT=ok' } catch { 'RESULT=error:' + $_.Exception.Message }
'''


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class Installed:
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
        self.offer = {"version": VERSION, "sha256": _sha(files[HELPER]), "parser_sha256": _sha(files[PARSER]),
                      "release_manifest_sha256": _sha(files[MANIFEST])}
        self.arguments = f'--device-id "{DEVICE}" --secret-file "<folder>\\helper.secret"'
        self.loose = ""
        self.record(json.dumps(TEST_VALUES))

    def record(self, text: str | bytes) -> None:
        (self.folder / RECORD).write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))

    def run(self) -> str:
        (self.root / "plan.json").write_text(json.dumps(
            {"offer": self.offer, "arguments": self.arguments, "loose": self.loose}), encoding="utf-8")
        # The one place, the tasks and the signals the script knows by itself are stood in for as well, so nothing
        # here can reach the installed helper.
        (self.root / "source.ps1").write_text(sandboxed_updater(UPDATER["helper_update_script"]()), encoding="utf-8")
        (self.root / "driver.ps1").write_text(_DRIVER, encoding="utf-8")
        self.done = subprocess.run(
            [shutil.which("powershell.exe"), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
             str(self.root / "driver.ps1"), "-Source", str(self.root / "source.ps1"), "-TestRoot", str(self.root)],
            env={key: value for key, value in os.environ.items() if key.upper() != "PSMODULEPATH"},
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
        results = [line for line in self.done.stdout.splitlines() if line.startswith("RESULT=")]
        assert len(results) == 1, self.done.stdout + self.done.stderr
        return results[0].removeprefix("RESULT=")

    def read(self) -> dict:
        return json.loads((self.folder / RECORD).read_text(encoding="utf-8"))

    def log(self) -> list[str]:
        return [line.split(" ", 1)[1] for line in (self.root / "updater" / "updater.log").read_text(encoding="utf-8").splitlines()]


@pytest.fixture()
def pc(tmp_path):
    return Installed(tmp_path)


BROKEN = {
    "values-of-a-test": json.dumps(TEST_VALUES),
    "empty": "",
    "cut-off": '{"status":"installed","sha256":"' + "a" * 20,
    "not-json": "{status: installed; }",
    "not-utf-8": '{"status":"installed","user":"'.encode() + "한글".encode("cp949") + b'"}',
    "no-device": json.dumps({"status": "installed", "sha256": "a" * 64}),
}


@pytest.mark.parametrize("name", sorted(BROKEN))
def test_a_broken_record_is_written_again_from_the_installed_files_and_the_run_goes_on(pc, name):
    pc.record(BROKEN[name])
    assert pc.run() == "ok", pc.done.stdout + pc.done.stderr + "\n".join(pc.log())
    record = pc.read()
    assert {key: record[key] for key in ("status", "device_id", "version", "sha256", "parser_sha256", "release_manifest_sha256")} == {
        "status": "installed", "device_id": DEVICE, **{key: pc.offer[key] for key in (
            "version", "sha256", "parser_sha256", "release_manifest_sha256")}}
    assert record["update_result"] == "current" and "reason" not in record and "user" not in record
    assert "ASKED_FOR=" + DEVICE in pc.done.stdout
    assert "step=record result=install_record_restored exception=none" in pc.log()


def test_after_a_restore_a_newer_release_is_offered_as_on_any_other_pc(pc):
    pc.offer.update(version=NEXT, sha256="b" * 64)
    assert pc.run() == "ok", pc.done.stdout + pc.done.stderr
    assert (pc.read()["version"], pc.read()["update_result"], pc.read()["update_available_version"]) == (VERSION, "available", NEXT)


def test_a_good_record_is_used_as_it_is(pc):
    good = {"status": "installed", "device_id": "recorded-device", "version": VERSION, "user": "PC\\사용자",
            **{key: pc.offer[key] for key in ("sha256", "parser_sha256", "release_manifest_sha256")}}
    pc.record(json.dumps(good, ensure_ascii=False))
    assert pc.run() == "ok", pc.done.stdout + pc.done.stderr
    assert pc.read() == {**good, "auto_update": False, "update_result": "current"}
    assert not [line for line in pc.log() if "step=record" in line]


def _helper(pc): (pc.folder / HELPER).write_bytes(b"another program")
def _parser(pc): (pc.folder / PARSER).write_bytes(b"another parser")
def _no_parser(pc): (pc.folder / PARSER).unlink()
def _no_manifest(pc): (pc.folder / MANIFEST).unlink()
def _task_device(pc): pc.arguments = '--secret-file "<folder>\\helper.secret"'
def _task_secret(pc): pc.arguments = pc.arguments.replace("<folder>", "C:\\elsewhere")
def _task_more(pc): pc.arguments += " --more"
def _open_transaction(pc): (pc.root / "updater" / "pending.json").write_text("{}", encoding="utf-8")


def _manifest(pc):
    text = (pc.folder / MANIFEST).read_text(encoding="utf-8")
    (pc.folder / MANIFEST).write_text(text.replace(VERSION, "latest"), encoding="utf-8")


@pytest.mark.parametrize("change", [_helper, _parser, _no_parser, _manifest, _no_manifest, _task_device, _task_secret,
                                    _task_more, _open_transaction], ids=lambda change: change.__name__.strip("_"))
def test_one_thing_that_does_not_match_stops_the_run_as_before(pc, change):
    change(pc)
    assert pc.run() == "error:invalid_install_record", pc.done.stdout + pc.done.stderr
    record = pc.read()
    assert {key: record[key] for key in TEST_VALUES} == TEST_VALUES
    assert record["update_failed_error"] == "invalid_install_record" and "ASKED_FOR=" not in pc.done.stdout
    assert not any("install_record_restored" in line for line in pc.log())


@pytest.mark.parametrize("name", [HELPER, PARSER, MANIFEST, RECORD, "."])
def test_a_file_or_folder_other_accounts_can_change_is_never_trusted_for_a_restore(pc, name):
    pc.loose = name
    assert pc.run() == ("error:invalid_install_record" if name in (PARSER, MANIFEST) else "error:unsafe_write_access")
    assert pc.read()["status"] == "not_installed" and "ASKED_FOR=" not in pc.done.stdout
    assert not any("install_record_restored" in line for line in pc.log())

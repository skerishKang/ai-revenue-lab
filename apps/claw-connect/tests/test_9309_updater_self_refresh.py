"""#9309 - the installed updater replaces its own script by the pinned file the server names.

Only when the helper-version answer names one (the server leaves it out unless its switch is on). The file is
downloaded from the release host, must hash to exactly the pinned SHA-256 and only then replaces the installed
copy; any refusal leaves the script as it is and the rest of the run goes on. Real Windows PowerShell, with the
network, the scheduler and the ACL calls replaced by fixtures.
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

BASE = "https://downloads.padiem.net/pc-helper-updater/"
OLD = "old updater script\n"
NEW = "new updater script\n"


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


_DRIVER = r'''
param([string]$Source,[string]$TestRoot,[string]$ConfigPath)
$ErrorActionPreference = 'Stop'
. $Source -LibraryOnly
$cfg = Get-Content -LiteralPath $ConfigPath -Raw | ConvertFrom-Json
$script:Root = $TestRoot
$script:LogPath = Join-Path $TestRoot 'updater.log'
$script:ScriptFile = Join-Path $TestRoot 'installed-update.ps1'
$script:Urls = New-Object System.Collections.ArrayList
function Assert-Locked { param($path,[switch]$Private) }
function Get-UpdateAcl { param($path) 'acl' }
function Test-UpdateAcl { param($path,$sddl) $true }
function Set-UpdateAcl { param($path,$sddl) }
function Get-SelfPath { if ($cfg.selfPath -eq 'installed') { $script:ScriptFile } elseif ($cfg.selfPath -eq 'other') { Join-Path $TestRoot 'run-from-elsewhere.ps1' } else { $null } }
function Get-Manifest { param($deviceId) $cfg.manifest }
function Invoke-HelperUpdate { [IO.File]::WriteAllText((Join-Path $TestRoot 'helper-update-ran.txt'),'x') }
function Receive-UpdateFile {
    param($url,$hostName,$path,$maxBytes,$deviceId)
    [void]$script:Urls.Add($url)
    if ($cfg.download -eq 'fail') { throw 'download_failed_fixture' }
    [IO.File]::WriteAllText($path, [string]$cfg.served)
}
try { Invoke-UpdateRun; Write-Output 'RESULT=ok' } catch { Write-Output ('RESULT=error:' + $_.Exception.Message) }
Write-Output ('URLS=' + ($script:Urls -join ','))
'''


class Box:
    def __init__(self, tmp_path):
        self.root = tmp_path
        (tmp_path / "source.ps1").write_text(sandboxed_updater(UPDATER["helper_update_script"]()), encoding="utf-8")
        (tmp_path / "driver.ps1").write_text(_DRIVER, encoding="utf-8")
        (tmp_path / "installed-update.ps1").write_bytes(OLD.encode("utf-8"))

    def run(self, *, pin=None, url=None, served=NEW, self_path="installed", download="ok", fields=True):
        manifest = {"version": "0.3.0-rc5", "sha256": "a" * 64, "min_supported_version": "0.3.0-rc1",
                    "download_url": BASE.replace("pc-helper-updater", "pc-helper") + "0.3.0-rc5/padiem-user-helper.exe"}
        if fields:
            pin = sha(NEW) if pin is None else pin
            manifest.update(updater_sha256=pin, updater_url=BASE + pin + "/update.ps1" if url is None else url)
        config = self.root / "config.json"
        config.write_text(json.dumps({"manifest": manifest, "served": served, "selfPath": self_path,
                                      "download": download}), encoding="utf-8")
        done = subprocess.run(
            [shutil.which("powershell.exe"), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
             str(self.root / "driver.ps1"), "-Source", str(self.root / "source.ps1"), "-TestRoot", str(self.root),
             "-ConfigPath", str(config)],
            env={k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"},
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
        out = {line.split("=", 1)[0]: line.split("=", 1)[1] for line in done.stdout.splitlines() if "=" in line}
        out["_raw"] = done.stdout + done.stderr
        return out

    def script(self):
        return (self.root / "installed-update.ps1").read_bytes().decode("utf-8")

    def log(self):
        path = self.root / "updater.log"
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def helper_update_ran(self):
        return (self.root / "helper-update-ran.txt").exists()


@pytest.fixture()
def box(tmp_path):
    return Box(tmp_path)


def test_the_installed_script_is_replaced_by_the_pinned_file(box):
    out = box.run()
    assert out["RESULT"] == "ok", out["_raw"]
    assert box.script() == NEW
    assert out["URLS"] == BASE + sha(NEW) + "/update.ps1"
    assert f"step=self result=updater_refreshed exception=none new={sha(NEW)} old={sha(OLD)}" in box.log()
    assert box.helper_update_ran()
    assert not (box.root / "update.refresh").exists() and not (box.root / "installed-update.ps1.stage").exists()


def test_a_script_that_already_is_the_pinned_file_is_not_downloaded_again(box):
    (box.root / "installed-update.ps1").write_bytes(NEW.encode("utf-8"))
    out = box.run()
    assert out["RESULT"] == "ok" and out["URLS"] == ""
    assert box.script() == NEW and "updater_refreshed" not in box.log()


def test_bytes_that_are_not_the_pinned_file_leave_the_script_and_the_run_goes_on(box):
    out = box.run(served="something else\n")
    assert out["RESULT"] == "ok", out["_raw"]
    assert box.script() == OLD
    assert "step=self result=updater_sha_mismatch" in box.log()
    assert box.helper_update_ran()
    assert not (box.root / "update.refresh").exists()


def test_a_download_that_fails_leaves_the_script_and_the_run_goes_on(box):
    out = box.run(download="fail")
    assert out["RESULT"] == "ok" and box.script() == OLD and box.helper_update_ran()
    assert "step=self result=download_failed_fixture" in box.log() or "step=self result=unexpected" in box.log()


@pytest.mark.parametrize("url", [
    "https://example.test/pc-helper-updater/" + sha(NEW) + "/update.ps1",
    BASE + sha(NEW) + "/update.ps1?x=1",
    BASE + "f" * 64 + "/update.ps1",
    "http://downloads.padiem.net/pc-helper-updater/" + sha(NEW) + "/update.ps1",
])
def test_a_pin_whose_address_is_not_the_content_addressed_one_is_refused(box, url):
    out = box.run(url=url)
    assert out["RESULT"] == "ok" and out["URLS"] == "" and box.script() == OLD
    assert "step=self result=invalid_updater_pin" in box.log()
    assert box.helper_update_ran()


@pytest.mark.parametrize("pin", ["A" * 64, "g" * 64, "a" * 63])
def test_a_pin_that_is_not_64_lowercase_hex_is_refused(box, pin):
    out = box.run(pin=pin, url=BASE + pin + "/update.ps1")
    assert out["URLS"] == "" and box.script() == OLD and "step=self result=invalid_updater_pin" in box.log()


def test_a_copy_run_from_anywhere_else_never_replaces_the_installed_script(box):
    out = box.run(self_path="other")
    assert out["RESULT"] == "ok" and out["URLS"] == "" and box.script() == OLD
    assert box.helper_update_ran()


def test_an_answer_without_a_pin_changes_nothing(box):
    out = box.run(fields=False)
    assert out["RESULT"] == "ok" and out["URLS"] == "" and box.script() == OLD
    assert box.helper_update_ran()

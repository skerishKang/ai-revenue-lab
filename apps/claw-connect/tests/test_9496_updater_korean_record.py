"""#9496 - the pinned updater reads and rewrites its install record and journal as UTF-8 (real Windows PowerShell 5.1).

Every writer of ``helper-status.json`` writes UTF-8 without a byte order mark and keeps Korean text as it is. Windows
PowerShell 5.1 reads a file without a mark in the system ANSI code page, so the updater used to break on a record that
holds a Korean Windows account name or a Korean share folder name (and, on a machine whose code page still parsed the
bytes, wrote the wrongly decoded text back). The assertions compare code points, so they do not depend on the code page
of the machine that runs them. The network, the scheduler and the ACL calls are replaced by fixtures.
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

BACKSLASH = chr(92)
ACCOUNT = "PC-FIXTURE" + BACKSLASH + chr(0xD64D) + chr(0xAE38) + chr(0xB3D9)
SHARE = BACKSLASH + BACKSLASH + "PC-FIXTURE" + BACKSLASH + chr(0xACF5) + chr(0xC720) + chr(0xC790) + chr(0xB8CC)
MARK = bytes([0xEF, 0xBB, 0xBF])
RECORD = {"status": "installed", "sha256": "a" * 64, "device_id": "dev-fixture-0001", "version": "0.3.0-rc2"}

_DRIVER = r'''
param([string]$Source,[string]$TestRoot,[string]$Case)
$ErrorActionPreference = 'Stop'
. $Source -LibraryOnly
$script:Root = $TestRoot
$script:Status = Join-Path $TestRoot 'helper-status.json'
$script:Journal = Join-Path $TestRoot 'pending.json'
$script:LogPath = Join-Path $TestRoot 'updater.log'
function Assert-Locked { param($path,[switch]$Private) }
function Get-UpdateAcl { param($path) 'acl' }
function Test-UpdateAcl { param($path,$sddl) $true }
function Set-UpdateAcl { param($path,$sddl) }
function Show-Text($text) { (([int[]][char[]][string]$text) | ForEach-Object { '{0:X4}' -f $_ }) -join ',' }
try {
    if ($Case -eq 'status') {
        $s = Read-UpdateStatus -Recover
        Write-Output ('USER=' + (Show-Text $s.user)); Write-Output ('SHARE=' + (Show-Text $s.share_candidates[0]))
    } elseif ($Case -eq 'journal') {
        $j = Read-UpdateRecord $script:Journal 'update_journal'
        Write-Output ('USER=' + (Show-Text $j.old.user)); Write-Output ('SHARE=' + (Show-Text $j.old.share_candidates[0]))
    } elseif ($Case -eq 'note') {
        Set-RunNote 'log_unwritable'
    } elseif ($Case -eq 'failure') {
        Set-RunFailure 'hash' 'hash_mismatch'
    }
    Write-Output 'RESULT=ok'
} catch { Write-Output ('RESULT=error:' + $_.Exception.Message) }
'''


def record(user=ACCOUNT, share=SHARE):
    return {**RECORD, "user": user, "share_candidates": [share]}


def encode(value) -> bytes:
    return (json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")


def codepoints(text: str) -> str:
    return ",".join("%04X" % ord(char) for char in text)


class Box:
    def __init__(self, tmp_path):
        self.root = tmp_path
        (tmp_path / "source.ps1").write_bytes(MARK + sandboxed_updater(UPDATER["helper_update_script"]()).encode("utf-8"))
        (tmp_path / "driver.ps1").write_text(_DRIVER, encoding="ascii")

    def run(self, case, *, status=None, journal=None):
        if status is not None:
            (self.root / "helper-status.json").write_bytes(status)
        if journal is not None:
            (self.root / "pending.json").write_bytes(journal)
        done = subprocess.run(
            [shutil.which("powershell.exe"), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
             str(self.root / "driver.ps1"), "-Source", str(self.root / "source.ps1"), "-TestRoot", str(self.root),
             "-Case", case],
            env={k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"},
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
        return {line.split("=", 1)[0]: line.split("=", 1)[1] for line in done.stdout.splitlines() if "=" in line}

    def status_file(self):
        return (self.root / "helper-status.json").read_bytes()


@pytest.fixture()
def box(tmp_path):
    return Box(tmp_path)


@pytest.mark.parametrize("mark", [b"", MARK], ids=["without_a_mark", "with_a_mark"])
def test_the_install_record_keeps_a_korean_account_and_share_name(box, mark):
    out = box.run("status", status=mark + encode(record()))
    assert out["RESULT"] == "ok", out
    assert out["USER"] == codepoints(ACCOUNT) and out["SHARE"] == codepoints(SHARE)


@pytest.mark.parametrize("mark", [b"", MARK], ids=["without_a_mark", "with_a_mark"])
def test_the_pending_journal_keeps_a_korean_account_and_share_name(box, mark):
    journal = {"old": record(), "next": record(), "acl": "fixture", "repair": None}
    out = box.run("journal", journal=mark + encode(journal))
    assert out["RESULT"] == "ok", out
    assert out["USER"] == codepoints(ACCOUNT) and out["SHARE"] == codepoints(SHARE)


@pytest.mark.parametrize("mark", [b"", MARK], ids=["without_a_mark", "with_a_mark"])
@pytest.mark.parametrize(("case", "fields"), [
    ("note", {"update_run_note": "log_unwritable"}),
    ("failure", {"update_result": "run_failed", "update_failed_step": "hash", "update_failed_error": "hash_mismatch"}),
])
def test_a_rewritten_record_keeps_its_text_and_is_written_without_a_mark(box, case, fields, mark):
    out = box.run(case, status=mark + encode(record()))
    assert out["RESULT"] == "ok", out
    written = box.status_file()
    assert not written.startswith(MARK)
    saved = json.loads(written.decode("utf-8"))
    assert saved["user"] == ACCOUNT and saved["share_candidates"] == [SHARE]
    assert all(saved[key] == value for key, value in fields.items())


@pytest.mark.parametrize(("payload", "word"), [
    (b"", "empty"),
    (b"  " + bytes([13, 10]), "empty"),
    (("{\"status\":\"installed\",\"user\":\"" + chr(0xD64D) + chr(0xAE38) + "\"}").encode("cp949"), "encoding"),
    (encode(record()).decode("utf-8").encode("utf-16-le"), "encoding"),
    (encode(record()) + bytes(8), "encoding"),
    (encode(record())[:40], "truncated"),
    (b"{\"status\":}", "unreadable"),
], ids=["empty", "blank", "cp949_bytes", "utf16_without_mark", "nul_padded", "cut_off", "not_json"])
def test_an_unreadable_record_or_journal_is_told_by_one_word_that_says_why(box, payload, word):
    status = box.run("status", status=payload)
    assert status["RESULT"] == "error:install_record_" + word, status
    journal = box.run("journal", journal=payload)
    assert journal["RESULT"] == "error:update_journal_" + word, journal


def test_a_record_of_the_wrong_shape_keeps_its_old_word(box):
    out = box.run("status", status=encode({**record(), "status": "pending"}))
    assert out["RESULT"] == "error:invalid_install_record"

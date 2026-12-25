"""#9496: the pinned updater reads its install record and journal as UTF-8, on real Windows PowerShell 5.1.

The first production receipt of the self-heal lane said ``unexpected_argumentexception_305_convertfromjson``: the old
pinned script (``dc7336512079...``) read ``helper-status.json`` with ``Get-Content -Raw`` and no ``-Encoding``. Windows
PowerShell 5.1 reads a file without a byte order mark in the system ANSI code page (cp949 on a Korean PC), and every
writer of the record writes UTF-8 without a mark, so Korean text in it (a Windows account name, a share name) broke the
JSON. The pinned script now reads the record through ``Read-UpdateRecord``, which names UTF-8 and tells an unreadable
record by one fixed word.

These tests drive the real script's functions with the real catch block of the fixed command. PowerShell 7 reads UTF-8
by default, which is why a check made there passes.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from app.pc_helper_registration import (
    SOURCE_SHA256, parse_receipt, parse_refresh_detail, registration_command,
)
from app.pc_helper_update import helper_update_script

POWERSHELL_5 = shutil.which("powershell.exe") if sys.platform == "win32" else None
pytestmark = pytest.mark.skipif(not POWERSHELL_5, reason="Windows PowerShell 5.1 is needed")
#: What production printed for the first self-heal attempt, with the pin before this change.
OBSERVED_BEFORE = "unexpected_argumentexception_305_convertfromjson"
BS = chr(92)
ACCOUNT = "PC-FIXTURE" + BS + chr(0xD64D) + chr(0xAE38) + chr(0xB3D9)
SHARE = BS + BS + "PC-FIXTURE" + BS + chr(0xACF5) + chr(0xC720) + chr(0xC790) + chr(0xB8CC)
RECORD = {"status": "installed", "sha256": "a" * 64, "device_id": "dev-fixture-0001", "version": "0.3.0-rc2"}


def _catch_block() -> str:
    command = registration_command()
    return command[command.index("}catch{Write-Output 'PADIEM_HELPER_REFRESH:failed:registration_failed'") + 1:]


_HEAD = ("param([string]$Source,[string]$StatusPath)\r\n& {$ErrorActionPreference='Stop'\r\n"
         ". $Source -LibraryOnly\r\n$script:Status = $StatusPath\r\n"
         "function Assert-Locked { param($path,[switch]$Private) }\r\n"
         "function Show-Text($text) { (([int[]][char[]][string]$text) | ForEach-Object { '{0:X4}' -f $_ }) -join ',' }\r\n"
         "try{\r\n")
_READ = ("$s = Read-UpdateStatus -Recover\r\nWrite-Output 'RESULT=read_ok'\r\n"
         "Write-Output ('USER=' + (Show-Text $s.user))\r\nWrite-Output ('SHARE=' + (Show-Text $s.share_candidates[0]))\r\n")
_DRIVER = _HEAD + _READ + "}" + _catch_block()
_SWEEP = ("param([string]$Source,[string]$StatusPath)\r\n$ErrorActionPreference='Stop'\r\n. $Source -LibraryOnly\r\n"
          "$script:Status = $StatusPath\r\nfunction Assert-Locked { param($path,[switch]$Private) }\r\n"
          "$utf8 = New-Object Text.UTF8Encoding($false); $failed = 0; $tested = 0\r\n"
          "foreach ($cp in 0xAC00..0xD7A3) {\r\n  if (($cp % 37) -ne 0) { continue }\r\n"
          "  $json = '{\"status\":\"installed\",\"sha256\":\"' + ('a' * 64) + '\",\"device_id\":\"dev-1\",\"user\":\"PC' + [char]92 + [char]92 + [char]$cp + '\"}'\r\n"
          "  [IO.File]::WriteAllBytes($StatusPath, $utf8.GetBytes($json)); $tested++\r\n"
          "  try { $s = Read-UpdateStatus -Recover; if ($s.user -ne ('PC' + [char]92 + [char]$cp)) { $failed++ } } catch { $failed++ }\r\n}\r\n"
          "Write-Output ('TESTED=' + $tested + ' FAILED=' + $failed)\r\n")


def _record(user, share=SHARE) -> bytes:
    return (json.dumps({**RECORD, "user": user, "share_candidates": [share]}, ensure_ascii=False,
                       separators=(",", ":")) + "\n").encode("utf-8")


def _codepoints(text: str) -> str:
    return ",".join("%04X" % ord(char) for char in text)


def _source() -> str:
    """The updater as a test may run it: its places beside the script and its tasks under stand-in names
    (apps/claw-connect/tests/_support, which the tests' conftest loads by its path)."""
    from install_sandbox import sandboxed_updater

    return sandboxed_updater(helper_update_script())


def _run(tmp_path: Path, payload: bytes, driver: str = _DRIVER) -> str:
    (tmp_path / "source.ps1").write_bytes(b"\xef\xbb\xbf" + _source().encode("utf-8"))
    (tmp_path / "driver.ps1").write_text(driver, encoding="ascii")
    status = tmp_path / "helper-status.json"
    status.write_bytes(payload)
    done = subprocess.run(
        [POWERSHELL_5, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
         str(tmp_path / "driver.ps1"), "-Source", str(tmp_path / "source.ps1"), "-StatusPath", str(status)],
        capture_output=True, text=True, timeout=180, check=False)
    return done.stdout


def _throw_line(word: str) -> int:
    lines = _source().splitlines()
    return next(number for number, text in enumerate(lines, 1) if "throw ($name + '_" + word + "')" in text)


def test_the_install_record_and_the_journal_are_read_as_utf_8():
    script = helper_update_script()
    assert hashlib.sha256(script.encode("utf-8")).hexdigest() == SOURCE_SHA256
    reads = [line for line in script.splitlines() if "Get-Content" in line and ("$script:Status" in line
             or "$script:Journal" in line or "$path -Raw" in line and "$text" in line)]
    assert reads and all("-Encoding UTF8" in line for line in reads), reads
    calls = [line for line in script.splitlines() if "Read-UpdateRecord " in line and not line.startswith("function")]
    assert sorted(line.split("Read-UpdateRecord ", 1)[1] for line in calls) == [
        "$script:Journal 'update_journal'", "$script:Status 'install_record'",
        "$script:Status 'install_record'", "$script:Status 'install_record'"]
    # The fixed command itself has no ConvertFrom-Json and no second line: a location in a receipt is in update.ps1.
    assert "ConvertFrom-Json" not in registration_command() and "\n" not in registration_command()


@pytest.mark.parametrize("mark", [False, True], ids=["without_a_mark", "with_a_mark"])
@pytest.mark.parametrize("name", ["ascii", "korean"])
def test_a_record_is_read_with_its_text_intact(tmp_path, name, mark):
    user, share = ("PC-FIXTURE" + BS + "user", BS + BS + "PC-FIXTURE" + BS + "docs") if name == "ascii" else (ACCOUNT, SHARE)
    out = _run(tmp_path, (b"\xef\xbb\xbf" if mark else b"") + _record(user, share))
    assert "RESULT=read_ok" in out, out
    assert "USER=" + _codepoints(user) in out and "SHARE=" + _codepoints(share) in out


def test_the_failure_the_first_production_receipt_reported_does_not_happen_any_more(tmp_path):
    out = _run(tmp_path, _record(ACCOUNT))
    assert "RESULT=read_ok" in out and OBSERVED_BEFORE not in out and "REFRESH_DETAIL" not in out


def test_korean_text_in_the_record_is_read_for_a_sample_of_all_syllables(tmp_path):
    out = _run(tmp_path, _record(ACCOUNT), _SWEEP)
    assert "FAILED=0" in out and "TESTED=" in out and "TESTED=0" not in out, out


_CP949_RECORD = ("{\"status\":\"installed\",\"user\":\"" + chr(0xD64D) + chr(0xAE38) + chr(0xB3D9) + "\"}").encode("cp949")


@pytest.mark.parametrize(("payload", "word"), [
    (b"", "empty"), (b"  " + bytes([13, 10]), "empty"),
    (_CP949_RECORD, "encoding"),
    (_record(ACCOUNT).decode("utf-8").encode("utf-16-le"), "encoding"),
    (_record(ACCOUNT) + b"\x00" * 8, "encoding"),
    (_record(ACCOUNT)[:40], "truncated"),
    (b"{\"status\":}", "unreadable"),
], ids=["empty", "blank", "cp949_bytes", "utf16_without_mark", "nul_padded", "cut_off", "not_json"])
def test_an_unreadable_record_is_told_by_one_word_that_says_why(tmp_path, payload, word):
    out = _run(tmp_path, payload)
    assert parse_receipt(out) == {"action": "failed", "reason": "registration_failed"}
    assert parse_refresh_detail(out) == "install_record_%s_%d_" % (word, _throw_line(word))


def test_a_record_of_the_wrong_shape_keeps_its_old_word(tmp_path):
    out = _run(tmp_path, json.dumps({**RECORD, "status": "pending"}).encode("utf-8"))
    assert parse_refresh_detail(out).startswith("invalid_install_record_")


@pytest.mark.parametrize(("user", "kept"), [("SYSTEM", True), ("%USERNAME%", False), ("", False)])
def test_the_new_owner_check_of_the_fixed_command_runs_on_windows_powershell_5_1(user, kept):
    """The #9496 SYSTEM-owner judgement runs on 5.1 and treats a foreign task as missing."""
    command = registration_command()
    start = command.index("if($task){$sys=$false;")
    fragment = command[start:command.index("$task=$null}};", start) + len("$task=$null}};")]
    script = ("$id='" + user + "'; if($id -eq '%USERNAME%'){$id=$env:USERNAME}; "
              "$task=[pscustomobject]@{Principal=[pscustomobject]@{UserId=$id}}; " + fragment +
              " Write-Output ('kept=' + [bool]$task)")
    out = subprocess.run([POWERSHELL_5, "-NoProfile", "-NonInteractive", "-Command", script],
                         capture_output=True, text=True, timeout=60, check=False).stdout
    assert out.strip() == f"kept={kept}"

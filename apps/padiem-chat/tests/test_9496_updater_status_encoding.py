"""#9496 follow-up: the first production receipt of the self-heal lane, reproduced on real Windows PowerShell 5.1.

The receipt said ``unexpected_argumentexception_305_convertfromjson``. Line 305 of the fixed update.ps1 (the file the
pinned SHA-256 names) is the install-record read in ``Read-UpdateStatus``: ``Get-Content -Raw | ConvertFrom-Json``
without ``-Encoding``. Windows PowerShell 5.1 reads a file without a byte order mark in the system ANSI code page; every
writer of helper-status.json writes UTF-8 without a mark, so Korean text in it (a Windows account name, a share name) is
decoded wrongly, a closing quote is swallowed and the record is no longer JSON.

These tests drive the real script's function with the real catch block of the fixed command. PowerShell 7 reads UTF-8
by default, which is why a check made there passes.
"""
from __future__ import annotations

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
#: What production printed for the first self-heal attempt.
OBSERVED = "unexpected_argumentexception_305_convertfromjson"


def _ansi_code_page() -> int:
    import ctypes

    return int(ctypes.windll.kernel32.GetACP())


korean_ansi = pytest.mark.skipif(
    sys.platform != "win32" or _ansi_code_page() != 949,
    reason="the defect needs a Korean (cp949) ANSI code page, as on the target PCs")


def _catch_block() -> str:
    command = registration_command()
    return command[command.index("}catch{Write-Output 'PADIEM_HELPER_REFRESH:failed:registration_failed'") + 1:]


_DRIVER = ("param([string]$Source,[string]$StatusPath)\r\n& {$ErrorActionPreference='Stop'\r\n"
           ". $Source -LibraryOnly\r\n$script:Status = $StatusPath\r\n"
           "function Assert-Locked { param($path,[switch]$Private) }\r\n"
           "try{\r\n[void](Read-UpdateStatus -Recover)\r\nWrite-Output 'RESULT=read_ok'\r\n}" + _catch_block())

RECORD = {"status": "installed", "sha256": "a" * 64, "device_id": "dev-fixture-0001", "version": "0.3.0-rc2"}


def _record(user):
    return json.dumps({**RECORD, "user": user}, ensure_ascii=False, separators=(",", ":")) + "\n"


def _run(tmp_path: Path, payload: bytes) -> str:
    (tmp_path / "source.ps1").write_bytes(b"\xef\xbb\xbf" + helper_update_script().encode("utf-8"))
    (tmp_path / "driver.ps1").write_text(_DRIVER, encoding="ascii")
    status = tmp_path / "helper-status.json"
    status.write_bytes(payload)
    done = subprocess.run(
        [POWERSHELL_5, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
         str(tmp_path / "driver.ps1"), "-Source", str(tmp_path / "source.ps1"), "-StatusPath", str(status)],
        capture_output=True, text=True, timeout=120, check=False)
    return done.stdout


def test_line_305_of_the_pinned_script_is_the_install_record_read():
    script = helper_update_script()
    assert __import__("hashlib").sha256(script.encode("utf-8")).hexdigest() == SOURCE_SHA256
    lines = script.splitlines()
    assert lines[300].startswith("function Read-UpdateStatus")
    assert lines[304] == "$s = Get-Content -LiteralPath $script:Status -Raw | ConvertFrom-Json"
    assert "-Encoding" not in lines[304]
    # The fixed command itself has no ConvertFrom-Json and no second line: the location is in update.ps1.
    assert "ConvertFrom-Json" not in registration_command() and "\n" not in registration_command()


@pytest.mark.parametrize("name", ["ascii", "korean_with_byte_order_mark"])
def test_a_status_windows_powershell_decodes_correctly_is_read(tmp_path, name):
    body = _record("PC-FIXTURE\\user" if name == "ascii" else "PC-FIXTURE\\" + chr(0xD64D) + chr(0xAE38) + chr(0xB3D9))
    payload = body.encode("utf-8")
    if name != "ascii":
        payload = b"\xef\xbb\xbf" + payload
    assert "RESULT=read_ok" in _run(tmp_path, payload)


@korean_ansi
def test_the_observed_production_receipt_is_reproduced_by_a_status_without_a_mark_that_holds_korean_text(tmp_path):
    """Characterises the defect in the pinned script. It stops being true, on purpose, with the pin refresh that fixes it."""
    out = _run(tmp_path, _record("PC-FIXTURE\\" + chr(0xD64D) + chr(0xAE38) + chr(0xB3D9)).encode("utf-8"))
    assert parse_receipt(out) == {"action": "failed", "reason": "registration_failed"}
    assert parse_refresh_detail(out) == OBSERVED
    assert "RESULT=read_ok" not in out and chr(0xD64D) not in out


@korean_ansi
@pytest.mark.xfail(strict=True, reason=(
    "#9496: the pinned update.ps1 reads helper-status.json in the ANSI code page. Remove this marker, and the test above, "
    "with the pin refresh that reads it as UTF-8"))
def test_a_status_without_a_mark_that_holds_korean_text_is_read_by_the_fixed_updater(tmp_path):
    out = _run(tmp_path, _record("PC-FIXTURE\\" + chr(0xD64D) + chr(0xAE38) + chr(0xB3D9)).encode("utf-8"))
    assert "RESULT=read_ok" in out


@pytest.mark.parametrize(("user", "kept"), [("SYSTEM", True), ("%USERNAME%", False), ("", False)])
def test_the_new_owner_check_of_the_fixed_command_runs_on_windows_powershell_5_1(user, kept):
    """The #9496 SYSTEM-owner judgement is not what failed: it runs on 5.1 and treats a foreign task as missing."""
    command = registration_command()
    start = command.index("if($task){$sys=$false;")
    fragment = command[start:command.index("$task=$null}};", start) + len("$task=$null}};")]
    script = ("$id='" + user + "'; if($id -eq '%USERNAME%'){$id=$env:USERNAME}; "
              "$task=[pscustomobject]@{Principal=[pscustomobject]@{UserId=$id}}; " + fragment +
              " Write-Output ('kept=' + [bool]$task)")
    out = subprocess.run([POWERSHELL_5, "-NoProfile", "-NonInteractive", "-Command", script],
                         capture_output=True, text=True, timeout=60, check=False).stdout
    assert out.strip() == f"kept={kept}"

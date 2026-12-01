"""PC writes keep the request bytes; a new .ps1 with Korean text gets its BOM and verifies on disk."""
from __future__ import annotations

import base64
import codecs
import hashlib
import json
import shutil
import subprocess

import pytest

from padiem_ai_core.pc_action_verification import verify_pc_action

from app.oracle_mesh_engine_files import _file_write_content
from app.oracle_mesh_pc_write import PC_WRITE_ACCOUNT_PREFIX, _pc_write_command

POWERSHELL = shutil.which("powershell.exe")
SCRIPT = "Write-Output '\ud55c\uae00 \ud14c\uc2a4\ud2b8'\r\n"
VERIFIED_LABEL = "\uac80\uc99d\ub428"
#: Prints the code point of every character of the Korean literal. The answer is
#: plain ASCII, so no console code page can change it: only how PowerShell read
#: the script file can.
CODE_POINT_SCRIPT = (
    "$s = '\ud55c\uae00 \ud14c\uc2a4\ud2b8'\r\n"
    "($s.ToCharArray() | ForEach-Object { [int]$_ }) -join ','\r\n"
)


def _write(tmp_path, name, content, *, append=False):
    root = str(tmp_path)
    target = tmp_path / name
    expected = {}
    content_b64, append, error = _file_write_content(
        {"op": "write", "path": name, "content": content, "append": append}, expected,
    )
    assert error is None
    command = _pc_write_command(
        op="write", root=root, target=str(target),
        backup_dir=str(tmp_path / "backup"), relative=name,
        content_b64=content_b64, append=append,
    )
    source = tmp_path / "write-request.ps1"
    source.write_text(command, encoding="utf-8-sig")
    result = subprocess.run(
        [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(source)],
        capture_output=True, check=True, timeout=20,
    )
    headers = [line[len(PC_WRITE_ACCOUNT_PREFIX):]
               for line in result.stdout.decode("utf-8-sig").splitlines()
               if line.startswith(PC_WRITE_ACCOUNT_PREFIX)]
    assert len(headers) == 1
    return json.loads(base64.b64decode(headers[0])), expected


def _verdicts(name, content, account, expected, *, append=False):
    """Both ways the verifier learns what was requested: pinned job metadata, or the text."""
    common = {"operation": "write", "path": name, "account": account, "state": "done",
              "termination": "no_exit_code", "exit_code": None}
    pinned = verify_pc_action(extra={}, expected_content=expected, **common)
    from_text = verify_pc_action(
        extra={"content": content, **({"append": True} if append else {})}, **common,
    )
    return pinned, from_text


@pytest.mark.skipif(not POWERSHELL, reason="Windows PowerShell required")
@pytest.mark.parametrize(("name", "content", "existing", "append", "bom"), [
    ("script.ps1", SCRIPT, None, False, True),
    ("SCRIPT.PS1", SCRIPT, None, False, True),
    ("script.ps1", "Write-Output 'ascii'\n", None, False, False),
    ("notes.md", "\ud55c\uae00 \uba54\ubaa8\r\n", None, False, False),
    ("script.ps1", "\ufeff" + SCRIPT, None, False, False),
    ("script.ps1", SCRIPT, codecs.BOM_UTF8 + b"old\r\n", False, True),
    ("script.ps1", SCRIPT, b"old\r\n", False, True),
    ("script.ps1", SCRIPT, codecs.BOM_UTF8 + b"old\r\n", True, False),
], ids=["new-script", "upper-case-extension", "ascii-script", "markdown", "explicit-bom",
        "overwrite-bom-file", "overwrite-plain-file", "append"])
def test_pc_write_matches_the_intended_bytes_and_readback(tmp_path, name, content, existing, append, bom):
    target = tmp_path / name
    if existing is not None:
        target.write_bytes(existing)
    account, expected = _write(tmp_path, name, content, append=append)
    assert account["ok"] is True, account["reason"]
    requested = content.encode("utf-8")
    written = codecs.BOM_UTF8 + requested if bom else requested
    intended = existing + requested if append else written
    assert target.read_bytes() == intended
    assert account["bytes"] == len(intended)
    assert account["verification"]["target_sha256"] == hashlib.sha256(intended).hexdigest()
    assert expected["expected_bytes"] == len(written)
    assert expected["expected_sha256"] == hashlib.sha256(written).hexdigest()
    for verdict in _verdicts(name, content, account, expected, append=append):
        assert verdict["status"] == "verified" and verdict["reason"] == "postconditions_match"
        assert verdict["label"] == VERIFIED_LABEL
    if existing is not None:
        (backup,) = (tmp_path / "backup").iterdir()
        assert backup.read_bytes() == existing


@pytest.mark.skipif(not POWERSHELL, reason="Windows PowerShell required")
def test_a_new_korean_ps1_runs_under_windows_powershell_5_and_verifies(tmp_path):
    account, expected = _write(tmp_path, "korean.ps1", CODE_POINT_SCRIPT)
    assert account["ok"] is True, account["reason"]
    for verdict in _verdicts("korean.ps1", CODE_POINT_SCRIPT, account, expected):
        assert verdict["status"] == "verified" and verdict["label"] == VERIFIED_LABEL
    ran = subprocess.run(
        [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-File", str(tmp_path / "korean.ps1")],
        capture_output=True, check=True, timeout=20,
    )
    answer = ran.stdout.decode("ascii").strip()
    assert answer == ",".join(str(ord(ch)) for ch in "\ud55c\uae00 \ud14c\uc2a4\ud2b8")


def test_a_plain_ascii_or_other_type_write_is_not_given_a_bom():
    for path, text in (("a.ps1", "Write-Output 1\r\n"), ("a.txt", "\ud55c\uae00"), ("a.md", "\ud55c")):
        expected = {}
        content_b64, _, error = _file_write_content(
            {"op": "write", "path": path, "content": text}, expected,
        )
        assert error is None
        assert base64.b64decode(content_b64) == text.encode("utf-8")
        assert expected["expected_sha256"] == hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_write_command_carries_only_the_utf8_bytes_supplied_by_the_caller():
    payload = base64.b64encode(SCRIPT.encode("utf-8")).decode("ascii")
    command = _pc_write_command(
        op="write", root="C:/fixture", target="C:/fixture/script.ps1",
        backup_dir="C:/fixture/backup", relative="script.ps1", content_b64=payload,
    )
    assert f"$payload = [Convert]::FromBase64String('{payload}')" in command
    assert "bom_note" not in command

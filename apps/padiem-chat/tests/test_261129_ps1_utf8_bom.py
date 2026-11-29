"""PC writes preserve the request bytes and verify the same bytes on disk."""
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


def _write(tmp_path, name, content, *, append=False):
    root = str(tmp_path)
    target = tmp_path / name
    expected = {}
    content_b64, append, error = _file_write_content(
        {"op": "write", "content": content, "append": append}, expected,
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


@pytest.mark.skipif(not POWERSHELL, reason="Windows PowerShell required")
@pytest.mark.parametrize(("name", "content", "existing", "append"), [
    ("script.ps1", SCRIPT, None, False),
    ("script.ps1", "Write-Output 'ascii'\n", None, False),
    ("notes.md", "\ud55c\uae00 \uba54\ubaa8\r\n", None, False),
    ("script.ps1", "\ufeff" + SCRIPT, None, False),
    ("script.ps1", SCRIPT, codecs.BOM_UTF8 + b"old\r\n", False),
    ("script.ps1", SCRIPT, codecs.BOM_UTF8 + b"old\r\n", True),
], ids=["new-script", "ascii-script", "markdown", "explicit-bom", "overwrite", "append"])
def test_pc_write_matches_the_requested_bytes_and_readback(tmp_path, name, content, existing, append):
    target = tmp_path / name
    if existing is not None:
        target.write_bytes(existing)
    account, expected = _write(tmp_path, name, content, append=append)
    assert account["ok"] is True, account["reason"]
    requested = content.encode("utf-8")
    intended = existing + requested if append else requested
    assert target.read_bytes() == intended
    assert account["bytes"] == len(intended)
    assert account["verification"]["target_sha256"] == hashlib.sha256(intended).hexdigest()
    verdict = verify_pc_action(
        operation="write", path=name, extra={}, account=account, state="done",
        termination="no_exit_code", exit_code=None, expected_content=expected,
    )
    assert verdict["status"] == "verified" and verdict["reason"] == "postconditions_match"
    if existing is not None:
        (backup,) = (tmp_path / "backup").iterdir()
        assert backup.read_bytes() == existing


def test_write_command_carries_only_the_utf8_bytes_supplied_by_the_caller():
    payload = base64.b64encode(SCRIPT.encode("utf-8")).decode("ascii")
    command = _pc_write_command(
        op="write", root="C:/fixture", target="C:/fixture/script.ps1",
        backup_dir="C:/fixture/backup", relative="script.ps1", content_b64=payload,
    )
    assert f"$payload = [Convert]::FromBase64String('{payload}')" in command
    assert "bom_note" not in command

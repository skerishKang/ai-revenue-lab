"""#10021 — the dispatch scope folder a real run creates grants only its account."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from uuid import uuid4

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from kagent import local_agent_meshcentral_command_port as port
from kagent import local_agent_meshcentral_private_stage as private_stage
from _powershell_console import run_console

WINDOWS = pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell and NTFS ACLs")
HOST = "fixture-host"
SCOPE_PREFIX = private_stage.DISPATCH_SCOPE_PREFIX
FULL_CONTROL = 2032127


def _quote(value) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def _remove_tree(path: Path) -> None:
    if not path.exists():
        return
    for item in [path, *path.rglob("*")]:
        try:
            os.chmod(item, 0o700)
        except OSError:
            pass
    shutil.rmtree(path, ignore_errors=True)


def _protect_root(root: Path, tmp_path: Path) -> None:
    """Match the trusted ancestor policy the dispatch scope policy expects."""
    script = (
        "$ErrorActionPreference='Stop';$p=" + _quote(root) + ";"
        "$a=[Security.AccessControl.DirectorySecurity]::new();"
        "$a.SetAccessRuleProtection($true,$false);"
        "foreach($s in @([Security.Principal.WindowsIdentity]::GetCurrent().User,"
        "[Security.Principal.SecurityIdentifier]::new('S-1-5-18'),"
        "[Security.Principal.SecurityIdentifier]::new('S-1-5-32-544'))){"
        "$a.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new("
        "$s,'FullControl','ContainerInherit,ObjectInherit','None','Allow'))};"
        "[IO.Directory]::SetAccessControl($p,$a);'ok'"
    )
    assert run_console(script, tmp_path).stdout.strip() == b"ok"


def _folder_acl(path: Path, tmp_path: Path) -> dict:
    script = (
        "$ErrorActionPreference='Stop';$p=" + _quote(path) + ";"
        "$a=[IO.Directory]::GetAccessControl($p,'Owner,Access');"
        "$rules=@($a.GetAccessRules($true,$true,"
        "[Security.Principal.SecurityIdentifier]) | ForEach-Object {"
        "[pscustomobject]@{sid=$_.IdentityReference.Value;"
        "type=[string]$_.AccessControlType;inherited=[bool]$_.IsInherited;"
        "rights=[int]$_.FileSystemRights;"
        "inheritance=[string]$_.InheritanceFlags;"
        "propagation=[string]$_.PropagationFlags}});"
        "[pscustomobject]@{owner=$a.GetOwner("
        "[Security.Principal.SecurityIdentifier]).Value;"
        "protected=[bool]$a.AreAccessRulesProtected;rules=$rules}"
        " | ConvertTo-Json -Compress -Depth 5"
    )
    data = json.loads(run_console(script, tmp_path).stdout.strip().decode("utf-8"))
    if isinstance(data.get("rules"), dict):
        data["rules"] = [data["rules"]]
    return data


@pytest.fixture
def scope_base(tmp_path):
    """A temporary protected staging base; no real user folder is touched."""
    drive = Path(os.environ.get("SystemDrive", "C:") + "\\")
    root = drive / ("padiem-10021-acl-" + uuid4().hex[:12])
    root.mkdir()
    try:
        _protect_root(root, tmp_path)
        base = root / "base"
        base.mkdir()
        yield base
    finally:
        _remove_tree(root)


@WINDOWS
def test_the_scope_folder_a_dispatch_creates_grants_only_the_current_account(
    scope_base, tmp_path, monkeypatch,
):
    monkeypatch.setattr(
        private_stage, "PRIVATE_BASE", "$base=" + _quote(scope_base) + ";")
    current_sid = run_console(
        "[Security.Principal.WindowsIdentity]::GetCurrent().User.Value", tmp_path,
    ).stdout.strip().decode("ascii")
    assert current_sid.startswith("S-1-5-21-")
    started, release = tmp_path / "acl-started", tmp_path / "acl-release"
    inner = (
        "Set-Content -LiteralPath " + _quote(started) + " -Value ok\n"
        "for ($i = 0; $i -lt 1200 -and -not (Test-Path -LiteralPath "
        + _quote(release) + "); $i++) { Start-Sleep -Milliseconds 100 }\n"
        "Write-Output 'ACL-DONE'"
    )
    dispatch_id = "dsp_" + uuid4().hex
    tag = dispatch_id + ":" + uuid4().hex[:16]
    script = port._file_dispatch_console_script(inner, dispatch_id, HOST, envelope_tag=tag)
    console = subprocess.Popen(
        ["powershell", "-noprofile", "-nologo", "-command", "-"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        cwd=str(tmp_path), env={**os.environ, "TEMP": str(tmp_path), "TMP": str(tmp_path)},
    )
    try:
        console.stdin.write((script + "\r\nexit\r\n").encode("utf-8"))
        console.stdin.close()
        deadline = time.monotonic() + 120
        while not started.exists():
            assert console.poll() is None and time.monotonic() < deadline, "the dispatch never started"
            time.sleep(0.1)
        scope = scope_base / (SCOPE_PREFIX + private_stage.private_scope_name(dispatch_id))
        assert scope.is_dir(), "the running dispatch's private scope must exist"
        acl = _folder_acl(scope, tmp_path)
        assert acl["owner"] == current_sid
        assert acl["protected"] is True, "inherited permissions must not remain on the scope"
        assert acl["rules"] == [{
            "sid": current_sid,
            "type": "Allow",
            "inherited": False,
            "rights": FULL_CONTROL,
            "inheritance": "None",
            "propagation": "None",
        }]
        release.write_text("go", encoding="ascii")
        out, err = console.communicate(timeout=120)
    finally:
        if console.poll() is None:
            console.kill()
            console.communicate()
    termination, code, body = port.parse_transcript(out, tag)
    assert (termination, code) == ("exited", 0), err.decode("utf-8", "replace")[-400:]
    assert b"ACL-DONE" in body
    assert not scope.exists(), "the normal dispatch cleanup must remove its own scope"

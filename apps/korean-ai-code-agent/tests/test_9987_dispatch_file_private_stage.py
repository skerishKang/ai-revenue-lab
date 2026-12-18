"""#9987 — the dispatch file lane stages in a private scope and verifies bytes."""
from __future__ import annotations

import base64
import hashlib
import os
from pathlib import Path
import re
import shutil
import sys
from uuid import uuid4

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from kagent import local_agent_meshcentral_command_port as port
from kagent import local_agent_meshcentral_private_stage as private_stage
from _powershell_console import run_console

WINDOWS = pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell and NTFS ACLs")
DID = "dsp_" + "ab12" * 6


def _new_did() -> str:
    return "dsp_" + uuid4().hex


def _new_tag(dispatch_id: str) -> str:
    return dispatch_id + ":" + uuid4().hex[:16]


def _scope_dir(dispatch_id: str, base: Path) -> Path:
    return base / ("padiem-dispatch-" + private_stage.private_scope_name(dispatch_id))


def _ps_quote(value) -> str:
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
    """Give the fixture root a DACL holding only the principals the policy trusts.

    A new folder at the drive root inherits a modify right for every signed-in user;
    without this the ancestor check would refuse every fixture for that reason alone.
    """
    script = (
        "$ErrorActionPreference='Stop';$p=" + _ps_quote(root) + ";"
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


@pytest.fixture
def staging_base(tmp_path, monkeypatch):
    """The staging base of one dispatch scope: a protected tree at the system drive root.

    The executing account's real profile can carry another local account's write ACE
    (#10020); the private-scope checks are about this lane, so the base is isolated.
    """
    drive = Path(os.environ.get("SystemDrive", "C:") + "\\")
    root = drive / ("padiem-9987-fixture-" + uuid4().hex[:12])
    root.mkdir()
    try:
        _protect_root(root, tmp_path)
        base = root / "base"
        base.mkdir()
        monkeypatch.setattr(private_stage, "PRIVATE_BASE", "$base=" + _ps_quote(base) + ";")
        yield base
    finally:
        _remove_tree(root)


@pytest.fixture
def scopes(staging_base):
    tracked: list[Path] = []

    def track(dispatch_id: str) -> Path:
        path = _scope_dir(dispatch_id, staging_base)
        tracked.append(path)
        return path

    yield track
    for path in tracked:
        _remove_tree(path)


def _script(inner: str, dispatch_id: str, tag: str) -> str:
    return port._file_dispatch_console_script(
        inner, dispatch_id, "fixture-host", envelope_tag=tag)


def _run(inner: str, dispatch_id: str, tmp_path: Path, *, mutate=None):
    tag = _new_tag(dispatch_id)
    script = _script(inner, dispatch_id, tag)
    if mutate is not None:
        changed = mutate(script)
        assert changed != script
        script = changed
    completed = run_console(script, tmp_path)
    return port.parse_transcript(completed.stdout, tag)


def _old_script(marker: Path, text: str) -> bytes:
    body = (
        "Set-Content -LiteralPath " + _ps_quote(marker) + " -Value old\n"
        "Write-Output " + _ps_quote(text) + "\n"
    )
    return body.encode("utf-8-sig")


def test_wrapper_uses_private_scope_exclusive_create_and_hash():
    script = _script("whoami", DID, DID + ":" + "a" * 16)
    assert "GetTempPath()+'padiem-dispatch-" + DID + ".ps1'" not in script
    assert "padiem-dispatch-" + DID + ".ps1" in script
    assert "LocalApplicationData" in script
    assert "$d=$base+'\\padiem-dispatch-" + private_stage.private_scope_name(DID) in script
    assert "'CreateNew'" in script
    assert "[IO.FileShare]::Read" in script
    assert "WriteAllText($__fp" not in script
    expected = hashlib.sha256(b"\xef\xbb\xbf" + b"whoami").hexdigest()
    assert expected in script


@WINDOWS
def test_normal_dispatch_runs_and_cleans_private_scope_and_marker(tmp_path, scopes):
    did = _new_did()
    scope = scopes(did)
    marker = tmp_path / "child-ran"
    inner = (
        "Set-Content -LiteralPath " + _ps_quote(marker) + " -Value ok;"
        "Write-Output 'OK-PRIVATE'"
    )
    termination, code, body = _run(inner, did, tmp_path)
    assert (termination, code) == ("exited", 0)
    assert b"OK-PRIVATE" in body
    assert marker.exists()
    assert not scope.exists()
    assert not (tmp_path / f"padiem-dispatch-{did}.pid").exists()


@WINDOWS
def test_child_left_file_keeps_reply_envelope_and_scope_is_cleaned(tmp_path, scopes):
    did = _new_did()
    scope = scopes(did)
    marker = tmp_path / "child-ran"
    inner = (
        "$leftover=Join-Path (Split-Path -Parent $PSCommandPath) 'leftover.txt';"
        "Set-Content -LiteralPath $leftover -Value extra;"
        "Set-Content -LiteralPath " + _ps_quote(marker) + " -Value ok;"
        "Write-Output 'OK-LEFTOVER'"
    )
    termination, code, body = _run(inner, did, tmp_path)
    assert (termination, code) == ("exited", 0)
    assert body.strip() == b"OK-LEFTOVER"
    assert marker.exists()
    assert not scope.exists()


@WINDOWS
def test_execution_holds_the_file_against_write_and_delete(tmp_path, scopes):
    did = _new_did()
    scope = scopes(did)
    inner = (
        "$p=$PSCommandPath;$w=$false;$d=$false;"
        "try{[IO.File]::WriteAllText($p,'x')}catch{$w=$true};"
        "try{[IO.File]::Delete($p)}catch{$d=$true};"
        "if($w -and $d){Write-Output 'LOCKED'}else{Write-Output 'UNLOCKED'}"
    )
    termination, code, body = _run(inner, did, tmp_path)
    assert (termination, code) == ("exited", 0)
    assert b"LOCKED" in body
    assert not scope.exists()


@WINDOWS
@pytest.mark.parametrize("existing", ["scope", "file"])
def test_existing_scope_or_same_name_file_is_refused_without_execution(
    tmp_path, scopes, existing,
):
    did = _new_did()
    scope = scopes(did)
    scope.mkdir()
    marker = tmp_path / "old-ran"
    ps1 = scope / f"padiem-dispatch-{did}.ps1"
    old = _old_script(marker, "OLD-RAN")
    if existing == "file":
        ps1.write_bytes(old)
    inner = "Set-Content -LiteralPath " + _ps_quote(marker) + " -Value new"
    termination, code, body = _run(inner, did, tmp_path)
    assert (termination, code) == ("exited", 1)
    assert body == port.FILE_DISPATCH_ERROR.encode("ascii")
    assert not marker.exists()
    assert scope.exists(), "a preexisting scope must be left untouched"
    if existing == "file":
        assert ps1.read_bytes() == old


@WINDOWS
def test_write_failure_with_readonly_old_file_does_not_execute_it(tmp_path, scopes):
    did = _new_did()
    scope = scopes(did)
    marker = tmp_path / "old-ran"
    old64 = base64.b64encode(_old_script(marker, "OLD-RAN")).decode("ascii")
    injection = (
        "[IO.File]::WriteAllBytes($__fp,[Convert]::FromBase64String('" + old64 + "'));"
        "Set-ItemProperty -LiteralPath $__fp -Name IsReadOnly -Value $true;"
    )

    def mutate(script: str) -> str:
        needle = "$__raw=[Convert]::FromBase64String($__s);"
        assert script.count(needle) == 1
        return script.replace(needle, needle + injection, 1)

    termination, code, body = _run(
        "Set-Content -LiteralPath " + _ps_quote(marker) + " -Value new",
        did, tmp_path, mutate=mutate,
    )
    assert (termination, code) == ("exited", 1)
    assert body == port.FILE_DISPATCH_ERROR.encode("ascii")
    assert not marker.exists(), "the stale read-only script must not run"
    assert not scope.exists()


@WINDOWS
def test_disk_swap_after_write_is_caught_by_readback_hash(tmp_path, scopes):
    did = _new_did()
    scope = scopes(did)
    marker = tmp_path / "swapped-ran"
    swapped64 = base64.b64encode(_old_script(marker, "SWAPPED-RAN")).decode("ascii")
    injection = (
        "[IO.File]::WriteAllBytes($__fp,[Convert]::FromBase64String('"
        + swapped64 + "'));"
    )

    def mutate(script: str) -> str:
        needle = "}finally{$f.Dispose()};"
        assert script.count(needle) == 1
        return script.replace(needle, needle + injection, 1)

    termination, code, body = _run(
        "Write-Output 'ORIGINAL'", did, tmp_path, mutate=mutate,
    )
    assert (termination, code) == ("exited", 1)
    assert body == port.FILE_DISPATCH_ERROR.encode("ascii")
    assert not marker.exists()
    assert not scope.exists()


@WINDOWS
def test_hash_mismatch_is_caught_before_child_starts(tmp_path, scopes):
    did = _new_did()
    scope = scopes(did)
    marker = tmp_path / "mismatch-ran"

    def mutate(script: str) -> str:
        changed, count = re.subn(
            r"(\$__h -ne ')[0-9a-f]{64}(')",
            lambda m: m.group(1) + ("0" * 64) + m.group(2),
            script,
            count=1,
        )
        assert count == 1
        return changed

    termination, code, body = _run(
        "Set-Content -LiteralPath " + _ps_quote(marker) + " -Value ran",
        did, tmp_path, mutate=mutate,
    )
    assert (termination, code) == ("exited", 1)
    assert body == port.FILE_DISPATCH_ERROR.encode("ascii")
    assert not marker.exists()
    assert not scope.exists()


@WINDOWS
def test_cleanup_failure_is_not_reported_as_success(tmp_path, scopes):
    did = _new_did()
    scope = scopes(did)
    marker = tmp_path / "child-ran"

    def mutate(script: str) -> str:
        needle = "$__ec=$LASTEXITCODE"
        assert script.count(needle) == 1
        script = script.replace(
            needle,
            needle + ";$__blocker=[IO.File]::Open(($__d+'\\blocker.txt'),"
            "[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::None)",
            1,
        )
        close_line = "if($__cf -and -not $__failed)"
        assert script.count(close_line) == 1
        return script.replace(close_line, "$__blocker.Dispose();" + close_line, 1)

    termination, code, body = _run(
        "Set-Content -LiteralPath " + _ps_quote(marker) + " -Value ok;Write-Output 'OK'",
        did, tmp_path, mutate=mutate,
    )
    assert (termination, code) == ("exited", 1)
    assert body == port.FILE_DISPATCH_CLEANUP_ERROR.encode("ascii")
    assert marker.exists(), "the child ran, but the cleanup failure must fail the result"
    assert (scope / "blocker.txt").exists()

    # The leftover scope (and any file in it) is never reused by the next call.
    second_marker = tmp_path / "second-ran"
    termination, code, body = _run(
        "Set-Content -LiteralPath " + _ps_quote(second_marker) + " -Value second",
        did, tmp_path,
    )
    assert (termination, code) == ("exited", 1)
    assert body == port.FILE_DISPATCH_ERROR.encode("ascii")
    assert not second_marker.exists()

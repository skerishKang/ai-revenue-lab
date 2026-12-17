"""#105: the browser step must not depend on an ambient kagent import.

On a paired PC the verified helper bundle is the component the server can
count on. The console command first runs the bundle helper's browser-child
mode only after the manifest checks. It falls back to the ambient
``python -m kagent.pc_browser_child`` path only when the helper is absent.
Without the bundle branch a PC whose console account cannot import kagent ends every step with
``browser_child_missing`` even though the helper on that PC was updated.
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from app import claw_pc_browser_command as browser_command  # noqa: E402
from app.claw_pc_browser_command import pc_browser_command  # noqa: E402


def _command() -> str:
    return pc_browser_command("browser_open", arguments={"url": "https://example.com"})


def test_command_tries_the_verified_helper_bundle_first():
    command = _command()
    assert "\n" not in command and "\r" not in command
    assert "--pc-browser-child" in command
    assert "pc-helper-manifest.json" in command
    assert "padiem-user-helper.exe" in command
    assert "helper-status.json" in command
    # The bundle attempt comes before the ambient interpreter is even sought.
    assert command.index("--pc-browser-child") < command.index("Get-Command python")


def test_command_keeps_the_closed_fallback_reasons():
    command = _command()
    for code in ("browser_runtime_missing", "browser_child_missing", "browser_child_no_answer"):
        assert code in command
    assert "kagent.pc_browser_child" in command


def test_helper_runs_only_when_the_manifest_declares_browser_child_support():
    # Helpers older than the one that carries the mode die on the new argument
    # (an error window, a step that never ends), so the mode is reached only
    # through the manifest's declared capability, never by guessing a version.
    command = _command()
    marker = "pc-browser-child"
    assert marker in command
    assert "$manifest.capabilities" in command
    gate = command.index("$manifest.capabilities")
    assert command.index("$manifest=ConvertFrom-Json") < gate
    helper_hash = command.index("Get-FileHash -InputStream $helperPin")
    start = command.index("$browserBroker.Start()")
    assert gate < helper_hash < command.index("'--pc-browser-child'") < start
    # The declared list is compared exactly, as the other manifest checks are.
    assert "-cnotcontains 'pc-browser-child'" in command
    assert "Version" not in command.split("--pc-browser-child")[0].split("$manifest.capabilities")[1]


def test_a_manifest_without_the_declaration_fails_the_separate_capability_gate():
    command = _command()
    # The capability is not part of the schema/artifacts shape check, so a
    # manifest from before the declaration still has the old shape but cannot
    # start a helper or fall through to ambient Python when the binary exists.
    shape = command[command.index("$manifest.schema"):command.index("$manifest.capabilities")]
    assert "capabilities" not in shape
    assert "kagent.pc_browser_child" in command
    assert command.index("$browserBroker.Start()") < command.index("Get-Command python")
    assert command.index("elseif(-not $helperMissing)") < command.index("Get-Command python")


def test_command_checks_the_bundle_before_executing_it():
    command = _command()
    # Reparse points and digest mismatch refuse the bundle; execution of the
    # helper path only appears inside the verified branch.
    assert "ReparsePoint" in command
    assert command.index("Get-FileHash -InputStream $helperPin") < command.index("$browserBroker.Start()")


def test_fallback_uses_a_single_authoritative_helper_lookup():
    command = _command()
    assert command.count("[IO.File]::GetAttributes($helperPath)") == 1
    assert "Get-Item -LiteralPath $helperPath" not in command


_INSTALL = "Join-Path ([Environment]::GetFolderPath('CommonApplicationData')) 'Padiem'"
_HELPER = "padiem-user-helper.exe"
_MANIFEST = "pc-helper-manifest.json"
_STATUS = "helper-status.json"
_PARSER = "padiem-document-parser.exe"


@pytest.fixture
def bundle(tmp_path):
    if os.name != "nt" or not ctypes.windll.shell32.IsUserAnAdmin():
        pytest.skip("requires Windows with an elevated token to assign the fixture owner")
    root = tmp_path / "bundle"
    root.mkdir()
    for filename in (_HELPER, _PARSER):
        (root / filename).write_bytes(b"inert fixture; never executed")
    digest = hashlib.sha256((root / _HELPER).read_bytes()).hexdigest()
    manifest = {"schema": 1, "version": "0.3.0-rc9", "capabilities": ["pc-browser-child"], "artifacts": [
        {"filename": name, "sha256": digest, "size_bytes": (root / name).stat().st_size}
        for name in (_HELPER, _PARSER)
    ]}
    (root / _MANIFEST).write_text(json.dumps(manifest), encoding="ascii")
    (root / _STATUS).write_text(json.dumps({
        "version": manifest["version"], "sha256": digest, "parser_sha256": digest,
        "release_manifest_sha256": hashlib.sha256((root / _MANIFEST).read_bytes()).hexdigest(),
    }), encoding="ascii")
    return root


def _run_bundle(root, *, unsafe_target="", defect="", tail="exit $LASTEXITCODE"):
    # This descriptor matches the installer; modify one fact on one object for negative tests.
    acl_setup = r"""
$ErrorActionPreference='Stop';
foreach($name in @('', 'padiem-user-helper.exe', 'padiem-document-parser.exe', 'pc-helper-manifest.json', 'helper-status.json')) {
    if ($name) {
        $target=Join-Path $env:BR105_FIXTURE $name;
        $acl=[Security.AccessControl.FileSecurity]::new();
        $flags='';
    } else {
        $target=$env:BR105_FIXTURE;
        $acl=[Security.AccessControl.DirectorySecurity]::new();
        $flags='OICI';
    }
    $sddl="O:BAG:BAD:P(A;$flags;FA;;;SY)(A;$flags;FA;;;BA)(A;$flags;0x1200a9;;;BU)";
    if ($name -eq [string]$env:BR105_UNSAFE_TARGET) {
        switch ($env:BR105_ACL_DEFECT) {
            'write' {$sddl+='(A;;0x2;;;BU)'}
            'inherit' {$sddl=$sddl.Replace('D:P','D:')}
            'owner' {$sddl=$sddl.Replace('O:BA','O:'+ [Security.Principal.WindowsIdentity]::GetCurrent().User.Value)}
        }
    }
    $acl.SetSecurityDescriptorSddlForm($sddl,[Security.AccessControl.AccessControlSections]'Owner,Group,Access');
    Set-Acl -LiteralPath $target -AclObject $acl;
}
"""
    command = _command()
    assert command.count(_INSTALL) == 1
    command = command.replace(_INSTALL, "$env:BR105_FIXTURE")
    script = root.with_suffix(".ps1")
    script.write_text(acl_setup + "\n" + command + "\n" + tail + "\n", encoding="utf-8-sig")
    shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    return subprocess.run(
        [str(shell), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script)],
        cwd=root.parent, capture_output=True, text=True, errors="replace", timeout=30,
        env={**os.environ, "PATH": "", "BR105_FIXTURE": str(root), "BR105_UNSAFE_TARGET": unsafe_target,
             "BR105_ACL_DEFECT": defect},
    )


@pytest.mark.parametrize("target,defect", [
    ("", "write"), (_MANIFEST, "write"), (_STATUS, "write"), (_HELPER, "write"), (_PARSER, "write"),
    ("", "owner"), (_HELPER, "owner"), ("", "inherit"), (_MANIFEST, "inherit"),
])
def test_matching_digests_do_not_trust_an_unsafe_acl(bundle, monkeypatch, target, defect):
    monkeypatch.setattr(browser_command, "browser_helper_process_ps", lambda: "$global:LASTEXITCODE=0;'launch'")
    done = _run_bundle(bundle, unsafe_target=target, defect=defect)
    assert not done.stderr, done.stderr
    assert done.returncode == 1, done.stdout
    assert json.loads(done.stdout) == {"ok": "false", "code": "browser_child_bundle_invalid"}


def test_verified_bytes_are_pinned_until_capture_completes(bundle, monkeypatch):
    simulate_capture = """
$writeBlocked=$false;$deleteBlocked=$false;
try{[IO.File]::OpenWrite($helperPath).Dispose()}catch{
    if(($_.Exception.GetBaseException().HResult -band 65535) -eq 32){$writeBlocked=$true}else{throw}
};
try{[IO.File]::Move($helperPath,$helperPath+'.moved');[IO.File]::Move($helperPath+'.moved',$helperPath)}
catch{if(($_.Exception.GetBaseException().HResult -band 65535) -eq 32){$deleteBlocked=$true}else{throw}};
@{writeBlocked=$writeBlocked;deleteBlocked=$deleteBlocked}|ConvertTo-Json -Compress;$global:LASTEXITCODE=17
"""
    monkeypatch.setattr(browser_command, "browser_helper_process_ps", lambda: simulate_capture.replace("\n", " "))
    tail = "$code=$LASTEXITCODE;[IO.File]::OpenWrite($helperPath).Dispose();[IO.File]::Move($helperPath,$helperPath+'.moved');exit $code"
    done = _run_bundle(bundle, tail=tail)
    assert not done.stderr, done.stderr
    assert done.returncode == 17, done.stdout
    assert json.loads(done.stdout) == {"writeBlocked": True, "deleteBlocked": True}
    assert (bundle / (_HELPER + ".moved")).exists()

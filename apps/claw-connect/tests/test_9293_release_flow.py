"""#9293 - the release flow uploads and verifies update.ps1 before the server that pins it is deployed."""
from __future__ import annotations

import runpy
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
updater = runpy.run_path(str(ROOT / "apps/padiem-chat/app/pc_helper_update.py"))
windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell")


def test_the_release_script_uploads_and_verifies_update_ps1_before_the_server_deploy():
    text = (ROOT / "apps/claw-connect/release-windows-helper.ps1").read_text(encoding="utf-8")
    upload = text.index('Write-Output "HELPER_UPDATER_UPLOAD=START"')
    verified = text.index('Write-Output "HELPER_UPDATER_R2_VERIFIED=PASS"')
    helper = text.index('Write-Output "HELPER_RELEASE_UPLOAD=START"')
    deploy = text.index("$remoteCommand = ")
    assert upload < verified < helper < deploy
    assert "UPDATER_PIN_STALE" in text and "pc_helper_update.py" in text and "--emit" in text


@windows_only
def test_the_release_dry_run_names_the_pinned_file_and_the_order(tmp_path):
    artifact = tmp_path / "padiem-user-helper.exe"
    artifact.write_bytes(b"MZ fixture")
    shell = shutil.which("powershell.exe")
    done = subprocess.run(
        [shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
         str(ROOT / "apps/claw-connect/release-windows-helper.ps1"), "-DryRun", "-ArtifactPath", str(artifact),
         "-Version", "0.3.0-rc9", "-Python", sys.executable],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr
    out = done.stdout
    assert "HELPER_UPDATER_SHA256=" + updater["UPDATER_SHA256"] in out
    assert "HELPER_UPDATER_URL=" + updater["updater_download_url"]() in out
    assert "PLAN_UPDATER_ORDER=upload and verify update.ps1 BEFORE the server" in out
    assert "PRODUCTION_MUTATION=0" in out

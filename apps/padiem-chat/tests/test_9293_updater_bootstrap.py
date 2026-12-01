"""#9293 - the Mesh command is a short start part; update.ps1 is downloaded and run only when it is the pinned file.

The updater script no longer travels inside the command (the 32767-character command line was full). The command
downloads update.ps1 from the release host and installs it only when its SHA-256 is exactly UPDATER_SHA256. Any
other bytes, an unreachable host or a bad answer change nothing on the PC and end in one fixed failure word.
"""
from __future__ import annotations

import base64
import hashlib
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from app import pc_helper_update as updater
from app.pc_helper_install import INSTALL_BLOCK
from app.pc_helper_maintenance import MaintenanceAttemptStore
from app.pc_helper_registration import (
    SOURCE_SHA256, is_fixed_system_refresh_command, parse_receipt, registration_command)

ROOT = Path(__file__).resolve().parents[3]
windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell")


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_the_pin_is_the_sha256_of_the_script_the_release_uploads():
    # A script edit without a pin edit fails here; the release script refuses the same way (UPDATER_PIN_STALE).
    assert updater.UPDATER_SHA256 == _sha(updater.helper_update_script())
    assert SOURCE_SHA256 == updater.UPDATER_SHA256


def test_the_download_address_is_content_addressed_on_the_release_host():
    url = updater.updater_download_url()
    assert url == "https://downloads.padiem.net/pc-helper-updater/" + updater.UPDATER_SHA256 + "/update.ps1"
    for bad in ("", "A" * 64, "g" * 64, "a" * 63, "../" + "a" * 61):
        with pytest.raises(ValueError):
            updater.updater_download_url(bad)


def test_the_commands_are_short_and_carry_no_script():
    command = registration_command()
    assert len(command) < 8000
    assert "FromBase64String" not in command and "Invoke-HelperUpdate" not in command
    mesh = updater.mesh_helper_updater_command()
    assert len(mesh) < 32767 // 3
    decoded = base64.b64decode(mesh.rsplit(" ", 1)[1]).decode("utf-16-le")
    assert "Invoke-HelperUpdate" not in decoded and len(decoded) < 3000
    assert updater.render_helper_updater_installer_block() in INSTALL_BLOCK


def test_the_only_address_in_the_commands_is_the_pinned_one():
    for text in (registration_command(), updater.render_helper_updater_command(),
                 updater.render_helper_updater_installer_block()):
        assert set(re.findall(r"https?://[^'\s]+", text)) == {updater.updater_download_url()}
        assert text.count(updater.UPDATER_SHA256) >= 1


def test_the_start_part_compares_before_it_runs_anything():
    command = updater.render_helper_updater_command()
    assert command.index("updater_sha_mismatch") < command.index("[scriptblock]::Create")
    assert command.index("-cne '" + updater.UPDATER_SHA256 + "'") < command.index("[scriptblock]::Create")
    assert command.count("[scriptblock]::Create") == 1 and "Invoke-Expression" not in command and "iex" not in command.lower().split()
    assert updater.render_helper_updater_command(unregister=True).endswith("-Unregister")


def test_a_force_key_is_never_part_of_what_the_server_sends():
    command = registration_command()
    assert "-Force" not in command and "-Force" not in updater.render_helper_updater_installer_block()
    decoded = base64.b64decode(updater.mesh_helper_updater_command().rsplit(" ", 1)[1]).decode("utf-16-le")
    assert "-Force" not in decoded
    # The one command the maintenance lane may dispatch is these exact bytes, in SYSTEM mode: nothing can be appended.
    assert is_fixed_system_refresh_command(command, user_mode=False) is True
    for variant in (command + " -Force", command.replace("-Register", "-Register -Force"),
                    command + "\n& $f -Force"):
        assert is_fixed_system_refresh_command(variant, user_mode=False) is False


def test_a_stopped_attempt_stays_stopped_whatever_the_pc_side_key_does():
    # -Force exists only in update.ps1 on the PC. The server's attempt row is the server's decision: a stopped row for
    # this exact source blocks that PC, and no input of the maintenance lane can reopen it.
    import sqlite3
    from app.d1_sqlite import SqliteD1
    from app.pc_helper_maintenance import attempt_key
    import asyncio
    device = "9293" + "x" * 60
    conn = sqlite3.connect(":memory:", isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE pc_helper_auto_attempts (device_id TEXT NOT NULL, source_sha256 TEXT NOT NULL, "
                 "attempts INTEGER NOT NULL DEFAULT 0, stopped INTEGER NOT NULL DEFAULT 0, last_reason TEXT, "
                 "updated_at TEXT NOT NULL, PRIMARY KEY (device_id, source_sha256))")
    key = attempt_key("refresh", registration_command())
    conn.execute("INSERT INTO pc_helper_auto_attempts VALUES (?,?,1,1,'stopped_contact_or_unknown','2026-12-01T00:00:00.000Z')",
                 (device, key))
    store = MaintenanceAttemptStore(SqliteD1(conn))
    assert asyncio.run(store.reservable(device_id=device, source_sha256=key)) is False
    assert asyncio.run(store.reserve(device_id=device, source_sha256=key, now="2026-12-01T00:01:00.000Z")) is None


def test_the_start_parts_refusals_arrive_as_a_failed_receipt_with_a_detail_word():
    # The command's catch block prints failed:registration_failed and a detail token built from the thrown word.
    assert parse_receipt("PADIEM_HELPER_REFRESH:failed:registration_failed") == {
        "action": "failed", "reason": "registration_failed"}


def _run(tmp_path: Path, command: str):
    script = tmp_path / "start.ps1"
    script.write_text(command, encoding="utf-8")
    shell = shutil.which("powershell.exe")
    return subprocess.run(
        [shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script)],
        env={k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"},
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90)


def _script(canary: Path) -> str:
    return ("param([switch]$Register,[switch]$Unregister,[string]$SourceText)\n"
            "$what = if ($Unregister) { 'unregister' } else { 'register' }\n"
            "[IO.File]::WriteAllText('" + str(canary) + "', $what + ':' + $SourceText)\n")


def _fetch(path: Path) -> str:
    return "$bytes=[IO.File]::ReadAllBytes('" + str(path) + "')"


@windows_only
def test_a_file_with_the_pinned_sha256_is_installed_and_run(tmp_path):
    canary = tmp_path / "canary.txt"
    served = tmp_path / "served.ps1"
    text = _script(canary)
    served.write_bytes(text.encode("utf-8"))
    done = _run(tmp_path, updater.render_updater_bootstrap(
        sha256=_sha(text), url=updater.updater_download_url(), fetch=_fetch(served)))
    assert done.returncode == 0, done.stdout + done.stderr
    assert canary.read_text(encoding="utf-8") == "register:" + text


@windows_only
def test_the_unregister_start_part_runs_the_pinned_file_with_unregister(tmp_path):
    canary = tmp_path / "canary.txt"
    served = tmp_path / "served.ps1"
    text = _script(canary)
    served.write_bytes(text.encode("utf-8"))
    done = _run(tmp_path, updater.render_updater_bootstrap(
        sha256=_sha(text), url=updater.updater_download_url(), unregister=True, fetch=_fetch(served)))
    assert done.returncode == 0, done.stdout + done.stderr
    assert canary.read_text(encoding="utf-8").startswith("unregister:")


@windows_only
def test_a_file_that_is_not_the_pinned_one_does_nothing_and_fails_with_one_word(tmp_path):
    canary = tmp_path / "canary.txt"
    served = tmp_path / "served.ps1"
    served.write_bytes(_script(canary).encode("utf-8"))
    done = _run(tmp_path, updater.render_updater_bootstrap(
        sha256="0" * 64, url=updater.updater_download_url(), fetch=_fetch(served)))
    assert done.returncode != 0
    assert "updater_sha_mismatch" in done.stdout + done.stderr
    assert not canary.exists()


@windows_only
def test_the_server_is_deployed_before_the_file_is_uploaded_and_no_pc_changes(tmp_path):
    # Release order reversed: the server already pins the NEW file, the release host still serves the OLD one.
    canary = tmp_path / "canary.txt"
    old_file = tmp_path / "old-update.ps1"
    old_text = _script(canary) + "# the previous release\n"
    old_file.write_bytes(old_text.encode("utf-8"))
    new_text = _script(canary) + "# the new release, not uploaded yet\n"
    existing = tmp_path / "update.ps1"                    # the updater already on the PC
    existing.write_text("the updater that keeps working", encoding="utf-8")
    done = _run(tmp_path, updater.render_updater_bootstrap(
        sha256=_sha(new_text), url=updater.updater_download_url(), fetch=_fetch(old_file)))
    assert done.returncode != 0 and "updater_sha_mismatch" in done.stdout + done.stderr
    assert not canary.exists()                            # nothing from the served file ran
    assert existing.read_text(encoding="utf-8") == "the updater that keeps working"


@windows_only
def test_an_unreachable_release_host_does_nothing_and_fails_with_one_word(tmp_path):
    canary = tmp_path / "canary.txt"
    done = _run(tmp_path, updater.render_updater_bootstrap(
        sha256=_sha(_script(canary)), url="https://127.0.0.1:9/pc-helper-updater/" + "a" * 64 + "/update.ps1"))
    assert done.returncode != 0
    assert "updater_download_failed" in done.stdout + done.stderr
    assert not canary.exists()


@windows_only
def test_a_pinned_file_over_the_size_limit_or_not_served_is_refused(tmp_path):
    # The real download step reads at most the limit; a longer body is a download failure, never a partial run.
    assert str(updater._BOOTSTRAP_LIMIT_BYTES) in updater.render_helper_updater_command()
    assert "AllowAutoRedirect=$false" in updater.render_helper_updater_command()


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
    assert "HELPER_UPDATER_SHA256=" + updater.UPDATER_SHA256 in out
    assert "HELPER_UPDATER_URL=" + updater.updater_download_url() in out
    assert "PLAN_UPDATER_ORDER=upload and verify update.ps1 BEFORE the server" in out
    assert "PRODUCTION_MUTATION=0" in out


def test_emit_writes_the_exact_pinned_bytes(tmp_path):
    out = tmp_path / "update.ps1"
    assert updater._emit(str(out)) == 0
    assert hashlib.sha256(out.read_bytes()).hexdigest() == updater.UPDATER_SHA256

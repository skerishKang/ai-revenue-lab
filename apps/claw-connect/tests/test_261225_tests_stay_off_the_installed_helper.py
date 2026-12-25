"""A test of the installer or the updater never writes to the helper installed on the PC that runs it.

On 2026-12-22 a test run wrote its own record (not_installed, a made-up user) into the real install
folder: while the double-click program was being changed, one of its calls wrote the failure record to
the real folder and not to the one the test had given it. The updater of that PC then refused every run.
Here the same slip is made on purpose, and the test program stops before it writes.
"""
from __future__ import annotations

import runpy
import subprocess
import sys
from pathlib import Path

import pytest

import test_261222_install_keeps_newer_helper_windows as program
import test_7564_install_lockdown_windows as lockdown
from install_sandbox import REFUSED, REFUSED_EXIT, sandboxed_block, sandboxed_program, sandboxed_updater
from test_7564_install_lockdown_windows import stand  # noqa: F401  (a fixture, used by name)

TESTS = Path(__file__).resolve().parent
UPDATER = runpy.run_path(str(lockdown.REPO / "apps/padiem-chat/app/pc_helper_update.py"))
SOURCE = lockdown.PROGRAM_SOURCE.read_text(encoding="utf-8-sig")
windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell and the .NET Framework compiler")

GIVEN_FOLDER = """                        WriteOfferedUserHelperStatus(kit, reason.Length == 0 ? "installed" : "not_installed",
                            reason.Length == 0 ? lookupReason : reason, deviceId, sha, user, userSid,
                            release, registrationError);
"""
REAL_FOLDER = """                        WriteUserHelperStatus(reason.Length == 0 ? "installed" : "not_installed",
                            reason.Length == 0 ? lookupReason : reason, deviceId, sha, user, userSid,
                            registrationError);
"""


def _compiled(work: Path, source: str) -> Path:
    if not lockdown.COMPILER.is_file():
        pytest.skip("the .NET Framework compiler the build uses is not on this machine")
    work.mkdir()
    (work / "PadiemPcConnect.cs").write_text(source, encoding="utf-8")
    (work / "NewerHarness.cs").write_text(program._HARNESS, encoding="utf-8")
    done = lockdown._run([
        lockdown.COMPILER, "/nologo", "/noconfig", "/target:exe", "/platform:anycpu", "/codepage:65001",
        "/reference:System.dll", "/reference:System.Management.dll", "/main:Padiem.Connect.NewerHarness",
        "/out:harness.exe", "PadiemPcConnect.cs", "NewerHarness.cs"], cwd=work)
    assert done.returncode == 0, done.stdout + done.stderr
    return work / "harness.exe"


def _install(harness: Path, stand, folder: Path) -> subprocess.CompletedProcess:  # noqa: F811
    """An offered release that is fetched and placed, whose logon task then cannot be registered."""
    folder.mkdir(parents=True)
    return lockdown._run([
        harness, "install", folder, program.OFFERED_URL, lockdown._sha256(lockdown.NEW_PROGRAM), "pd-test261225",
        "PADIEMTEST\\console", lockdown.CONSOLE_USER, lockdown._accounts(stand), "-", "-", "0",
        "\\Padiem\\PadiemTest261225NoSuchTask", lockdown.NEW_PROGRAM, ""])


@windows_only
def test_a_record_written_to_the_real_folder_ends_the_test_program_first(tmp_path, stand):  # noqa: F811
    assert SOURCE.count(GIVEN_FOLDER) == 1
    harness = _compiled(tmp_path / "program", sandboxed_program(SOURCE.replace(GIVEN_FOLDER, REAL_FOLDER)))
    folder = tmp_path / "ProgramData" / "Padiem"
    done = _install(harness, stand, folder)
    assert done.returncode == REFUSED_EXIT and "SANDBOX=" + REFUSED in done.stdout, done.stdout + done.stderr
    assert not (folder / "helper-status.json").exists()


@windows_only
def test_a_test_program_given_a_folder_outside_its_own_run_changes_nothing_there(tmp_path, stand):  # noqa: F811
    (tmp_path / "run").mkdir()
    harness = _compiled(tmp_path / "run" / "program", sandboxed_program(SOURCE))
    outside = tmp_path / "elsewhere" / "Padiem"
    done = _install(harness, stand, outside)
    assert done.returncode == REFUSED_EXIT and "SANDBOX=" + REFUSED in done.stdout, done.stdout + done.stderr
    assert list(outside.iterdir()) == []
    inside = tmp_path / "run" / "ProgramData" / "Padiem"
    done = _install(harness, stand, inside)
    assert done.returncode == 0 and "RESULT=0" in done.stdout, done.stdout + done.stderr
    assert '"reason":"task_registration_failed"' in (inside / "helper-status.json").read_text(encoding="utf-8")


@windows_only
def test_the_script_block_given_a_folder_outside_its_test_does_nothing(tmp_path, stand):  # noqa: F811
    wrapper = lockdown.WRAPPER.read_text(encoding="utf-8-sig")
    block = tmp_path / "helper-block.ps1"
    block.write_text(sandboxed_block(wrapper[wrapper.index(lockdown.BLOCK_START):wrapper.index(lockdown.BLOCK_END)]),
                     encoding="utf-8-sig")
    run, outside = tmp_path / "run", tmp_path / "elsewhere"
    run.mkdir()
    outside.mkdir()
    script = run / "scenario.ps1"
    script.write_text(lockdown._PRELUDE + lockdown._INSTALL, encoding="utf-8-sig")
    done = lockdown._powershell(script, str(block), str(outside), stand.stand_in, "https://example.invalid/x.exe", "0" * 64)
    assert done.returncode != 0 and REFUSED in done.stdout + done.stderr
    assert "RESULT=" not in done.stdout and list(outside.iterdir()) == []


@windows_only
def test_an_updater_test_that_sets_no_place_works_beside_its_own_script(tmp_path):
    (tmp_path / "update.ps1").write_text(sandboxed_updater(UPDATER["helper_update_script"]()), encoding="utf-8")
    (tmp_path / "driver.ps1").write_text(
        ". (Join-Path $PSScriptRoot 'update.ps1') -LibraryOnly\n"
        "Get-Variable -Scope Script | Where-Object { $_.Value -is [string] -and $_.Value -match '^[A-Za-z]:\\\\' } |"
        " ForEach-Object { 'PLACE=' + $_.Name + '=' + $_.Value }\n", encoding="utf-8")
    done = lockdown._powershell(tmp_path / "driver.ps1")
    places = dict(line.split("=", 2)[1:] for line in done.stdout.splitlines() if line.startswith("PLACE="))
    assert {"Root", "Exe", "Status", "ScriptFile", "Journal", "LogPath", "ParserExe", "BundleManifest"} <= set(places), done.stdout
    ours = {name: place for name, place in places.items() if "Padiem" in place}
    assert all(place.lower().startswith(str(tmp_path).lower()) for place in ours.values()), ours


def test_no_test_runs_the_updater_or_the_program_without_the_sandbox():
    bare = []
    for path in TESTS.glob("test_*.py"):
        text = path.read_text(encoding="utf-8")
        if any(mark in text for mark in ('write_text(UPDATER["helper_update_script"]()', 'write_text(updater["helper_update_script"]()',
                                         "copyfile(" + "PROGRAM_SOURCE")):
            if path != Path(__file__).resolve():
                bare.append(path.name)
    assert bare == []

"""#10273 — download before stop, and a failed install never leads to a downgrade.

Follow-up to ``test_261222_install_keeps_newer_helper_windows.py``: the whole install
step's order around the keep rule, on real Windows, in the PowerShell block and in
the double-click program:

* an ordinary install fetches and verifies the offered release before the running
  helper is ended: a download or digest failure leaves the running helper process,
  its secret file, its program files and its logon task exactly as they were;
* a read-only reference look at the folder's record only decides whether that first
  fetch is needed; the final judgement is made after stop and clear and alone
  decides keeping, and a release fetched beforehand is discarded when it keeps;
* a failure record written before the offered files were placed still carries the
  file pair values the old record named; once the offered program was placed the
  stale newer pair is not written;
* the record's status word is not a condition: an intact newer pair left behind by a
  failed install is kept on the next run;
* the program's download goes through the kit so the whole flow runs end to end
  without a network.

Sandbox folders and test-only task names only: nothing here touches the machine's
real ``%ProgramData%``, its real helper task or a real running helper.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

from test_7564_install_lockdown_windows import (  # noqa: F401  (fixtures are used by name)
    CONSOLE_USER,
    NEW_PROGRAM,
    OLD_PROGRAM,
    _accounts,
    _run,
    stand,
)
from test_261222_install_keeps_newer_helper_windows import (  # noqa: F401
    HELPER,
    MANIFEST,
    NEWER,
    NEW_DEVICE,
    OFFERED,
    OFFERED_URL,
    OTHER_FIELDS,
    PAIR_FIELDS,
    PARSER,
    RECORD,
    SECRET,
    _augmented,
    _body,
    _decide,
    _kept_install,
    _program_data,
    _program_installs,
    _program_sandbox,
    _record,
    _run_block,
    _state,
    block,
    program_harness,
)

pytestmark = pytest.mark.skipif(
    sys.platform != "win32", reason="Windows PowerShell and the .NET Framework compiler",
)

OLD_VERSION = "0.3.0-rc8"
NEWER_HELPER_BYTES = b"newer-helper"
NEWER_PARSER_BYTES = b"newer-parser"


def _download_override(target: Path) -> str:
    """A stand-in download that copies ``target`` to the asked-for file and logs it."""
    return (
        "function Invoke-WebRequest {\n"
        "  param($Uri, $OutFile, [switch] $UseBasicParsing, $TimeoutSec)\n"
        "  [System.IO.File]::AppendAllText($script:DownLog, $OutFile + \"`n\")\n"
        "  [System.IO.File]::Copy(\"" + str(target).replace('"', '`"') + "\", $OutFile, $true)\n"
        "}\n"
    )


def _garbage_download_override() -> str:
    return (
        "function Invoke-WebRequest {\n"
        "  param($Uri, $OutFile, [switch] $UseBasicParsing, $TimeoutSec)\n"
        "  [System.IO.File]::AppendAllText($script:DownLog, $OutFile + \"`n\")\n"
        "  [System.IO.File]::WriteAllBytes($OutFile, [byte[]] @(1, 2, 3))\n"
        "}\n"
    )


def _cleared_stop_override() -> str:
    """A stop stand-in that leaves the folder holding only the helper program."""
    lines = [
        "function Stop-PadiemUserHelper {",
        "  param([string] $HelperExe)",
        "  foreach ($name in @(\"helper-status.json\", \"padiem-document-parser.exe\", \"pc-helper-manifest.json\")) {",
        "    $path = Join-Path $PadiemUserHelperStateDir $name",
        "    if (Test-Path -LiteralPath $path -PathType Leaf) { Remove-Item -LiteralPath $path -Force }",
        "  }",
        "  return $true",
        "}",
    ]
    return "\n" + "\n".join(lines) + "\n"


def _older_running_folder(tmp_path: Path) -> tuple[Path, dict[str, bytes], subprocess.Popen]:
    """An older pair installed and its helper process running, as a PC left by an old install."""
    folder = _state(_program_data(tmp_path), installed=OLD_VERSION, helper_bytes=OLD_PROGRAM.read_bytes())
    (folder / SECRET).write_bytes(b"0" * 64 + b"\n")
    before = {name: (folder / name).read_bytes() for name in (HELPER, PARSER, MANIFEST, SECRET)}
    running = subprocess.Popen(
        [str(folder / HELPER), "-n", "300", "127.0.0.1"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return folder, before, running


def _assert_failed_before_stop(folder: Path, parent: Path, before: dict[str, bytes],
                               record_before: dict, running: subprocess.Popen,
                               output: str, values: dict[str, str], reason: str) -> None:
    assert values["RESULT"] in ("False", "0"), output
    assert values["KEPT_NEWER"] in ("False", "0"), output
    # The running helper process is still alive and nothing was stopped or cleared.
    time.sleep(0.4)
    assert running.poll() is None, "the running helper was ended"
    assert not list(parent.glob("Padiem.quarantine-*"))
    # Secret, program pair and record's pair values are untouched.
    assert {name: (folder / name).read_bytes() for name in before} == before
    assert not (parent / "registered.log").exists()
    assert not (parent / "updater.log").exists()
    record = _record(folder)
    assert record["status"] == "not_installed" and record["reason"] == reason
    for name in PAIR_FIELDS:
        assert record[name] == record_before[name], name


# -- the PowerShell block ------------------------------------------------------

def test_block_download_failure_leaves_the_running_helper_secret_program_and_task_untouched(
        tmp_path, block, stand):
    folder, before, running = _older_running_folder(tmp_path)
    record_before = _record(folder)
    try:
        values, output, _folder = _run_block(tmp_path, block, stand, _body())
        parent = folder.parent
        _assert_failed_before_stop(folder, parent, before, record_before, running, output, values,
                                   "provision_failed")
        # The download was attempted first, before anything was stopped.
        assert (parent / "downloaded.log").exists()
        assert (folder / SECRET).read_bytes() == b"0" * 64 + b"\n"
    finally:
        if running.poll() is None:
            running.kill()


def test_block_hash_mismatch_leaves_the_running_helper_secret_program_and_task_untouched(
        tmp_path, block, stand):
    folder, before, running = _older_running_folder(tmp_path)
    record_before = _record(folder)
    try:
        values, output, _folder = _run_block(tmp_path, block, stand,
                                            _body(extra="\n" + _garbage_download_override()))
        parent = folder.parent
        _assert_failed_before_stop(folder, parent, before, record_before, running, output, values,
                                   "sha256_mismatch")
        assert (parent / "downloaded.log").read_text(encoding="utf-8").count("\n") == 1
    finally:
        if running.poll() is None:
            running.kill()


def test_block_task_failure_during_keep_then_rerun_keeps_the_newer_helper(tmp_path, block, stand):
    folder, before, record_before = _kept_install(tmp_path)
    values, output, _folder = _run_block(tmp_path, block, stand, _body(task_ok=False))
    parent = folder.parent
    assert values["RESULT"] == "False", output
    assert values["KEPT_NEWER"] == "False", output
    record = _record(folder)
    assert record["status"] == "not_installed" and record["reason"] == "task_registration_failed"
    for name in PAIR_FIELDS:
        assert record[name] == record_before[name], name
    assert {name: (folder / name).read_bytes() for name in before} == before
    # Second run of the install file: the status word is not a condition, the newer
    # pair is intact and newer, so it is kept and the install completes.
    values, output, _folder = _run_block(tmp_path, block, stand, _body())
    assert values["RESULT"] == "True", output
    assert values["KEPT_NEWER"] == "True", output
    assert not (parent / "downloaded.log").exists()
    assert {name: (folder / name).read_bytes() for name in before} == before
    record = _record(folder)
    assert record["status"] == "installed" and record["device_id"] == NEW_DEVICE
    for name in PAIR_FIELDS:
        assert record[name] == record_before[name], name
    registered = (parent / "registered.log").read_text(encoding="utf-8").splitlines()
    assert registered[-1] == f"{folder / HELPER}|{folder / SECRET}|{NEW_DEVICE}|PADIEMTEST\\console|1"


def test_block_stop_failure_keeps_the_pair_record_and_the_rerun_keeps_the_newer_helper(
        tmp_path, block, stand):
    folder, before, record_before = _kept_install(tmp_path)
    (folder / SECRET).write_bytes(b"0" * 64 + b"\n")
    secret_before = (folder / SECRET).read_bytes()
    stop_fails = "\nfunction Stop-PadiemUserHelper { param([string] $HelperExe) return $false }\n"
    values, output, _folder = _run_block(tmp_path, block, stand, _body(extra=stop_fails))
    parent = folder.parent
    assert values["RESULT"] == "False", output
    assert values["KEPT_NEWER"] == "False", output
    assert not (parent / "downloaded.log").exists()
    assert (folder / SECRET).read_bytes() == secret_before
    assert {name: (folder / name).read_bytes() for name in before} == before
    assert not (parent / "registered.log").exists()
    record = _record(folder)
    assert record["status"] == "not_installed" and record["reason"] == "helper_still_running"
    for name in PAIR_FIELDS:
        assert record[name] == record_before[name], name
    # Re-run without the failing stop: the newer pair is still kept.
    values, output, _folder = _run_block(tmp_path, block, stand, _body())
    assert values["RESULT"] == "True", output
    assert values["KEPT_NEWER"] == "True", output
    assert not (parent / "downloaded.log").exists()
    assert record_before is not None
    record = _record(folder)
    assert record["status"] == "installed" and record["device_id"] == NEW_DEVICE
    for name in PAIR_FIELDS:
        assert record[name] == record_before[name], name


def test_block_a_newer_pair_left_by_a_failed_install_is_kept_without_a_status_word(tmp_path, block, stand):
    folder = _state(_program_data(tmp_path), record=lambda row: {**row, "status": "not_installed"})
    assert _decide(tmp_path, block, stand, folder) == "kept"


def test_block_hint_keeps_but_final_judgement_does_not_fetches_once_and_installs_offered(
        tmp_path, block, stand):
    folder = _state(_program_data(tmp_path))
    record_before = _record(folder)
    # The hint sees a newer intact pair and skips the first fetch; the record is gone
    # after the stop (cleared, as foreign content would be), so the final judgement
    # finds nothing to keep and the offered release is fetched once after the stop.
    cleared = (
        "\nfunction Stop-PadiemUserHelper {\n"
        "  param([string] $HelperExe)\n"
        "  foreach ($name in @(\"helper-status.json\", \"padiem-document-parser.exe\", \"pc-helper-manifest.json\")) {\n"
        "    $path = Join-Path $PadiemUserHelperStateDir $name\n"
        "    if (Test-Path -LiteralPath $path -PathType Leaf) { Remove-Item -LiteralPath $path -Force }\n"
        "  }\n"
        "  return $true\n"
        "}\n"
    )
    values, output, _folder = _run_block(tmp_path, block, stand,
                                        _body(extra=cleared + _download_override(NEW_PROGRAM)))
    parent = folder.parent
    assert values["RESULT"] == "True", output
    assert values["KEPT_NEWER"] == "False", output
    # Exactly one fetch, after the stop and clear, and the offered program was placed.
    assert (parent / "downloaded.log").read_text(encoding="utf-8").count("\n") == 1
    assert (folder / HELPER).read_bytes() == NEW_PROGRAM.read_bytes()
    record = _record(folder)
    assert record["status"] == "installed" and record["device_id"] == NEW_DEVICE
    assert record["version"] == OFFERED and record["sha256"] == hashlib.sha256(NEW_PROGRAM.read_bytes()).hexdigest()
    assert record["sha256"] != record_before["sha256"]
    for stale in ("parser_sha256", "release_manifest_sha256"):
        assert stale not in record, stale


def test_block_offered_install_failure_records_the_offered_pair_not_the_kept_one(tmp_path, block, stand):
    folder, before, record_before = _kept_install(tmp_path)
    # The kept pair's parser descriptor is loose: the read-back refuses it and the flow
    # falls back to the offered release, which is then placed but fails at the task.
    values, output, _folder = _run_block(
        tmp_path, block, stand,
        _body(skip=("parser",), task_ok=False, extra="\n" + _download_override(NEW_PROGRAM)),
    )
    parent = folder.parent
    assert values["RESULT"] == "False", output
    assert values["KEPT_NEWER"] == "False", output
    assert (parent / "downloaded.log").read_text(encoding="utf-8").count("\n") == 1
    assert (folder / HELPER).read_bytes() == NEW_PROGRAM.read_bytes()
    record = _record(folder)
    assert record["status"] == "not_installed" and record["reason"] == "task_registration_failed"
    # The failure record carries none of the stale newer pair values.
    for stale in PAIR_FIELDS:
        assert stale not in record, stale
    assert record["device_id"] == NEW_DEVICE
    # The folder was verified before the task step, so the new secret stays.
    assert (folder / SECRET).exists()


def test_block_prefetched_release_is_discarded_when_the_final_judgement_keeps(tmp_path, block, stand):
    folder = _state(_program_data(tmp_path), installed=OLD_VERSION)
    staged = _state(_program_data(tmp_path).parent / "staged")
    staged_before = {name: (staged / name).read_bytes() for name in (HELPER, PARSER, MANIFEST)}
    staged_record = _record(staged)
    # After the stop, the folder holds the newer intact pair: the first fetch was only
    # a reference look that said install, the final judgement keeps, the file goes.
    promote = (
        "\nfunction Stop-PadiemUserHelper {\n"
        "  param([string] $HelperExe)\n"
        "  $fresh = Join-Path $ProgramData \"staged\"\n"
        "  foreach ($item in Get-ChildItem -LiteralPath $fresh -File) {\n"
        "    Copy-Item -LiteralPath $item.FullName -Destination (Join-Path $PadiemUserHelperStateDir $item.Name) -Force\n"
        "  }\n"
        "  Set-PadiemTestDescriptors\n"
        "  return $true\n"
        "}\n"
    )
    values, output, _folder = _run_block(tmp_path, block, stand,
                                        _body(extra=_download_override(NEW_PROGRAM) + promote))
    parent = folder.parent
    assert values["RESULT"] == "True", output
    assert values["KEPT_NEWER"] == "True", output
    assert (parent / "downloaded.log").read_text(encoding="utf-8").count("\n") == 1
    # The downloaded temporary file was discarded.
    for line in (parent / "downloaded.log").read_text(encoding="utf-8").splitlines():
        assert not Path(line).exists(), line
    # The newer pair stayed, untouched.
    assert {name: (folder / name).read_bytes() for name in staged_before} == staged_before
    record = _record(folder)
    assert record["status"] == "installed" and record["version"] == staged_record["version"]
    for name in PAIR_FIELDS:
        assert record[name] == staged_record[name], name


def test_block_offered_fallback_verifies_the_second_download_before_placing(tmp_path, block, stand):
    folder = _state(_program_data(tmp_path))
    helper_before = (folder / HELPER).read_bytes()
    values, output, _folder = _run_block(tmp_path, block, stand,
                                        _body(extra=_cleared_stop_override() + _garbage_download_override()))
    assert values["RESULT"] == "False", output
    assert values["KEPT_NEWER"] == "False", output
    assert (folder / HELPER).read_bytes() == helper_before
    record = _record(folder)
    assert record["status"] == "not_installed" and record["reason"] == "sha256_mismatch"


def test_block_offered_install_failure_drops_the_older_pair_values(tmp_path, block, stand):
    folder = _state(_program_data(tmp_path), installed=OLD_VERSION, helper_bytes=OLD_PROGRAM.read_bytes())
    record_before = _record(folder)
    values, output, _folder = _run_block(tmp_path, block, stand,
                                        _body(task_ok=False, extra="\n" + _download_override(NEW_PROGRAM)))
    assert values["RESULT"] == "False", output
    assert values["KEPT_NEWER"] == "False", output
    assert (folder / HELPER).read_bytes() == NEW_PROGRAM.read_bytes()
    record = _record(folder)
    assert record["status"] == "not_installed" and record["reason"] == "task_registration_failed"
    assert record["device_id"] == NEW_DEVICE
    # The older record's pair values are not carried once the offered program was placed.
    for stale in PAIR_FIELDS:
        assert stale not in record, stale
    assert record_before["sha256"] not in json.dumps(record)


# -- the double-click program --------------------------------------------------

def _program_fetch_log(parent: Path) -> list[str]:
    path = parent / "fetch.log"
    if not path.exists():
        return []
    return path.read_text(encoding="utf-8").splitlines()


def test_program_download_failure_leaves_the_running_helper_secret_program_and_task_untouched(
        tmp_path, program_harness, stand):
    folder = _state(_program_data(tmp_path), installed=OLD_VERSION, helper_bytes=OLD_PROGRAM.read_bytes())
    (folder / SECRET).write_bytes(b"0" * 64 + b"\n")
    before = {name: (folder / name).read_bytes() for name in (HELPER, PARSER, MANIFEST, SECRET)}
    record_before = _record(folder)
    running = subprocess.Popen(
        [str(folder / HELPER), "-n", "300", "127.0.0.1"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    try:
        values, output = _program_installs(program_harness, stand, folder, fetch_source="-")
        _assert_failed_before_stop(folder, folder.parent, before, record_before, running, output, values,
                                   "download_failed")
        assert len(_program_fetch_log(folder.parent)) == 1
    finally:
        if running.poll() is None:
            running.kill()


def test_program_hash_mismatch_leaves_the_running_helper_secret_program_and_task_untouched(
        tmp_path, program_harness, stand):
    folder = _state(_program_data(tmp_path), installed=OLD_VERSION, helper_bytes=OLD_PROGRAM.read_bytes())
    (folder / SECRET).write_bytes(b"0" * 64 + b"\n")
    before = {name: (folder / name).read_bytes() for name in (HELPER, PARSER, MANIFEST, SECRET)}
    record_before = _record(folder)
    running = subprocess.Popen(
        [str(folder / HELPER), "-n", "300", "127.0.0.1"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    try:
        # The fetch answers with other bytes than the digest the handoff names.
        values, output = _program_installs(program_harness, stand, folder,
                                           fetch_source=str(NEW_PROGRAM),
                                           sha=hashlib.sha256(b"not-the-offered-program").hexdigest())
        _assert_failed_before_stop(folder, folder.parent, before, record_before, running, output, values,
                                   "sha256_mismatch")
        assert len(_program_fetch_log(folder.parent)) == 1
    finally:
        if running.poll() is None:
            running.kill()


def test_program_task_failure_during_keep_then_rerun_keeps_the_newer_helper(
        tmp_path, program_harness, stand):
    folder, before, record_before = _program_sandbox(tmp_path)
    values, output = _program_installs(program_harness, stand, folder, task_ok=False)
    assert values["RESULT"] == "0", output
    assert values["KEPT_NEWER"] == "0", output
    record = _record(folder)
    assert record["status"] == "not_installed" and record["reason"] == "task_registration_failed"
    for name in PAIR_FIELDS:
        assert record[name] == record_before[name], name
    assert {name: (folder / name).read_bytes() for name in before} == before
    values, output = _program_installs(program_harness, stand, folder)
    assert values["RESULT"] == "1", output
    assert values["KEPT_NEWER"] == "1", output
    assert _program_fetch_log(folder.parent) == []
    assert {name: (folder / name).read_bytes() for name in before} == before
    record = _record(folder)
    assert record["status"] == "installed" and record["device_id"] == NEW_DEVICE
    for name in PAIR_FIELDS:
        assert record[name] == record_before[name], name
    for name in OTHER_FIELDS:
        assert record[name] == record_before[name], name


def test_program_offered_fallback_places_the_offered_program_and_drops_the_stale_pair(
        tmp_path, program_harness, stand):
    folder = _augmented(_state(_program_data(tmp_path)))
    record_before = _record(folder)
    # The kept pair's parser descriptor is loose: the read-back refuses it, the
    # program fetches and places the offered release, and the task fails.
    values, output = _program_installs(
        program_harness, stand, folder, task_ok=False, fetch_source=str(NEW_PROGRAM),
        skip=("padiem-document-parser.exe",),
    )
    assert values["RESULT"] == "0", output
    assert values["KEPT_NEWER"] == "0", output
    assert len(_program_fetch_log(folder.parent)) == 1
    assert (folder / HELPER).read_bytes() == NEW_PROGRAM.read_bytes()
    record = _record(folder)
    assert record["status"] == "not_installed", record
    assert record["reason"] == "task_registration_failed", record
    # The record names the offered release's digest now on the disk, never the stale
    # newer pair.
    assert record["sha256"] == hashlib.sha256(NEW_PROGRAM.read_bytes()).hexdigest()
    assert record["sha256"] != record_before["sha256"]
    assert record["device_id"] == NEW_DEVICE
    for stale in ("version", "parser_sha256", "release_manifest_sha256"):
        assert stale not in record, stale
    assert (folder / SECRET).exists()


def test_program_offered_fallback_verifies_the_second_download_before_placing(
        tmp_path, program_harness, stand):
    folder = _augmented(_state(_program_data(tmp_path)))
    helper_before = (folder / HELPER).read_bytes()
    values, output = _program_installs(
        program_harness, stand, folder, fetch_source=str(NEW_PROGRAM),
        sha=hashlib.sha256(b"other-bytes").hexdigest(),
        skip=("padiem-document-parser.exe",),
    )
    assert values["RESULT"] == "0", output
    assert values["KEPT_NEWER"] == "0", output
    assert len(_program_fetch_log(folder.parent)) == 1
    assert (folder / HELPER).read_bytes() == helper_before
    record = _record(folder)
    assert record["status"] == "not_installed" and record["reason"] == "sha256_mismatch"


def test_program_offered_install_failure_drops_the_older_pair_values(tmp_path, program_harness, stand):
    folder = _state(_program_data(tmp_path), installed=OLD_VERSION, helper_bytes=OLD_PROGRAM.read_bytes())
    record_before = _record(folder)
    values, output = _program_installs(program_harness, stand, folder, task_ok=False,
                                       fetch_source=str(NEW_PROGRAM))
    assert values["RESULT"] == "0", output
    assert values["KEPT_NEWER"] == "0", output
    assert (folder / HELPER).read_bytes() == NEW_PROGRAM.read_bytes()
    record = _record(folder)
    assert record["status"] == "not_installed" and record["reason"] == "task_registration_failed"
    assert record["device_id"] == NEW_DEVICE
    # The record names the offered release's digest now on the disk, never the older pair.
    assert record["sha256"] == hashlib.sha256(NEW_PROGRAM.read_bytes()).hexdigest()
    assert record["sha256"] != record_before["sha256"]
    for stale in ("version", "parser_sha256", "release_manifest_sha256"):
        assert stale not in record, stale


def test_program_hint_keeps_but_final_judgement_does_not_fetches_once_and_installs_offered(
        tmp_path, program_harness, stand):
    if not stand.shipped:
        pytest.skip("handing the record to another account needs the administrator role")
    folder = _state(_program_data(tmp_path))
    done = _run(["icacls.exe", str(folder / RECORD), "/setowner", "*" + "S-1-5-32-545"])
    assert done.returncode == 0, done.stdout + done.stderr
    values, output = _program_installs(program_harness, stand, folder, fetch_source=str(NEW_PROGRAM),
                                       skip=("helper-status.json",))
    assert values["RESULT"] == "1", output
    assert values["KEPT_NEWER"] == "0", output
    assert len(_program_fetch_log(folder.parent)) == 1
    assert (folder / HELPER).read_bytes() == NEW_PROGRAM.read_bytes()
    record = _record(folder)
    assert record["status"] == "installed" and record["device_id"] == NEW_DEVICE
    assert record["version"] == OFFERED and record["sha256"] == hashlib.sha256(NEW_PROGRAM.read_bytes()).hexdigest()
    quarantine = [child for child in folder.parent.iterdir() if child.name.startswith("Padiem.quarantine-")]
    assert len(quarantine) == 1 and RECORD in [child.name for child in quarantine[0].iterdir()]


def test_program_a_newer_pair_left_by_a_failed_install_is_kept(tmp_path, program_harness, stand):
    folder = _state(_program_data(tmp_path), record=lambda row: {**row, "status": "not_installed"})
    done = _run([program_harness, "newer", OFFERED_URL, folder])
    assert done.returncode == 0, done.stdout + done.stderr
    assert "NEWER=1" in done.stdout, done.stdout

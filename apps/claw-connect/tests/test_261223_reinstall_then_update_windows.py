"""Re-running the install file must leave a PC the next automatic update still accepts.

The installer places only the helper program. A document parser and its release manifest
that the updater put beside it stay in the folder, and the updater refuses a parser or a
manifest the install record does not name (``untrusted_existing_pair``). So the record a
finished install writes has to go on naming them - but only with the digests the previous
record held, and only while the files still are exactly those bytes with their own
descriptor. A digest measured from the disk is never recorded as a trusted one.

Every case here runs the two steps one after the other on one sandbox folder: the shipped
installer (the PowerShell block, and the double-click program compiled from its source),
then the shipped updater script, twice - first offered the release the server offers right
after that install, then a later release. The folder lies under a Korean name with a space.
The network, the scheduler and the account lookups are stand-ins; no test touches the
machine's own helper, tasks, services or registry.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from test_261222_install_download_order_windows import _download_override
from test_261222_install_keeps_newer_helper_windows import (  # noqa: F401  (fixtures are used by name)
    HELPER,
    MANIFEST,
    NEW_PROGRAM,
    NEWER,
    OFFERED,
    PARSER,
    RECORD,
    USERS_SID,
    _body,
    _manifest,
    _program_installs,
    _record,
    _run,
    _run_block,
    _sha256,
    _state,
    _text,
    _with,
    _without,
    block,
    program_harness,
    stand,
)
from test_8961_paired_force_end import _DRIVER, UPDATER
from install_sandbox import sandboxed_updater  # (the lockdown tests put _support on the path)

pytestmark = pytest.mark.skipif(
    sys.platform != "win32", reason="Windows PowerShell and the .NET Framework compiler",
)

LATER = "0.3.0-rc16"
OLDER = "0.3.0-rc8"
REFUSED = "error:untrusted_existing_pair"
#: The same stand-ins the paired updater tests use, up to where they build their own record.
_STAND_INS = _DRIVER[:_DRIVER.index("$oldSha = ")]
_UPDATES = r'''
$plan = [IO.File]::ReadAllText((Join-Path $TestRoot 'plan.json'), [Text.Encoding]::UTF8) | ConvertFrom-Json
$script:Exe = Join-Path $plan.folder 'padiem-user-helper.exe'
$script:ParserExe = Join-Path $plan.folder 'padiem-document-parser.exe'
$script:BundleManifest = Join-Path $plan.folder 'pc-helper-manifest.json'
$script:Status = Join-Path $plan.folder 'helper-status.json'
function Get-ParserVersion { param($path) @($script:offer.version) }
function Get-Manifest($deviceId) {
    $root = 'https://downloads.padiem.net/pc-helper/' + $script:offer.version + '/'
    [PSCustomObject]@{version=$script:offer.version; sha256=$script:offer.sha256; parser_sha256=$script:offer.parser_sha256;
        release_manifest_sha256=$script:offer.release_manifest_sha256; min_supported_version='0.3.0-rc1';
        download_url=$root + 'padiem-user-helper.exe'; parser_download_url=$root + 'padiem-document-parser.exe';
        release_manifest_url=$root + 'pc-helper-manifest.json'}
}
function Receive-UpdateFile($url,$hostName,$path,$maxBytes,$deviceId) {
    [IO.File]::Copy((Join-Path $script:offer.source ([IO.Path]::GetFileName(([Uri]$url).AbsolutePath))), $path, $true)
}
$number = 0
foreach ($offer in @($plan.offers)) {
    $number++
    $script:offer = $offer
    $word = 'ok'
    try { Invoke-UpdateRun } catch { $word = 'error:' + $_.Exception.Message }
    $record = [IO.File]::ReadAllText($script:Status, [Text.Encoding]::UTF8) | ConvertFrom-Json
    'RUN' + $number + '=' + $word + '/' + [string]$record.update_result
}
'''


def _release(root: Path, version: str, helper: bytes, parser: bytes, manifest: bytes | None = None) -> dict:
    """One published release as files on disk, and what the server says about it."""
    source = root / version
    source.mkdir(parents=True)
    (source / HELPER).write_bytes(helper)
    (source / PARSER).write_bytes(parser)
    if manifest is None:
        manifest = _manifest(version, _sha256(source / HELPER), _sha256(source / PARSER)).encode("utf-8")
    (source / MANIFEST).write_bytes(manifest)
    return {"version": version, "source": str(source), "sha256": _sha256(source / HELPER),
            "parser_sha256": _sha256(source / PARSER), "release_manifest_sha256": _sha256(source / MANIFEST)}


def _update(tmp_path: Path, folder: Path, offers: list[dict]) -> list[str]:
    root = tmp_path / "updater"
    root.mkdir()
    (root / "plan.json").write_text(json.dumps({"folder": str(folder), "offers": offers}, ensure_ascii=False),
                                    encoding="utf-8")
    source, driver = tmp_path / "update.ps1", tmp_path / "updates.ps1"
    source.write_text(sandboxed_updater(UPDATER["helper_update_script"]()), encoding="utf-8")
    driver.write_text(_STAND_INS + _UPDATES, encoding="utf-8")
    done = subprocess.run(
        [shutil.which("powershell.exe"), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-File", str(driver), "-Source", str(source), "-TestRoot", str(root), "-Case", "idle_exit"],
        env={k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"},
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
    runs = [line.split("=", 1)[1] for line in done.stdout.splitlines() if line.startswith("RUN")]
    assert len(runs) == len(offers), done.stdout + done.stderr
    return runs


@pytest.fixture(params=["script", "program"])
def reinstall(request, tmp_path, stand):
    """Run the install file again on ``folder``, in the lane the parameter names."""
    if request.param == "script":
        block_file = request.getfixturevalue("block")

        def run(folder: Path, loose: tuple[str, ...] = ()) -> None:
            short = {PARSER: "parser", MANIFEST: "manifest", RECORD: "status"}
            values, output, _ = _run_block(
                folder.parent.parent, block_file, stand,
                _body(skip=tuple(short[name] for name in loose), extra="\n" + _download_override(NEW_PROGRAM)))
            assert values["RESULT"] == "True", output
    else:
        harness = request.getfixturevalue("program_harness")

        def run(folder: Path, loose: tuple[str, ...] = ()) -> None:
            values, output = _program_installs(harness, stand, folder, fetch_source=str(NEW_PROGRAM), skip=loose)
            assert values["RESULT"] == "1", output
    return run


@pytest.fixture
def pc(tmp_path) -> Path:
    return tmp_path / "한글 사용자" / "ProgramData" / "Padiem"


def _later(tmp_path: Path) -> dict:
    return _release(tmp_path / "published", LATER, b"later-helper", b"later-parser")


def _is(folder: Path, offer: dict) -> None:
    """The folder and its record are exactly the offered release."""
    record = _record(folder)
    assert record["version"] == offer["version"]
    for name, field in ((HELPER, "sha256"), (PARSER, "parser_sha256"), (MANIFEST, "release_manifest_sha256")):
        assert _sha256(folder / name) == record[field] == offer[field], name


def test_same_version_reinstall_is_current_and_takes_the_later_release(tmp_path, pc, reinstall):
    _state(pc, installed=OFFERED, helper_bytes=NEW_PROGRAM.read_bytes())
    before = _record(pc)
    same = _release(tmp_path / "published", OFFERED, NEW_PROGRAM.read_bytes(), (pc / PARSER).read_bytes(),
                    (pc / MANIFEST).read_bytes())
    later = _later(tmp_path)
    reinstall(pc)
    record = _record(pc)
    runs = _update(tmp_path, pc, [same, later])
    assert runs == ["ok/current", "ok/success"]
    assert record["parser_sha256"] == before["parser_sha256"]
    assert record["release_manifest_sha256"] == before["release_manifest_sha256"]
    _is(pc, later)


def test_higher_version_reinstall_gets_its_own_parser_from_the_next_update(tmp_path, pc, reinstall):
    _state(pc, installed=OLDER, helper_bytes=b"older-helper", parser_bytes=b"older-parser")
    offered = _release(tmp_path / "published", OFFERED, NEW_PROGRAM.read_bytes(), b"offered-parser")
    later = _later(tmp_path)
    reinstall(pc)
    assert _record(pc)["version"] == OFFERED
    assert _update(tmp_path, pc, [offered, later]) == ["ok/success", "ok/success"]
    _is(pc, later)


def test_reinstall_that_keeps_a_newer_helper_still_updates(tmp_path, pc, reinstall):
    _state(pc)
    kept = _release(tmp_path / "published", NEWER, (pc / HELPER).read_bytes(), (pc / PARSER).read_bytes(),
                    (pc / MANIFEST).read_bytes())
    later = _later(tmp_path)
    reinstall(pc)
    _is(pc, kept)
    assert _update(tmp_path, pc, [kept, later]) == ["ok/current", "ok/success"]
    _is(pc, later)


def test_reinstall_without_a_parser_records_none_and_still_updates(tmp_path, pc, reinstall):
    _state(pc, installed=OLDER, paired=False)
    offered = _release(tmp_path / "published", OFFERED, NEW_PROGRAM.read_bytes(), b"offered-parser")
    later = _later(tmp_path)
    reinstall(pc)
    record = _record(pc)
    assert "parser_sha256" not in record and "release_manifest_sha256" not in record
    assert _update(tmp_path, pc, [offered, later]) == ["ok/success", "ok/success"]
    _is(pc, later)


@pytest.mark.parametrize("build", [
    lambda f: _state(f, installed=OLDER, parser_bytes=b"changed-parser", record=_with("parser_sha256", _text("newer-parser"))),
    lambda f: _state(f, installed=OLDER, record=_with("release_manifest_sha256", "e" * 64)),
    lambda f: _state(f, installed=OLDER, record=_without("parser_sha256")),
    lambda f: _state(f, installed=OLDER, paired=False, extra=(PARSER, MANIFEST)),
    lambda f: _state(f, installed=OLDER, drop=(RECORD,)),
], ids=["parser-changed", "manifest-changed", "record-names-half", "record-names-none", "record-missing"])
def test_a_parser_the_old_record_does_not_vouch_for_is_never_recorded(tmp_path, pc, reinstall, build):
    build(pc)
    untrusted = {name: (pc / name).read_bytes() for name in (PARSER, MANIFEST)}
    offered = _release(tmp_path / "published", OFFERED, NEW_PROGRAM.read_bytes(), b"offered-parser")
    reinstall(pc)
    record = _record(pc)
    assert record["status"] == "installed" and record["version"] == OFFERED
    assert "parser_sha256" not in record and "release_manifest_sha256" not in record
    # The updater's refusal stands: the files it cannot account for are left as they are.
    assert _update(tmp_path, pc, [offered]) == [REFUSED + "/run_failed"]
    assert {name: (pc / name).read_bytes() for name in untrusted} == untrusted


@pytest.mark.parametrize("loose", [PARSER, MANIFEST])
def test_a_parser_another_account_could_change_is_never_recorded(pc, reinstall, loose):
    _state(pc, installed=OLDER)
    reinstall(pc, loose=(loose,))
    record = _record(pc)
    assert "parser_sha256" not in record and "release_manifest_sha256" not in record


def test_a_record_another_account_holds_vouches_for_nothing(pc, reinstall, stand):
    if not stand.shipped:
        pytest.skip("handing the record to another account needs the administrator role")
    _state(pc, installed=OLDER)
    done = _run(["icacls.exe", str(pc / RECORD), "/setowner", "*" + USERS_SID])
    assert done.returncode == 0, done.stdout + done.stderr
    reinstall(pc, loose=(RECORD,))
    record = _record(pc)
    assert "parser_sha256" not in record and "release_manifest_sha256" not in record

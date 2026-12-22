"""#10273 — re-running the install file never lowers a newer helper, on real Windows.

The one-click install provisions the user-session helper from the release link the
handoff names. A PC that already runs a strictly newer helper (adopted later, or a
release candidate chosen for that PC) must not be put back to the older release by
a second run of the install file. The rule is narrow:

* only a strictly newer *installed* version skips the replacement, compared with the
  rc number counted (rc9 < rc15 < the plain release of the same numbers);
* only when every file the install record names is intact and pairs up: the helper
  EXE matches its recorded digest, and when the record names a document parser pair
  the parser and the release manifest match their digests and the manifest names
  exactly these two files and digests;
* anything unreadable, damaged or unpaired installs afresh exactly as before;
* the connection, the logon task and the updater registration are still made.

These tests run the shipped code itself against sandbox folders: the PowerShell block
cut out of ``scripts/pc_pairing/install-padiem-pc.ps1``, dot-sourced by Windows
PowerShell, and the program's own functions compiled from ``PadiemPcConnect.cs`` by
the compiler the build uses. No test touches the machine's real ``%ProgramData%`` or
its real tasks, and nothing is downloaded.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sys
from pathlib import Path

import pytest

from test_7564_install_lockdown_windows import (  # noqa: F401  (fixtures are used by name)
    COMPILER,
    NEW_PROGRAM,
    PROGRAM_SOURCE,
    _block_run,
    _run,
    _sha256,
    _values,
    block,
    stand,
)

pytestmark = pytest.mark.skipif(
    sys.platform != "win32", reason="Windows PowerShell and the .NET Framework compiler",
)

HELPER = "padiem-user-helper.exe"
PARSER = "padiem-document-parser.exe"
MANIFEST = "pc-helper-manifest.json"
RECORD = "helper-status.json"
NEWER, OFFERED = "0.3.0-rc15", "0.3.0-rc9"
OFFERED_URL = "https://downloads.padiem.net/pc-helper/" + OFFERED + "/padiem-user-helper.exe"
KEPT_LINE = "이미 더 새 버전이 있어 그대로 두었습니다"
INSTALLED_LINE = "사용자 세션 도우미를 설치했습니다."


def _text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _manifest(version: str, helper_sha: str, parser_sha: str, *, schema: int = 1,
              names: tuple[str, str] = (HELPER, PARSER), shas: tuple[str, str] | None = None) -> str:
    shas = shas or (helper_sha, parser_sha)
    body = {
        "schema": schema,
        "version": version,
        "capabilities": ["pc-browser-child"],
        "artifacts": [
            {"filename": names[0], "sha256": shas[0], "size_bytes": 11},
            {"filename": names[1], "sha256": shas[1], "size_bytes": 12},
        ],
    }
    return json.dumps(body, separators=(",", ":"), ensure_ascii=False)


def _state(folder: Path, *, installed: str = NEWER, paired: bool = True, helper_bytes: bytes = b"newer-helper",
           parser_bytes: bytes = b"newer-parser", record: dict | None = None,
           manifest: str | None = None, drop: tuple[str, ...] = (),
           extra: tuple[str, ...] = ()) -> Path:
    """One sandbox ``ProgramData/Padiem`` as the updater leaves a newer pair."""
    folder.mkdir(parents=True, exist_ok=True)
    helper_sha = hashlib.sha256(helper_bytes).hexdigest()
    parser_sha = hashlib.sha256(parser_bytes).hexdigest()
    row = {"status": "installed", "task": "PadiemUserSessionHelper", "device_id": "pd-test261222",
           "sha256": helper_sha, "version": installed, "user": "PADIEMTEST\\console"}
    files: dict[str, bytes] = {HELPER: helper_bytes}
    if paired:
        pair_text = manifest if manifest is not None else _manifest(installed, helper_sha, parser_sha)
        files[PARSER] = parser_bytes
        files[MANIFEST] = pair_text.encode("utf-8")
        row["parser_sha256"] = parser_sha
        row["release_manifest_sha256"] = hashlib.sha256(pair_text.encode("utf-8")).hexdigest()
    if record is not None:
        row = record(row)
    (folder / RECORD).write_text(json.dumps(row, separators=(",", ":"), ensure_ascii=False) + "\n",
                                 encoding="utf-8")
    for name, data in files.items():
        (folder / name).write_bytes(data)
    for name in drop:
        (folder / name).unlink()
    for name in extra:
        (folder / name).write_bytes(b"stray")
    return folder


def _program_data(tmp_path: Path) -> Path:
    return tmp_path / "ProgramData" / "Padiem"


def _tamper_manifest(folder: Path) -> Path:
    path = folder / MANIFEST
    path.write_bytes(path.read_bytes() + b" ")
    return folder


# -- the decision, in the PowerShell block ------------------------------------
_STATE_BODY = r"""
$state = Get-PadiemInstalledHelperState -Url $Url
Say "STATE" $state
"""


def _decide(tmp_path: Path, block_file, stand_fixture, folder: Path, url: str = OFFERED_URL) -> str:
    values, output, _ = _block_run(tmp_path, block_file, stand_fixture, _STATE_BODY, url=url)
    assert values["STATE"] in ("kept", "install"), output
    return values["STATE"]


def test_block_keeps_a_strictly_newer_release_with_an_intact_pair(tmp_path, block, stand):
    assert _decide(tmp_path, block, stand, _state(_program_data(tmp_path))) == "kept"


def test_block_keeps_a_newer_release_without_a_parser_pair(tmp_path, block, stand):
    assert _decide(tmp_path, block, stand, _state(_program_data(tmp_path), paired=False)) == "kept"


@pytest.mark.parametrize("installed,url,expected", [
    (NEWER, "https://downloads.padiem.net/pc-helper/0.3.0-rc14/padiem-user-helper.exe", "kept"),
    (NEWER, OFFERED_URL, "kept"),
    (NEWER, "https://downloads.padiem.net/pc-helper/" + NEWER + "/padiem-user-helper.exe", "install"),
    ("0.3.0-rc14", "https://downloads.padiem.net/pc-helper/" + NEWER + "/padiem-user-helper.exe", "install"),
    ("0.3.0-rc15", "https://downloads.padiem.net/pc-helper/0.3.0/padiem-user-helper.exe", "install"),
    ("0.3.0", "https://downloads.padiem.net/pc-helper/" + NEWER + "/padiem-user-helper.exe", "kept"),
    ("0.4.0-rc1", "https://downloads.padiem.net/pc-helper/0.3.0/padiem-user-helper.exe", "kept"),
    (NEWER, "https://downloads.example.net/pc-helper/" + OFFERED + "/padiem-user-helper.exe", "install"),
    (NEWER, "https://downloads.padiem.net/pc-helper/padiem-user-helper.exe", "install"),
], ids=["rc9-below-rc15", "rc14-below-rc15", "same-version", "installed-older", "rc-below-release",
        "installed-release-above-rc", "higher-minor", "url-not-a-release", "url-without-version"])
def test_block_compares_versions_with_the_rc_number_counted(tmp_path, block, stand, installed, url, expected):
    folder = _state(_program_data(tmp_path), installed=installed)
    assert _decide(tmp_path, block, stand, folder, url=url) == expected


def _without(key):
    return lambda row: {name: value for name, value in row.items() if name != key}


def _with(key, value):
    return lambda row: {**row, key: value}


@pytest.mark.parametrize("build,expected", [
    (lambda f: _state(f, helper_bytes=b"tampered-helper",
                      manifest=_manifest(NEWER, _text("newer-helper"), _text("newer-parser")),
                      record=_with("sha256", _text("newer-helper"))), "install"),
    (lambda f: _state(f, drop=(HELPER,)), "install"),
    (lambda f: _state(f, record=lambda row: {**row, "sha256": "f" * 64}), "install"),
    (lambda f: _state(f, record=lambda row: {**row, "status": "not_installed"}), "install"),
    (lambda f: _state(f, record=_without("version")), "install"),
    (lambda f: _state(f, record=_with("version", "0.3.0-rc")), "install"),
    (lambda f: _state(f, record=_without("sha256")), "install"),
    (lambda f: _state(f, drop=(RECORD,)), "install"),
    (lambda f: (f.mkdir(parents=True, exist_ok=True), (f / RECORD).write_text("{not json", encoding="utf-8")), "install"),
    (lambda f: _state(f, record=_without("parser_sha256")), "install"),
    (lambda f: _state(f, record=_without("release_manifest_sha256")), "install"),
    (lambda f: _state(f, record=_with("parser_sha256", "e" * 64)), "install"),
    (lambda f: _state(f, record=_with("release_manifest_sha256", "e" * 64)), "install"),
    (lambda f: _state(f, parser_bytes=b"tampered-parser",
                      manifest=_manifest(NEWER, _text("newer-helper"), _text("newer-parser")),
                      record=_with("parser_sha256", _text("newer-parser"))), "install"),
    (lambda f: _tamper_manifest(_state(f)), "install"),
    (lambda f: _state(f, drop=(PARSER,)), "install"),
    (lambda f: _state(f, drop=(MANIFEST,)), "install"),
    (lambda f: _state(f, paired=False, extra=(PARSER,)), "install"),
    (lambda f: _state(f, paired=False, extra=(MANIFEST,)), "install"),
    (lambda f: _state(f, manifest=_manifest("0.3.0-rc14", _text("newer-helper"),
                                            _text("newer-parser"))), "install"),
    (lambda f: _state(f, manifest=_manifest(NEWER, _text("newer-helper"), _text("newer-parser"), schema=2)), "install"),
    (lambda f: _state(f, manifest=_manifest(NEWER, _text("newer-helper"), _text("newer-parser"),
                                            names=("padiem-document-parser.exe", HELPER))), "install"),
    (lambda f: _state(f, manifest=_manifest(NEWER, _text("newer-helper"), _text("newer-parser"),
                                            shas=("e" * 64, _text("newer-parser")))), "install"),
    (lambda f: _state(f, paired=False, record=_with("parser_sha256", "e" * 64)), "install"),
], ids=["helper-bytes-tampered", "helper-missing", "recorded-helper-digest-wrong",
        "record-not-installed", "record-without-version", "record-version-unreadable", "record-without-digest",
        "record-missing", "record-not-json", "record-without-parser-digest", "record-without-manifest-digest",
        "parser-digest-wrong", "manifest-digest-wrong", "parser-bytes-tampered", "manifest-bytes-tampered",
        "parser-missing", "manifest-missing",
        "stray-parser-without-record", "stray-manifest-without-record", "manifest-version-differs",
        "manifest-schema-2", "manifest-names-swapped", "manifest-digest-differs", "half-pair-record"])
def test_block_installs_afresh_when_the_files_are_unreadable_damaged_or_unpaired(tmp_path, block, stand, build, expected):
    folder = build(_program_data(tmp_path))
    assert _decide(tmp_path, block, stand, folder) == expected


# -- the whole install step, run by Windows PowerShell ---------------------------
def _kept_body() -> str:
    return r"""
function Invoke-WebRequest {
  param($Uri, $OutFile, [switch] $UseBasicParsing, $TimeoutSec)
  [System.IO.File]::AppendAllText((Join-Path $ProgramData 'downloaded.log'), "DOWNLOAD`n")
  throw 'download_attempted'
}
""" + INSTALL_STEP


INSTALL_STEP = r"""
$script:registrationFailure = $Url -like 'https://downloads.padiem.net/*'
function Get-PadiemConsoleUser { return "PADIEMTEST\console" }
function Get-PadiemAccountSid { param([string] $Account) return $ConsoleUserSid }
$Registered = Join-Path $ProgramData "registered.log"
function Register-PadiemUserHelperTask {
  param([string] $HelperExe, [string] $SecretPath, [string] $DeviceId, [string] $ConsoleUser)
  $line = $HelperExe + "|" + $SecretPath + "|" + $DeviceId + "|" + $ConsoleUser + "|" + [int] (Test-Path -LiteralPath $SecretPath)
  [System.IO.File]::AppendAllText($Registered, $line + "`n")
  return $true
}
function Register-PadiemHelperUpdater {
  if ($script:registrationFailure) { throw 'updater_running' }
}
$result = Install-PadiemUserHelper -Url $Url -Sha256 $Sha -DeviceId "pd-test261222"
Say "RESULT" $result
Say "RESULT_TYPE" $result.GetType().Name
Say "KEPT_NEWER" $script:PadiemHelperKeptNewer
"""


@pytest.fixture()
def kept_install(tmp_path):
    """A newer, intact pair already installed in a sandbox folder the installer adopts."""
    folder = _state(_program_data(tmp_path))
    (folder / "helper.secret").write_bytes(b"0" * 64 + b"\n")
    before = {name: (folder / name).read_bytes() for name in (HELPER, PARSER, MANIFEST, RECORD, "helper.secret")}
    return folder, before


def test_block_keeps_the_newer_pair_and_still_registers_the_task_and_updater(
        tmp_path, block, stand, kept_install):
    folder, before = kept_install
    body = _kept_body()
    values, output, _ = _block_run(
        tmp_path, block, stand, body, url=OFFERED_URL,
        sha=_sha256(NEW_PROGRAM),
    )
    assert values["RESULT"] == "True", output
    assert values["RESULT_TYPE"] == "Boolean", output
    assert values["KEPT_NEWER"] == "True", output
    # Nothing was downloaded, and no file of the installed pair was touched.
    assert not (folder.parent / "downloaded.log").exists()
    assert {name: (folder / name).read_bytes() for name in before} == before
    assert sorted(child.name for child in folder.iterdir()) == sorted([*before])
    # The logon task was registered for the console user, with the secret that is there.
    registered = (folder.parent / "registered.log").read_text(encoding="utf-8").splitlines()
    assert registered == [f"{folder / HELPER}|{folder / 'helper.secret'}|pd-test261222|PADIEMTEST\\console|1"]
    # The updater registration was attempted and its bounded failure was said, without
    # rewriting the installed record that names the pair.
    assert "자동 업데이트 작업 등록 실패: updater_running" in output


def test_block_installs_afresh_when_the_newer_pair_is_damaged(tmp_path, block, stand):
    folder = _state(_program_data(tmp_path))
    (folder / "helper.secret").write_bytes(b"0" * 64 + b"\n")
    (folder / PARSER).write_bytes(b"damaged-parser")
    body = r"""
function Invoke-WebRequest {
  param($Uri, $OutFile, [switch] $UseBasicParsing, $TimeoutSec)
  [System.IO.File]::AppendAllText((Join-Path $ProgramData 'downloaded.log'), "DOWNLOAD`n")
  throw 'download_attempted'
}
""" + INSTALL_STEP
    values, output, _ = _block_run(
        tmp_path, block, stand, body, url=OFFERED_URL, sha=_sha256(NEW_PROGRAM),
    )
    assert values["RESULT"] == "False", output
    assert values["KEPT_NEWER"] == "False", output
    # It went down the ordinary install path: the download was attempted.
    assert (folder.parent / "downloaded.log").exists()


# -- the same decision inside the double-click program ---------------------------
_HARNESS = r"""
using System;

namespace Padiem.Connect
{
    internal static class NewerHarness
    {
        static int Main(string[] args)
        {
            if (args[0] == "newer")
            {
                Console.WriteLine("NEWER=" + (PadiemPcConnect.InstalledHelperIsNewer(args[1], args[2]) ? "1" : "0"));
                return 0;
            }
            if (args[0] == "compare")
            {
                int? value = PadiemPcConnect.CompareReleaseVersion(args[1], args[2]);
                Console.WriteLine("CMP=" + (value.HasValue ? value.Value.ToString() : "null"));
                return 0;
            }
            Console.WriteLine("UNKNOWN_COMMAND=1");
            return 2;
        }
    }
}
"""


@pytest.fixture(scope="module")
def program_harness(tmp_path_factory) -> Path:
    if not COMPILER.is_file():
        pytest.skip("the .NET Framework compiler the build uses is not on this machine")
    work = tmp_path_factory.mktemp("newer-harness")
    shutil.copyfile(PROGRAM_SOURCE, work / "PadiemPcConnect.cs")
    (work / "NewerHarness.cs").write_text(_HARNESS, encoding="utf-8")
    done = _run([
        COMPILER, "/nologo", "/noconfig", "/target:exe", "/platform:anycpu",
        "/codepage:65001", "/reference:System.dll", "/reference:System.Management.dll",
        "/main:Padiem.Connect.NewerHarness", "/out:harness.exe",
        "PadiemPcConnect.cs", "NewerHarness.cs",
    ], cwd=work)
    assert done.returncode == 0, done.stdout + done.stderr
    return work / "harness.exe"


def _program_decides(harness: Path, folder: Path, url: str = OFFERED_URL) -> bool:
    done = _run([harness, "newer", url, folder])
    assert done.returncode == 0, done.stdout + done.stderr
    answer = _values(done.stdout).get("NEWER")
    assert answer in ("0", "1"), done.stdout
    return answer == "1"


@pytest.mark.parametrize("left,right,expected", [
    ("0.3.0-rc9", "0.3.0-rc15", "-1"),
    ("0.3.0-rc15", "0.3.0-rc9", "1"),
    ("0.3.0-rc15", "0.3.0-rc15", "0"),
    ("0.3.0-rc15", "0.3.0", "-1"),
    ("0.3.0", "0.3.0-rc15", "1"),
    ("0.4.0-rc1", "0.3.0", "1"),
    ("0.3.0-rc", "0.3.0", "null"),
    ("", "0.3.0", "null"),
], ids=["rc9-lt-rc15", "rc15-gt-rc9", "same", "rc-lt-release", "release-gt-rc", "minor", "bad-rc", "empty"])
def test_program_compares_versions_with_the_rc_number_counted(program_harness, left, right, expected):
    done = _run([program_harness, "compare", left, right])
    assert done.returncode == 0, done.stdout + done.stderr
    assert _values(done.stdout).get("CMP") == expected, done.stdout


@pytest.mark.parametrize("build,expected", [
    (lambda f: _state(f), True),
    (lambda f: _state(f, paired=False), True),
    (lambda f: _state(f, installed="0.3.0-rc8"), False),
    (lambda f: _state(f, installed=OFFERED), False),
    (lambda f: _state(f, installed="0.3.0"), True),
    (lambda f: _state(f, helper_bytes=b"tampered-helper",
                      manifest=_manifest(NEWER, _text("newer-helper"), _text("newer-parser")),
                      record=_with("sha256", _text("newer-helper"))), False),
    (lambda f: _state(f, drop=(HELPER,)), False),
    (lambda f: _state(f, record=lambda row: {**row, "sha256": "f" * 64}), False),
    (lambda f: _state(f, record=lambda row: {**row, "status": "not_installed"}), False),
    (lambda f: _state(f, record=_without("version")), False),
    (lambda f: _state(f, drop=(RECORD,)), False),
    (lambda f: (f.mkdir(parents=True, exist_ok=True), (f / RECORD).write_text("{not json", encoding="utf-8")), False),
    (lambda f: _state(f, record=_without("parser_sha256")), False),
    (lambda f: _state(f, record=_without("release_manifest_sha256")), False),
    (lambda f: _state(f, record=_with("parser_sha256", "e" * 64)), False),
    (lambda f: _state(f, record=_with("release_manifest_sha256", "e" * 64)), False),
    (lambda f: _state(f, parser_bytes=b"tampered-parser",
                      manifest=_manifest(NEWER, _text("newer-helper"), _text("newer-parser")),
                      record=_with("parser_sha256", _text("newer-parser"))), False),
    (lambda f: _tamper_manifest(_state(f)), False),
    (lambda f: _state(f, drop=(PARSER,)), False),
    (lambda f: _state(f, drop=(MANIFEST,)), False),
    (lambda f: _state(f, paired=False, extra=(PARSER,)), False),
    (lambda f: _state(f, manifest=_manifest("0.3.0-rc14", _text("newer-helper"), _text("newer-parser"))), False),
    (lambda f: _state(f, manifest=_manifest(NEWER, _text("newer-helper"), _text("newer-parser"), schema=2)), False),
    (lambda f: _state(f, manifest=_manifest(NEWER, _text("newer-helper"), _text("newer-parser"),
                                            names=("padiem-document-parser.exe", HELPER))), False),
    (lambda f: _state(f, manifest=_manifest(NEWER, _text("newer-helper"), _text("newer-parser"),
                                            shas=("e" * 64, _text("newer-parser")))), False),
], ids=["intact-pair", "intact-helper-only", "installed-older", "same-version", "installed-release",
        "helper-tampered", "helper-missing", "recorded-helper-digest-wrong", "record-not-installed",
        "record-without-version", "record-missing", "record-not-json", "record-without-parser-digest",
        "record-without-manifest-digest", "recorded-parser-digest-wrong", "recorded-manifest-digest-wrong",
        "parser-bytes-tampered", "manifest-bytes-tampered", "parser-missing", "manifest-missing",
        "stray-parser-without-record",
        "manifest-version-differs", "manifest-schema-2", "manifest-names-swapped", "manifest-digest-differs"])
def test_program_keeps_only_an_intact_newer_pair_with_any_url_or_installs(tmp_path, program_harness, build, expected):
    folder = build(tmp_path / "ProgramData" / "Padiem")
    assert _program_decides(program_harness, folder) is expected


def test_program_refuses_a_url_that_is_not_a_release(tmp_path, program_harness):
    folder = _state(tmp_path / "ProgramData" / "Padiem")
    assert _program_decides(program_harness, folder, url="https://downloads.example.net/pc-helper/x.exe") is False
    assert _program_decides(program_harness, folder, url="https://downloads.padiem.net/pc-helper/padiem-user-helper.exe") is False

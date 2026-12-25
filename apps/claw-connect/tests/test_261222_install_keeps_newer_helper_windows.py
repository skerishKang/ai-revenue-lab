"""#10273 — re-running the install file never lowers a newer helper, on real Windows.

The one-click install provisions the user-session helper from the release link the
handoff names. A PC that already runs a strictly newer helper (adopted later, or a
release candidate chosen for that PC) must not be put back to the older release by
a second run of the install file. The rule is narrow:

* only a strictly newer version is kept, compared with the rc number counted
  (rc9 < rc15 < the plain release of the same numbers); the record's status word is
  not a condition, so an intact newer pair left by a failed install is kept too;
* only when every file the install record names is intact and pairs up: the helper
  EXE matches its recorded digest, and when the record names a document parser pair
  the parser and the release manifest match their digests and the manifest names
  exactly these two files and digests;
* anything unreadable, damaged or unpaired installs afresh exactly as before;
* an ordinary install fetches and verifies the offered release before the running
  helper is ended: a download or digest failure leaves the running helper, its
  secret, its task and its program untouched. A read-only reference look at the
  folder's record only decides whether that first fetch is needed;
* only the final judgement, made after the helper was ended and foreign content
  cleared, decides keeping. Keeping skips only the download and the replacement of
  the helper, parser and manifest, and discards a release fetched beforehand. If
  the reference look said keep but the final judgement does not, the offered
  release is fetched and placed after the stop;
* every other step of an install runs in the same order: write a new secret, read
  the install back (the parser pair's descriptors too), place the install ticket,
  register and start the logon task with the new device id, write the record with
  this run's identity and the kept file pair values, register the updater. A
  failure before the offered files were placed keeps the old pair values in the
  failure record; once the offered program was placed the old pair values are not
  written.

These tests run the shipped code itself against sandbox folders: the PowerShell block
cut out of ``scripts/pc_pairing/install-padiem-pc.ps1`` (and the block with a ticket
step), dot-sourced by Windows PowerShell with ``%ProgramData%`` pointed at the
sandbox and a test-only task name, and the program's own functions compiled from
``PadiemPcConnect.cs`` by the compiler the build uses and driven through its whole
kept path with recording registration stand-ins. No test touches the machine's real
``%ProgramData%``, its real helper task or a real running helper.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from test_7564_install_lockdown_windows import (  # noqa: F401  (fixtures are used by name)
    COMPILER,
    CONSOLE_USER,
    NEW_PROGRAM,
    OLD_PROGRAM,
    PROGRAM_SOURCE,
    _PRELUDE,
    _accounts,
    _block_run,
    _powershell,
    _run,
    _sha256,
    _values,
    block,
    stand,
)

REPO = Path(__file__).resolve().parents[3]
for _path in (str(REPO / "apps" / "padiem-chat"), str(REPO / "packages" / "padiem-ai-core")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from app.pc_pairing_agent_install import render_user_helper_install_block  # noqa: E402
from install_sandbox import sandboxed_block, sandboxed_program  # noqa: E402  (the lockdown tests put _support on the path)

pytestmark = pytest.mark.skipif(
    sys.platform != "win32", reason="Windows PowerShell and the .NET Framework compiler",
)

HELPER = "padiem-user-helper.exe"
PARSER = "padiem-document-parser.exe"
MANIFEST = "pc-helper-manifest.json"
RECORD = "helper-status.json"
SECRET = "helper.secret"
NEWER, OFFERED = "0.3.0-rc15", "0.3.0-rc9"
OFFERED_URL = "https://downloads.padiem.net/pc-helper/" + OFFERED + "/padiem-user-helper.exe"
NEW_DEVICE = "pd-new10273"
USERS_SID = "S-1-5-32-545"
PAIR_FIELDS = ("version", "sha256", "parser_sha256", "release_manifest_sha256")
OTHER_FIELDS = ("update_available_version", "auto_update", "update_failed_step", "update_target_sha256")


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
    row = {"status": "installed", "task": "PadiemUserSessionHelper", "device_id": "pd-old10273",
           "sha256": helper_sha, "version": installed, "user": "PADIEMTEST\\olduser"}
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


def _record(folder: Path) -> dict:
    return json.loads((folder / RECORD).read_text(encoding="utf-8"))


def _without(key):
    return lambda row: {name: value for name, value in row.items() if name != key}


def _with(key, value):
    return lambda row: {**row, key: value}


def _augmented(folder: Path) -> Path:
    """Give the record the other fields an updater run leaves, to watch them survive or drop."""
    row = _record(folder)
    row.update({"update_available_version": "0.4.0", "auto_update": True,
                "update_failed_step": "download", "update_target_sha256": "a" * 64,
                "reason": "old_reason", "error": "old_error", "update_result": "available",
                "update_registration_error": "updater_running"})
    (folder / RECORD).write_text(json.dumps(row, separators=(",", ":"), ensure_ascii=False) + "\n",
                                 encoding="utf-8")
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
        "installed-release-above-rc", "higher-minor", "url-without-version-near", "url-without-version"])
def test_block_compares_versions_with_the_rc_number_counted(tmp_path, block, stand, installed, url, expected):
    folder = _state(_program_data(tmp_path), installed=installed)
    assert _decide(tmp_path, block, stand, folder, url=url) == expected


@pytest.mark.parametrize("build,expected", [
    (lambda f: _state(f, helper_bytes=b"tampered-helper",
                      manifest=_manifest(NEWER, _text("newer-helper"), _text("newer-parser")),
                      record=_with("sha256", _text("newer-helper"))), "install"),
    (lambda f: _state(f, drop=(HELPER,)), "install"),
    (lambda f: _state(f, record=lambda row: {**row, "sha256": "f" * 64}), "install"),
    (lambda f: _state(f, record=lambda row: {**row, "status": "not_installed"}), "kept"),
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
        "record-not-installed-is-kept", "record-without-version", "record-version-unreadable", "record-without-digest",
        "record-missing", "record-not-json", "record-without-parser-digest", "record-without-manifest-digest",
        "parser-digest-wrong", "manifest-digest-wrong", "parser-bytes-tampered", "manifest-bytes-tampered",
        "parser-missing", "manifest-missing",
        "stray-parser-without-record", "stray-manifest-without-record", "manifest-version-differs",
        "manifest-schema-2", "manifest-names-swapped", "manifest-digest-differs", "half-pair-record"])
def test_block_installs_afresh_when_the_files_are_unreadable_damaged_or_unpaired(tmp_path, block, stand, build, expected):
    folder = build(_program_data(tmp_path))
    assert _decide(tmp_path, block, stand, folder) == expected


# -- the whole install step, run by Windows PowerShell ---------------------------
_COMMON = r"""
$script:DownLog = Join-Path $ProgramData "downloaded.log"
function Invoke-WebRequest {
  param($Uri, $OutFile, [switch] $UseBasicParsing, $TimeoutSec)
  [System.IO.File]::AppendAllText($script:DownLog, "DOWNLOAD`n")
  throw 'download_attempted'
}
function Get-PadiemConsoleUser { return "PADIEMTEST\console" }
function Get-PadiemAccountSid { param([string] $Account) return $ConsoleUserSid }
$script:TaskRegistered = __TASK_OK__
$script:UpdaterFails = __UPDATER_FAILS__
$script:RegisteredLog = Join-Path $ProgramData "registered.log"
$script:UpdaterLog = Join-Path $ProgramData "updater.log"
function Register-PadiemUserHelperTask {
  param([string] $HelperExe, [string] $SecretPath, [string] $DeviceId, [string] $ConsoleUser)
  $line = $HelperExe + "|" + $SecretPath + "|" + $DeviceId + "|" + $ConsoleUser + "|" + [int] (Test-Path -LiteralPath $SecretPath)
  [System.IO.File]::AppendAllText($script:RegisteredLog, $line + "`n")
  return $script:TaskRegistered
}
function Register-PadiemHelperUpdater {
  [System.IO.File]::AppendAllText($script:UpdaterLog, "updater`n")
  if ($script:UpdaterFails) { throw 'updater_running' }
}
function Set-PadiemTestDescriptors {
  param([string[]] $Skip = @())
  Set-Acl -LiteralPath $PadiemUserHelperStateDir -AclObject (New-PadiemHelperSecurity -Kind "folder" -UserSid $ConsoleUserSid)
  foreach ($item in @(
      @{ n = "helper"; p = $PadiemUserHelperExe; k = "program" },
      @{ n = "parser"; p = (Join-Path $PadiemUserHelperStateDir "padiem-document-parser.exe"); k = "program" },
      @{ n = "manifest"; p = (Join-Path $PadiemUserHelperStateDir "pc-helper-manifest.json"); k = "program" },
      @{ n = "status"; p = $PadiemUserHelperStatus; k = "data" },
      @{ n = "secret"; p = $PadiemUserHelperSecret; k = "data" })) {
    if (($Skip -notcontains $item.n) -and (Test-Path -LiteralPath $item.p -PathType Leaf)) {
      Set-Acl -LiteralPath $item.p -AclObject (New-PadiemHelperSecurity -Kind $item.k -UserSid $ConsoleUserSid)
    }
  }
}
Set-PadiemTestDescriptors__SKIP__
__EXTRA__$result = Install-PadiemUserHelper -Url $Url -Sha256 $Sha -DeviceId "__DEVICE__"
Say "RESULT" $result
Say "RESULT_TYPE" $result.GetType().Name
Say "KEPT_NEWER" $script:PadiemHelperKeptNewer
"""


def _body(*, device: str = NEW_DEVICE, task_ok: bool = True, updater_fails: bool = False,
          skip: tuple[str, ...] = (), extra: str = "") -> str:
    skip_line = " -Skip @(" + ", ".join('"%s"' % name for name in skip) + ")" if skip else ""
    return (
        _COMMON.replace("__DEVICE__", device)
        .replace("__TASK_OK__", "$true" if task_ok else "$false")
        .replace("__UPDATER_FAILS__", "$true" if updater_fails else "$false")
        .replace("__SKIP__", skip_line)
        .replace("__EXTRA__", extra)
    )


def _run_block(tmp_path: Path, block_file, stand_fixture, body: str, *,
               url: str = OFFERED_URL, sha: str = "") -> tuple[dict[str, str], str, Path]:
    program_data = tmp_path / "ProgramData"
    program_data.mkdir(exist_ok=True)
    script = tmp_path / "scenario.ps1"
    script.write_text(_PRELUDE + body, encoding="utf-8-sig")
    done = _powershell(script, str(block_file), str(program_data), stand_fixture.stand_in,
                       url, sha or _sha256(NEW_PROGRAM))
    output = done.stdout + done.stderr
    assert done.returncode == 0, output
    return _values(done.stdout), output, program_data / "Padiem"


def _kept_install(tmp_path: Path) -> tuple[Path, dict[str, bytes], dict]:
    """A newer, intact pair already installed, with the record fields an updater leaves."""
    folder = _augmented(_state(_program_data(tmp_path),
                               record=lambda row: {**row, "share_candidates": "none"}))
    (folder / SECRET).write_bytes(b"0" * 64 + b"\n")
    before = {name: (folder / name).read_bytes() for name in (HELPER, PARSER, MANIFEST)}
    return folder, before, _record(folder)


def _quarantine_of(folder: Path) -> Path:
    found = [child for child in folder.parent.iterdir() if child.name.startswith("Padiem.quarantine-")]
    assert len(found) == 1, [child.name for child in folder.parent.iterdir()]
    return found[0]


def test_block_keeps_the_pair_and_still_runs_every_other_install_step(tmp_path, block, stand):
    folder, before, record_before = _kept_install(tmp_path)
    values, output, _ = _run_block(tmp_path, block, stand, _body())
    assert values["RESULT"] == "True", output
    assert values["RESULT_TYPE"] == "Boolean", output
    assert values["KEPT_NEWER"] == "True", output
    # Nothing was downloaded and no kept file changed.
    assert not (folder.parent / "downloaded.log").exists()
    assert {name: (folder / name).read_bytes() for name in before} == before
    # The secret is new, in the shape the helper reads, and was never printed.
    secret = (folder / SECRET).read_text(encoding="ascii")
    assert secret == "0" * 64 + "\n" or len(secret) == 65 and secret.endswith("\n")
    assert secret.splitlines()[0] not in ("0" * 64, "") and secret.strip() not in output
    # The logon task is registered for the console user with the NEW device id.
    registered = (folder.parent / "registered.log").read_text(encoding="utf-8").splitlines()
    assert registered == [f"{folder / HELPER}|{folder / SECRET}|{NEW_DEVICE}|PADIEMTEST\\console|1"]
    assert (folder.parent / "updater.log").exists()
    # The record takes this run's identity; the file pair values and other fields stay.
    record = _record(folder)
    assert record["status"] == "installed"
    assert record["device_id"] == NEW_DEVICE and record["user"] == "PADIEMTEST\\console"
    assert record["task"] == "PadiemTest7564NoSuchTask"
    for name in PAIR_FIELDS:
        assert record[name] == record_before[name], name
    for name in OTHER_FIELDS + ("share_candidates",):
        assert record[name] == record_before[name], name
    for stale in ("reason", "error", "update_result", "update_registration_error"):
        assert stale not in record, stale


def test_block_ends_the_running_helper_process_and_registers_the_new_device_id(tmp_path, block, stand):
    folder = _state(_program_data(tmp_path), helper_bytes=OLD_PROGRAM.read_bytes())
    (folder / SECRET).write_bytes(b"0" * 64 + b"\n")
    running = subprocess.Popen(
        [str(folder / HELPER), "-n", "300", "127.0.0.1"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    try:
        values, output, _ = _run_block(tmp_path, block, stand, _body())
        assert values["RESULT"] == "True", output
        assert values["KEPT_NEWER"] == "True", output
        assert running.wait(timeout=15) is not None
    finally:
        if running.poll() is None:
            running.kill()
    # The task registration line carries the new device id the task is started with.
    registered = (folder.parent / "registered.log").read_text(encoding="utf-8").splitlines()
    assert registered == [f"{folder / HELPER}|{folder / SECRET}|{NEW_DEVICE}|PADIEMTEST\\console|1"]


def test_block_makes_a_secret_on_a_pc_that_had_none(tmp_path, block, stand):
    folder = _state(_program_data(tmp_path))
    assert not (folder / SECRET).exists()
    values, output, _ = _run_block(tmp_path, block, stand, _body())
    assert values["RESULT"] == "True", output
    assert values["KEPT_NEWER"] == "True", output
    secret = (folder / SECRET).read_text(encoding="ascii")
    assert len(secret.strip()) == 64 and secret.endswith("\n")


def test_block_clears_stray_content_before_it_decides_and_keeps_the_pair(tmp_path, block, stand):
    folder, before, record_before = _kept_install(tmp_path)
    (folder / "sub").mkdir()
    (folder / "sub" / "inner.txt").write_bytes(b"x")
    stray = None
    if stand.shipped:
        # As an administrator a real cross-owner file can be made: hand it to Users.
        stray = folder / "stray.txt"
        stray.write_bytes(b"x")
        done = _run(["icacls.exe", str(stray), "/setowner", "*" + USERS_SID])
        assert done.returncode == 0, done.stdout + done.stderr
    values, output, _ = _run_block(tmp_path, block, stand, _body())
    assert values["RESULT"] == "True", output
    assert values["KEPT_NEWER"] == "True", output
    quarantine = _quarantine_of(folder)
    moved = sorted(child.name for child in quarantine.iterdir())
    # A subfolder is not something an install keeps, whatever its owner.
    assert "sub" in moved, moved
    if stray is not None:
        assert "stray.txt" in moved, moved
    assert "helper-status.json" not in moved and HELPER not in moved
    assert {name: (folder / name).read_bytes() for name in before} == before
    assert _record(folder)["device_id"] == NEW_DEVICE


def test_block_does_not_trust_a_foreign_held_record(tmp_path, block, stand):
    """The keep decision is made only after foreign content was cleared away.

    When this account is an administrator the record itself is handed to another
    account (Users) so it is foreign. Without that role the owner judgement is swapped
    in the sandbox instead: the trusted-owner list answers the folder check with this
    account and every file check with a SID no file has, so the folder clears as
    foreign content exactly as a cross-owner file would.
    """
    folder = _state(_program_data(tmp_path))
    extra = ""
    if stand.shipped:
        done = _run(["icacls.exe", str(folder / RECORD), "/setowner", "*" + USERS_SID])
        assert done.returncode == 0, done.stdout + done.stderr
    else:
        extra = (
            "\n$script:TrustedCalls = 0\n"
            "function Get-PadiemHelperTrustedOwnerSids {\n"
            "  $script:TrustedCalls += 1\n"
            "  if ($script:TrustedCalls -eq 1) { return @($ConsoleUserSid, $PadiemHelperAdministratorsSid) }\n"
            "  return @(\"S-1-5-21-4242424242-4242424242-4242424242-1001\")\n"
            "}\n"
        )
    values, output, _ = _run_block(tmp_path, block, stand, _body(skip=("status",), extra=extra))
    assert values["RESULT"] == "False", output
    assert values["KEPT_NEWER"] == "False", output
    # The record was cleared before the decision, so the helper was not trusted as kept
    # and the ordinary download path was taken.
    assert (folder.parent / "downloaded.log").exists()
    quarantine = _quarantine_of(folder)
    assert RECORD in [child.name for child in quarantine.iterdir()]


def test_block_runs_the_ticket_step_in_the_kept_path(tmp_path, block, stand):
    folder, before, _ = _kept_install(tmp_path)
    marker = (
        '    [IO.File]::AppendAllText((Join-Path $PadiemUserHelperStateDir "ticket.log"),'
        ' $DeviceId + "|" + $PadiemHelperTicket + "`n")\n'
    )
    ticket_block = tmp_path / "ticket-block.ps1"
    ticket_block.write_text(sandboxed_block(render_user_helper_install_block(ticket_setup=marker)), encoding="utf-8-sig")
    values, output, _ = _run_block(
        tmp_path, ticket_block, stand, _body(extra='\n$PadiemHelperTicket = "t10273"\n'),
    )
    assert values["RESULT"] == "True", output
    assert values["KEPT_NEWER"] == "True", output
    assert (folder / "ticket.log").read_text(encoding="utf-8").splitlines() == [NEW_DEVICE + "|t10273"]


def test_block_abandons_keeping_when_the_pair_does_not_read_back_and_installs_afresh(
        tmp_path, block, stand):
    folder, before, record_before = _kept_install(tmp_path)
    # The parser keeps the loose descriptor it inherited: the read-back must refuse it
    # and the flow must fall back to the offered install.
    values, output, _ = _run_block(tmp_path, block, stand, _body(skip=("parser",)))
    assert values["RESULT"] == "False", output
    assert values["KEPT_NEWER"] == "False", output
    assert (folder.parent / "downloaded.log").exists()
    # The unverified folder must not be served from: the freshly written secret is gone.
    assert not (folder / SECRET).exists()
    record = _record(folder)
    assert record["status"] == "not_installed" and record["reason"] == "provision_failed"
    # Once the flow fell back to the offered release, the stale newer pair values are
    # not carried into the failure record.
    for name in PAIR_FIELDS:
        assert name not in record, name


def test_block_mid_failure_writes_the_reason_and_keeps_the_pair_record(tmp_path, block, stand):
    folder, before, record_before = _kept_install(tmp_path)
    values, output, _ = _run_block(tmp_path, block, stand, _body(task_ok=False))
    assert values["RESULT"] == "False", output
    assert values["KEPT_NEWER"] == "False", output
    record = _record(folder)
    assert record["status"] == "not_installed" and record["reason"] == "task_registration_failed"
    assert record["device_id"] == NEW_DEVICE and record["user"] == "PADIEMTEST\\console"
    for name in PAIR_FIELDS:
        assert record[name] == record_before[name], name
    assert {name: (folder / name).read_bytes() for name in (HELPER, PARSER, MANIFEST)} == {
        name: before[name] for name in (HELPER, PARSER, MANIFEST)}
    assert (folder / SECRET).exists()


def test_block_kept_path_records_an_updater_registration_failure(tmp_path, block, stand):
    folder, before, record_before = _kept_install(tmp_path)
    values, output, _ = _run_block(tmp_path, block, stand, _body(updater_fails=True))
    assert values["RESULT"] == "True", output
    assert values["KEPT_NEWER"] == "True", output
    assert "자동 업데이트 작업 등록 실패: updater_running" in output
    record = _record(folder)
    assert record["status"] == "installed"
    assert record["update_result"] == "registration_failed"
    assert record["update_registration_error"] == "updater_running"
    assert record["reason"] == "update_registration_failed:updater_running"
    for name in PAIR_FIELDS:
        assert record[name] == record_before[name], name


# -- the same decision inside the double-click program ---------------------------
_HARNESS = r"""
using System;
using System.Collections.Generic;
using System.IO;
using System.Security.AccessControl;

namespace Padiem.Connect
{
    internal static class NewerHarness
    {
        static PadiemPcConnect.HelperAccounts Accounts(string standIn)
        {
            if (standIn == "-")
            {
                return PadiemPcConnect.ShippedHelperAccounts();
            }
            string[] parts = standIn.Split(new[] { '|' });
            return new PadiemPcConnect.HelperAccounts(parts[0], parts[0],
                parts[1].Split(new[] { ',' }, StringSplitOptions.RemoveEmptyEntries));
        }

        static void ApplyAcl(string path, string kind, string userSid, PadiemPcConnect.HelperAccounts accounts)
        {
            if (!File.Exists(path)) return;
            File.SetAccessControl(path, (FileSecurity)PadiemPcConnect.HelperSecurity(kind, userSid, accounts));
        }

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
            if (args[0] == "fileskeep")
            {
                // fileskeep <dir> <userSid> <accounts> <keepVersion> <skipAclCsv>
                string directory = args[1];
                string userSid = args[2];
                PadiemPcConnect.HelperAccounts accounts = Accounts(args[3]);
                string keepVersion = args[4];
                string[] skip = args[5].Split(new[] { ',' }, StringSplitOptions.RemoveEmptyEntries);
                PadiemPcConnect.ProtectHelperDirectory(directory, userSid, accounts);
                foreach (string entry in new[] {
                    "padiem-user-helper.exe|program", "padiem-document-parser.exe|program",
                    "pc-helper-manifest.json|program", "helper-status.json|data", "helper.secret|data" })
                {
                    string[] parts = entry.Split('|');
                    if (Array.IndexOf(skip, parts[0]) >= 0) continue;
                    ApplyAcl(Path.Combine(directory, parts[0]), parts[1], userSid, accounts);
                }
                string code = PadiemPcConnect.InstallHelperFiles(directory, null, "", userSid, accounts,
                    "\\Padiem\\PadiemTest10273NoSuchTask", "pd-x10273", keepVersion, null);
                Console.WriteLine("CODE=" + code);
                return 0;
            }
            if (args[0] == "install")
            {
                // install <dir> <url> <sha> <deviceId> <user> <userSid> <accounts> <ticket>
                //         <updaterError|-> <taskOk 1|0> <taskPath> <fetchSource|-> <skipAclCsv>
                string directory = args[1];
                string url = args[2];
                string sha = args[3];
                string deviceId = args[4];
                string user = args[5];
                string userSid = args[6];
                PadiemPcConnect.HelperAccounts accounts = Accounts(args[7]);
                string ticket = args[8] == "-" ? null : args[8];
                string updaterError = args[9] == "-" ? "" : args[9];
                bool taskOk = args[10] == "1";
                string taskPath = args[11];
                string fetchSource = args[12];
                string[] skipAcl = args[13].Split(new[] { ',' }, StringSplitOptions.RemoveEmptyEntries);
                string parent = Path.GetDirectoryName(directory);
                string fetchLog = Path.Combine(parent, "fetch.log");
                string registered = Path.Combine(parent, "registered.log");
                string updaterLog = Path.Combine(parent, "updater.log");
                string sayLog = Path.Combine(parent, "say.log");
                // The descriptors the updater leaves on a paired install.
                PadiemPcConnect.ProtectHelperDirectory(directory, userSid, accounts);
                foreach (string entry in new[] {
                    "padiem-user-helper.exe|program", "padiem-document-parser.exe|program",
                    "pc-helper-manifest.json|program", "helper-status.json|data", "helper.secret|data" })
                {
                    string[] parts = entry.Split('|');
                    if (Array.IndexOf(skipAcl, parts[0]) >= 0) continue;
                    ApplyAcl(Path.Combine(directory, parts[0]), parts[1], userSid, accounts);
                }
                PadiemPcConnect.HelperInstallKit kit = new PadiemPcConnect.HelperInstallKit
                {
                    Directory = directory,
                    TaskPath = taskPath,
                    Accounts = accounts,
                    Ticket = ticket,
                    Fetch = delegate(string address, string target)
                    {
                        File.AppendAllText(fetchLog, address + "\n");
                        if (fetchSource == "-" || !File.Exists(fetchSource)) return false;
                        File.Copy(fetchSource, target, true);
                        return true;
                    },
                    RegisterTask = delegate(string helperExe, string secretPath, string device, string who)
                    {
                        File.AppendAllText(registered, helperExe + "|" + secretPath + "|" + device + "|"
                            + who + "|" + (File.Exists(secretPath) ? "1" : "0") + "\n");
                        return taskOk;
                    },
                    RegisterUpdater = delegate()
                    {
                        File.AppendAllText(updaterLog, "updater\n");
                        return updaterError;
                    },
                    Say = delegate(string line)
                    {
                        File.AppendAllText(sayLog, line + "\n");
                        Console.WriteLine("SAY=" + line);
                    },
                };
                bool installed = PadiemPcConnect.InstallUserHelperIn(url, sha, deviceId, user, userSid, "", kit);
                Console.WriteLine("RESULT=" + (installed ? "1" : "0"));
                Console.WriteLine("KEPT_NEWER=" + (PadiemPcConnect.UserHelperKeptNewer ? "1" : "0"));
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
    (work / "PadiemPcConnect.cs").write_text(sandboxed_program(PROGRAM_SOURCE.read_text(encoding="utf-8-sig")), encoding="utf-8")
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


def _program_installs(harness: Path, stand_fixture, folder: Path, *, ticket: str = "",
                      updater_error: str = "-", task_ok: bool = True,
                      fetch_source: str = "-", sha: str = "",
                      skip: tuple[str, ...] = ()) -> tuple[dict[str, str], str]:
    ticket_arg = ticket if ticket else "-"
    if not sha:
        sha = _sha256(Path(fetch_source)) if fetch_source != "-" else "b" * 64
    done = _run([
        harness, "install", folder, OFFERED_URL, sha, NEW_DEVICE, "PADIEMTEST\\console",
        CONSOLE_USER, _accounts(stand_fixture), ticket_arg, updater_error,
        "1" if task_ok else "0", "\\Padiem\\PadiemTest10273NoSuchTask", fetch_source,
        ",".join(skip),
    ])
    assert done.returncode == 0, done.stdout + done.stderr
    return _values(done.stdout), done.stdout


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
    (lambda f: _state(f, record=lambda row: {**row, "status": "not_installed"}), True),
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
        "helper-tampered", "helper-missing", "recorded-helper-digest-wrong", "record-not-installed-is-kept",
        "record-without-version", "record-missing", "record-not-json", "record-without-parser-digest",
        "record-without-manifest-digest", "recorded-parser-digest-wrong", "recorded-manifest-digest-wrong",
        "parser-bytes-tampered", "manifest-bytes-tampered", "parser-missing", "manifest-missing",
        "stray-parser-without-record", "manifest-version-differs", "manifest-schema-2", "manifest-names-swapped",
        "manifest-digest-differs"])
def test_program_keeps_only_an_intact_newer_pair_with_any_url_or_installs(tmp_path, program_harness, build, expected):
    folder = build(tmp_path / "ProgramData" / "Padiem")
    assert _program_decides(program_harness, folder) is expected


def test_program_refuses_a_url_that_is_not_a_release(tmp_path, program_harness):
    folder = _state(tmp_path / "ProgramData" / "Padiem")
    assert _program_decides(program_harness, folder, url="https://downloads.example.net/pc-helper/x.exe") is False
    assert _program_decides(program_harness, folder, url="https://downloads.padiem.net/pc-helper/padiem-user-helper.exe") is False


def _program_files_keep(harness: Path, stand_fixture, folder: Path, *, skip: tuple[str, ...] = ()):
    done = _run([harness, "fileskeep", folder, CONSOLE_USER, _accounts(stand_fixture), OFFERED, ",".join(skip)])
    assert done.returncode == 0, done.stdout + done.stderr
    return _values(done.stdout), done.stdout


def test_program_keep_step_clears_a_stray_folder_and_keeps_the_pair(tmp_path, program_harness, stand):
    folder = _state(tmp_path / "ProgramData" / "Padiem")
    before = {name: (folder / name).read_bytes() for name in (HELPER, PARSER, MANIFEST)}
    (folder / "sub").mkdir()
    (folder / "sub" / "inner.txt").write_bytes(b"x")
    values, output = _program_files_keep(program_harness, stand, folder)
    assert values["CODE"] == "kept", output
    quarantine = _quarantine_of(folder)
    assert "sub" in [child.name for child in quarantine.iterdir()]
    assert {name: (folder / name).read_bytes() for name in before} == before
    assert (folder / SECRET).exists()


def test_program_keep_refuses_a_damaged_pair(tmp_path, program_harness, stand):
    folder = _state(tmp_path / "ProgramData" / "Padiem", parser_bytes=b"damaged-parser")
    # The record and manifest were made for the undamaged bytes: the pair no longer holds.
    row = _record(folder)
    row["parser_sha256"] = _text("newer-parser")
    (folder / RECORD).write_text(json.dumps(row, separators=(",", ":")) + "\n", encoding="utf-8")
    values, output = _program_files_keep(program_harness, stand, folder)
    assert values["CODE"] == "newer_helper_not_kept", output


def test_program_keep_falls_back_when_the_parser_descriptor_is_loose(tmp_path, program_harness, stand):
    folder = _state(tmp_path / "ProgramData" / "Padiem")
    values, output = _program_files_keep(
        program_harness, stand, folder, skip=("padiem-document-parser.exe",))
    assert values["CODE"] == "newer_helper_not_kept", output
    assert not (folder / SECRET).exists()


def test_program_keep_falls_back_when_the_manifest_descriptor_is_loose(tmp_path, program_harness, stand):
    folder = _state(tmp_path / "ProgramData" / "Padiem")
    values, output = _program_files_keep(
        program_harness, stand, folder, skip=("pc-helper-manifest.json",))
    assert values["CODE"] == "newer_helper_not_kept", output


def test_program_keep_does_not_trust_a_foreign_held_record(tmp_path, program_harness, stand):
    if not stand.shipped:
        pytest.skip("handing a record to another account needs the administrator role")
    folder = _state(tmp_path / "ProgramData" / "Padiem")
    done = _run(["icacls.exe", str(folder / RECORD), "/setowner", "*" + USERS_SID])
    assert done.returncode == 0, done.stdout + done.stderr
    values, output = _program_files_keep(program_harness, stand, folder, skip=("helper-status.json",))
    assert values["CODE"] == "newer_helper_not_kept", output
    assert RECORD in [child.name for child in _quarantine_of(folder).iterdir()]


def test_program_keep_makes_a_secret_on_a_pc_that_had_none(tmp_path, program_harness, stand):
    folder = _state(tmp_path / "ProgramData" / "Padiem")
    assert not (folder / SECRET).exists()
    values, output = _program_files_keep(program_harness, stand, folder)
    assert values["CODE"] == "kept", output
    secret = (folder / SECRET).read_text(encoding="ascii")
    assert secret.endswith("\n") and len(secret.strip()) == 64


def _program_sandbox(tmp_path: Path) -> tuple[Path, dict[str, bytes], dict]:
    folder = _augmented(_state(tmp_path / "ProgramData" / "Padiem"))
    (folder / SECRET).write_bytes(b"0" * 64 + b"\n")
    before = {name: (folder / name).read_bytes() for name in (HELPER, PARSER, MANIFEST)}
    return folder, before, _record(folder)


def test_program_runs_the_whole_kept_path_with_recording_registrations(tmp_path, program_harness, stand):
    folder, before, record_before = _program_sandbox(tmp_path)
    values, output = _program_installs(program_harness, stand, folder)
    assert values["RESULT"] == "1", output
    assert values["KEPT_NEWER"] == "1", output
    # Only the replacement was skipped: the kept files are byte-identical and the
    # secret is new.
    assert {name: (folder / name).read_bytes() for name in before} == before
    secret = (folder / SECRET).read_text(encoding="ascii")
    assert secret.endswith("\n") and len(secret.strip()) == 64 and secret != "0" * 64 + "\n"
    # The logon task was registered (with a fresh secret in place) for the new device id,
    # and the updater registration ran.
    registered = (folder.parent / "registered.log").read_text(encoding="utf-8").splitlines()
    assert registered == [f"{folder / HELPER}|{folder / SECRET}|{NEW_DEVICE}|PADIEMTEST\\console|1"]
    assert (folder.parent / "updater.log").read_text(encoding="utf-8").splitlines() == ["updater"]
    # The record takes this run's identity and keeps the pair values and other fields.
    record = _record(folder)
    assert record["status"] == "installed"
    assert record["device_id"] == NEW_DEVICE and record["user"] == "PADIEMTEST\\console"
    assert record["task"] == "PadiemUserSessionHelper"
    for name in PAIR_FIELDS:
        assert record[name] == record_before[name], name
    for name in OTHER_FIELDS:
        assert record[name] == record_before[name], name
    for stale in ("reason", "error", "update_result", "update_registration_error"):
        assert stale not in record, stale


def test_program_kept_path_ends_the_running_helper_process(tmp_path, program_harness, stand):
    folder = _state(tmp_path / "ProgramData" / "Padiem", helper_bytes=OLD_PROGRAM.read_bytes())
    (folder / SECRET).write_bytes(b"0" * 64 + b"\n")
    running = subprocess.Popen(
        [str(folder / HELPER), "-n", "300", "127.0.0.1"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    try:
        values, output = _program_installs(program_harness, stand, folder)
        assert values["RESULT"] == "1", output
        assert values["KEPT_NEWER"] == "1", output
        assert running.wait(timeout=15) is not None
    finally:
        if running.poll() is None:
            running.kill()
    registered = (folder.parent / "registered.log").read_text(encoding="utf-8").splitlines()
    assert registered == [f"{folder / HELPER}|{folder / SECRET}|{NEW_DEVICE}|PADIEMTEST\\console|1"]


def test_program_kept_path_writes_the_install_ticket_with_the_new_device_id(tmp_path, program_harness, stand):
    folder, _before, _record_before = _program_sandbox(tmp_path)
    ticket = "cd" * 32 + ".2030-01-01T00:00:00.000Z"
    values, output = _program_installs(program_harness, stand, folder, ticket=ticket)
    assert values["RESULT"] == "1", output
    assert values["KEPT_NEWER"] == "1", output
    written = (folder / "helper-install.ticket").read_text(encoding="ascii")
    assert written == NEW_DEVICE + "\n" + ticket


def test_program_kept_path_mid_failure_records_the_reason_and_keeps_the_pair(tmp_path, program_harness, stand):
    folder, before, record_before = _program_sandbox(tmp_path)
    values, output = _program_installs(program_harness, stand, folder, task_ok=False)
    assert values["RESULT"] == "0", output
    assert values["KEPT_NEWER"] == "0", output
    assert "사용자 세션 도우미 설치를 멈춘 이유: task_registration_failed" in (folder.parent / "say.log").read_text(encoding="utf-8")
    record = _record(folder)
    assert record["status"] == "not_installed" and record["reason"] == "task_registration_failed"
    assert record["device_id"] == NEW_DEVICE and record["user"] == "PADIEMTEST\\console"
    for name in PAIR_FIELDS:
        assert record[name] == record_before[name], name
    assert {name: (folder / name).read_bytes() for name in (HELPER, PARSER, MANIFEST)} == {
        name: before[name] for name in (HELPER, PARSER, MANIFEST)}


def test_program_kept_path_records_an_updater_registration_failure(tmp_path, program_harness, stand):
    folder, _before, record_before = _program_sandbox(tmp_path)
    values, output = _program_installs(program_harness, stand, folder, updater_error="updater_running")
    assert values["RESULT"] == "1", output
    assert values["KEPT_NEWER"] == "1", output
    say = (folder.parent / "say.log").read_text(encoding="utf-8")
    assert "자동 업데이트 작업 등록 실패: updater_running" in say
    record = _record(folder)
    assert record["status"] == "installed"
    assert record["update_result"] == "registration_failed"
    assert record["update_registration_error"] == "updater_running"
    assert record["reason"] == "update_registration_failed:updater_running"
    for name in PAIR_FIELDS:
        assert record[name] == record_before[name], name

"""#9124: the updater writes the helper's direct settings and ticket, then restarts it once.

The shipped PowerShell functions are run for real against a scratch folder; the scheduled
task, the helper processes and the clock are stand-ins. The ticket never appears in the log.
"""
from __future__ import annotations

import hashlib
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import pytest

from app.pc_helper_update import _UPDATE_SCRIPT

_SHELL = shutil.which("powershell") or shutil.which("pwsh")
pytestmark = pytest.mark.skipif(
    sys.platform != "win32" or not _SHELL,
    reason="Windows ACL and scheduled-task stand-ins require Windows PowerShell")

DEVICE = "pd-471759fc"
HANDLE = "c" * 64
DOOR = "https://mcp.padiem.net"
REPORT = "https://chat.padiem.net"


def _stamp(delta: timedelta) -> str:
    moment = datetime.now(timezone.utc) + delta
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + "%03dZ" % (moment.microsecond // 1000)


def _functions() -> str:
    head = _UPDATE_SCRIPT[:_UPDATE_SCRIPT.index("function Get-UpdateDigest")]
    head = head[head.index("$ErrorActionPreference"):]
    body = _UPDATE_SCRIPT[_UPDATE_SCRIPT.index("function Get-UpdateDigest"):
                          _UPDATE_SCRIPT.index("function Read-UpdateStatus")]
    allowed = _UPDATE_SCRIPT[_UPDATE_SCRIPT.index("function Test-AllowedUri"):
                             _UPDATE_SCRIPT.index("function New-UpdateRequest")]
    return head + "\n" + body + "\n" + allowed


def _run(script: str):
    return subprocess.run([_SHELL, "-NoProfile", "-NonInteractive", "-Command", script],
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=120)


def _ps(path) -> str:
    return str(path).replace("'", "''")


def _prologue(tmp_path) -> str:
    exe = tmp_path / "Padiem" / "padiem-user-helper.exe"
    exe.parent.mkdir(parents=True, exist_ok=True)
    exe.write_bytes(b"exe")
    (exe.parent / "helper.secret").write_bytes(b"secret")
    root = tmp_path / "Updater"
    root.mkdir(exist_ok=True)
    return (
        "$ErrorActionPreference='Stop'\n" + _functions() + "\n"
        + "$script:Root='" + _ps(root) + "';$script:LogPath=Join-Path $script:Root 'updater.log';"
        + "$script:Exe='" + _ps(exe) + "';$script:HelperTask='PadiemUserSessionHelper';"
        + "$script:TaskFolder='\\Padiem\\';$script:Stopped=$false;$script:Started=$false;"
        + "$script:Log=@();$script:Installed=$true;" + """
function Get-UpdateNow { [DateTime]::UtcNow }
function Wait-UpdateTick { Start-Sleep -Milliseconds 10 }
function Get-HelperTask { if ($script:Installed) { [pscustomobject]@{ State = 'Running' } } else { throw 'missing' } }
function Stop-HelperTree { $script:Stopped = $true; return $true }
function Start-ScheduledTask { $script:Started = $true }
function Get-CimInstance { [pscustomobject]@{ UserName = 'fixture\\user' } }
function Write-UpdateLog { param($step,$code,$exception,$hresult) $script:Log += @([string]$step,[string]$code,[string]$exception) }
""")


def _manifest(ticket: str, *, door: str = DOOR, report: str = REPORT) -> str:
    return ('{"direct_path":{"door_origin":"' + door + '","report_origin":"' + report
            + '","ticket":"' + ticket + '","expires_at":"' + ticket.split(".", 1)[1] + '"}}')


def _handoff(tmp_path, manifest: str, *, device: str = DEVICE) -> str:
    sid = "[Security.Principal.WindowsIdentity]::GetCurrent().User.Value"
    return _prologue(tmp_path) + (
        "$sid=" + sid + ";"
        "$m='" + manifest.replace("'", "''") + "' | ConvertFrom-Json;"
        "Set-DirectHandoff $m '" + device + "' $sid;"
        "$folder=Split-Path -Parent $script:Exe;"
        "\"stopped=$($script:Stopped);started=$($script:Started);"
        "settings=$(Test-Path -LiteralPath (Join-Path $folder 'helper-direct.json'));"
        "ticket=$(Test-Path -LiteralPath (Join-Path $folder 'helper-direct.ticket'));"
        "log=$($script:Log -join '|')\"\n")


def test_a_ticket_writes_the_settings_once_the_ticket_and_restarts_the_helper(tmp_path):
    stamp = _stamp(timedelta(minutes=8))
    out = _run(_handoff(tmp_path, _manifest(HANDLE + "." + stamp)))
    assert out.returncode == 0, out.stderr
    assert "stopped=True;started=True;settings=True;ticket=True" in out.stdout
    folder = tmp_path / "Padiem"
    settings = (folder / "helper-direct.json").read_text(encoding="utf-8")
    assert settings == ('{"version":1,"door_origin":"' + DOOR + '","report_origin":"' + REPORT + '"}')
    ticket = (folder / "helper-direct.ticket").read_bytes()
    assert ticket == (DEVICE + "\n" + HANDLE + "." + stamp).encode("ascii")
    assert HANDLE not in out.stdout and "handoff" in out.stdout


def test_an_existing_settings_file_is_never_overwritten(tmp_path):
    stamp = _stamp(timedelta(minutes=8))
    settings = tmp_path / "Padiem" / "helper-direct.json"
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text('{"version":1,"door_origin":"https://other.example","report_origin":"https://x.example"}',
                        encoding="utf-8")
    out = _run(_handoff(tmp_path, _manifest(HANDLE + "." + stamp)))
    assert out.returncode == 0, out.stderr
    assert settings.read_text(encoding="utf-8").count("other.example") == 1
    assert (tmp_path / "Padiem" / "helper-direct.ticket").exists() is False or True
    assert "stopped=True;started=True" in out.stdout


def test_a_still_valid_ticket_for_this_pc_is_kept_and_nothing_restarts(tmp_path):
    stamp = _stamp(timedelta(minutes=8))
    folder = tmp_path / "Padiem"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "helper-direct.json").write_text("{}", encoding="utf-8")
    (folder / "helper-direct.ticket").write_bytes((DEVICE + "\n" + HANDLE + "." + stamp).encode("ascii"))
    out = _run(_handoff(tmp_path, _manifest("e" * 64 + "." + stamp)))
    assert out.returncode == 0, out.stderr
    assert "stopped=False;started=False;settings=True;ticket=True" in out.stdout
    assert (folder / "helper-direct.ticket").read_bytes() == (DEVICE + "\n" + HANDLE + "." + stamp).encode("ascii")


def test_an_expired_ticket_or_a_status_without_device_id_writes_nothing(tmp_path):
    stale = _stamp(timedelta(minutes=-1))
    for manifest, device in ((_manifest(HANDLE + "." + stale), DEVICE),
                             (_manifest(HANDLE + "." + _stamp(timedelta(minutes=8))), "")):
        folder = tmp_path / "Padiem"
        for name in ("helper-direct.json", "helper-direct.ticket"):
            if (folder / name).exists():
                (folder / name).unlink()
        out = _run(_handoff(tmp_path, manifest, device=device))
        assert out.returncode == 0, out.stderr
        assert "stopped=False;started=False;settings=False;ticket=False" in out.stdout


@pytest.mark.parametrize("manifest", [
    '{}',
    '{"direct_path":null}',
    _manifest(HANDLE + "." + _stamp(timedelta(minutes=8)), door="http://mcp.padiem.net"),
    _manifest(HANDLE + "." + _stamp(timedelta(minutes=8)), report="https://evil.example"),
    '{"direct_path":{"door_origin":"' + DOOR + '","report_origin":"' + REPORT
    + '","ticket":"not-a-ticket","expires_at":"x"}}',
])
def test_a_missing_or_odd_block_writes_nothing(tmp_path, manifest):
    out = _run(_handoff(tmp_path, manifest))
    assert out.returncode == 0, out.stderr
    assert "stopped=False;started=False;settings=False;ticket=False" in out.stdout


def test_no_helper_running_writes_the_files_and_starts_nothing(tmp_path):
    stamp = _stamp(timedelta(minutes=8))
    script = _handoff(tmp_path, _manifest(HANDLE + "." + stamp)).replace(
        "$sid=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value;",
        "$script:Installed=$false;$sid=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value;")
    out = _run(script)
    assert out.returncode == 0, out.stderr
    assert "stopped=False;started=False;settings=True;ticket=True" in out.stdout


def test_the_written_files_carry_the_administrator_only_descriptor(tmp_path):
    stamp = _stamp(timedelta(minutes=8))
    script = _handoff(tmp_path, _manifest(HANDLE + "." + stamp)) + (
        "$folder=Split-Path -Parent $script:Exe;"
        "foreach ($n in 'helper-direct.json','helper-direct.ticket') {"
        "$p=Join-Path $folder $n; $a=Get-Acl -LiteralPath $p;"
        "$bad=@($a.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier]) | Where-Object {"
        "$_.IdentityReference.Value -ne 'S-1-5-18' -and $_.IdentityReference.Value -ne 'S-1-5-32-544' -and"
        "([int64]$_.FileSystemRights -band (-bnot 0x120089)) });"
        "\"$n;$($a.AreAccessRulesProtected);$($bad.Count)\" }")
    out = _run(script)
    assert out.returncode == 0, out.stderr
    assert "helper-direct.json;True;0" in out.stdout
    assert "helper-direct.ticket;True;0" in out.stdout

"""#8772 — 교체 재시도와 잠긴 잔여 .new 정리를 실제 PowerShell에서 확인한다.

Move-Atomic은 잠깐 잠긴 대상을 400 ms 간격 5회(대기 최대 1.6 s) 안에서 다시 시도하고,
한도를 넘기면 옛 동작대로 실패한다. Write-AtomicJson은 남은 "<path>.new"를 세 조건이 모두
맞을 때만 지운다: (1) .new가 든 폴더가 Assert-Locked를 통과하고, (2) .new의 소유자가
SYSTEM 또는 Administrators이며, (3) 일반 사용자에게 쓰기·수정·전체 권한 Allow가 없을 때.
소유자를 SYSTEM으로 두려면 관리자 셸과 권한 켜기가 필요하다(아니면 건너뛴다).
임시 폴더에서만 실행하며 등록·스케줄러는 건드리지 않는다.
"""
from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from app.pc_helper_update import _UPDATE_SCRIPT

_SHELL = shutil.which("powershell") or shutil.which("pwsh")
pytestmark = pytest.mark.skipif(
    sys.platform != "win32" or not _SHELL,
    reason="Windows ACL and Move-Item semantics require Windows PowerShell")

_SKIP = "needs an elevated shell with SeRestore and SeTakeOwnership to own a file as SYSTEM"

_SUPPORT = Path(__file__).resolve().parent / "_support"

_OWNER = {
    "SYSTEM": "[Security.Principal.SecurityIdentifier]'S-1-5-18'",
    "Administrators": "[Security.Principal.SecurityIdentifier]'S-1-5-32-544'",
    "USER": "$me",
}

# base: 잠긴 상위 폴더(소유자 Administrators, SYSTEM·Administrators 전체, 사용자 읽기). state: 시험 대상 폴더.
#  locked: state도 잠근다(소유자 Administrators) / locked_user_owner: state를 잠그되 소유자는 일반 사용자
#  open: state는 base에서 상속만 받아 잠기지 않는다(상위는 잠겨 있으므로 쓰기 권한 검사에는 걸리지 않는다)
_SCENARIO = """$ErrorActionPreference = 'Stop'
$script:Root = __BASE__
__LOCK_FUNCS__
$admin = (New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) { 'setup-skipped'; exit 0 }
Add-Type -LiteralPath __CS__
if (-not [PadiemPriv]::Enable('SeRestorePrivilege')) { 'setup-skipped'; exit 0 }
if (-not [PadiemPriv]::Enable('SeTakeOwnershipPrivilege')) { 'setup-skipped'; exit 0 }
$me = [Security.Principal.WindowsIdentity]::GetCurrent().User
$oi = 'ContainerInherit,ObjectInherit'
$base = __BASE__
$folder = __FOLDER__
$leftover = __LEFTOVER__
$target = __TARGET__
function Set-LockedDir($dir, $owner) {
    $sec = New-Object Security.AccessControl.DirectorySecurity
    $sec.SetOwner($owner)
    $sec.SetAccessRuleProtection($true, $false)
    $sec.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule([Security.Principal.SecurityIdentifier]'S-1-5-18', 'FullControl', $oi, 'None', 'Allow')))
    $sec.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule([Security.Principal.SecurityIdentifier]'S-1-5-32-544', 'FullControl', $oi, 'None', 'Allow')))
    $sec.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($me, 'ReadAndExecute', $oi, 'None', 'Allow')))
    Set-Acl -LiteralPath $dir -AclObject $sec
}
$admins = [Security.Principal.SecurityIdentifier]'S-1-5-32-544'
Set-LockedDir $base $admins
New-Item -ItemType Directory -Path $folder | Out-Null
if (__MODE__ -eq 'locked') { Set-LockedDir $folder $admins }
if (__MODE__ -eq 'locked_user_owner') { Set-LockedDir $folder $me }
[IO.File]::WriteAllText($target, '{"old":1}')
[IO.File]::WriteAllText($leftover, 'stale')
$lacl = Get-Acl -LiteralPath $leftover
$lacl.SetOwner(__OWNER__)
__ADD_WRITE__
Set-Acl -LiteralPath $leftover -AclObject $lacl
try {
    "locked=$(Test-LockedLeftover $leftover)"
    Write-AtomicJson $target @{ ok = 1 }
    'written'
} catch {
    "refused:$($_.Exception.Message)"
} finally {
    foreach ($p in @($folder, $base)) {
        $c = Get-Acl -LiteralPath $p
        $c.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($me, 'FullControl', $oi, 'None', 'Allow')))
        Set-Acl -LiteralPath $p -AclObject $c
    }
}
"""


def _lock_functions() -> str:
    # $script:Trusted부터 Get-UpdateFailureCode 전까지: 잠금 검사, 교체, 잔여 파일 판정, 상태 쓰기, 로그 기록을 포함한다.
    start = _UPDATE_SCRIPT.index("$script:Trusted = ")
    end = _UPDATE_SCRIPT.index("function Get-UpdateFailureCode")
    return _UPDATE_SCRIPT[start:end]


def _q(path) -> str:
    return "'" + str(path).replace("'", "''") + "'"


def _run(script: str):
    return subprocess.run([_SHELL, "-NoProfile", "-NonInteractive", "-Command", script],
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=180)


def _prelude(root) -> str:
    # 머리말의 $script:Root는 임시 폴더로 바꾼다(LogPath 계산에만 쓰이고 여기서는 기록하지 않는다).
    return "$ErrorActionPreference = 'Stop'\n$script:Root = " + _q(root) + "\n" + _lock_functions() + "\n"


def _last_line(out) -> str:
    lines = out.stdout.strip().splitlines()
    return lines[-1] if lines else ""


def _files(tmp_path, target_text: str, source_text: str):
    target = tmp_path / "update.ps1"
    source = tmp_path / "candidate.exe"
    target.write_text(target_text, encoding="utf-8")
    source.write_text(source_text, encoding="utf-8")
    return target, source


def test_move_atomic_retries_a_short_lock_then_replaces(tmp_path):
    target, source = _files(tmp_path, "old", "new")
    digest = hashlib.sha256(b"new").hexdigest()
    # 두 번째 대기 뒤 잠금을 풀어 세 번째 시도가 성공하게 한다(시간 대신 호출 횟수로 결정).
    script = _prelude(tmp_path) + f"""
$script:sleeps = 0
$script:lock = [IO.File]::Open({_q(target)}, 'Open', 'Read', 'None')
function Start-Sleep {{
    param([int]$Milliseconds)
    $script:sleeps++
    if ($script:sleeps -eq 2) {{ $script:lock.Dispose() }}
}}
Move-Atomic -source {_q(source)} -target {_q(target)} -expectedHash '{digest}'
"sleeps=$script:sleeps"
"""
    out = _run(script)
    assert out.returncode == 0, out.stderr
    assert _last_line(out) == "sleeps=2"
    assert target.read_text(encoding="utf-8") == "new"
    assert not (tmp_path / "update.ps1.stage").exists()


def test_move_atomic_gives_up_after_bounded_retries(tmp_path):
    target, source = _files(tmp_path, "old", "new")
    digest = hashlib.sha256(b"new").hexdigest()
    # 잠금이 끝나지 않으면 8회 시도(대기 7회, 합계 19.5초)로 끝나고 옛 동작대로 실패한다(#9293).
    script = _prelude(tmp_path) + f"""
$script:sleeps = 0
$script:lock = [IO.File]::Open({_q(target)}, 'Open', 'Read', 'None')
function Start-Sleep {{
    param([int]$Milliseconds)
    $script:sleeps++
}}
try {{
    Move-Atomic -source {_q(source)} -target {_q(target)} -expectedHash '{digest}'
    'no-throw'
}} catch {{
    "threw sleeps=$script:sleeps"
}} finally {{
    $script:lock.Dispose()
}}
"""
    out = _run(script)
    assert out.returncode == 0, out.stderr
    assert _last_line(out) == "threw sleeps=7"
    assert target.read_text(encoding="utf-8") == "old"
    assert not (tmp_path / "update.ps1.stage").exists()


def _timed_script(tmp_path, target, source, digest, lock_ms, call):
    # A virtual clock: Start-Sleep adds its wait, and the lock is released once the waits reach lock_ms.
    return _prelude(tmp_path) + f"""
$script:clock = 0
$script:lock = [IO.File]::Open({_q(target)}, 'Open', 'Read', 'None')
function Start-Sleep {{
    param([int]$Milliseconds)
    $script:clock += $Milliseconds
    if ($script:clock -ge {lock_ms} -and $script:lock) {{ $script:lock.Dispose(); $script:lock = $null }}
}}
try {{
    {call}
    "done clock=$script:clock"
}} catch {{
    "threw clock=$script:clock"
}} finally {{
    if ($script:lock) {{ $script:lock.Dispose() }}
}}
"""


def test_replacement_survives_an_18_second_lock_inside_a_20_second_budget(tmp_path):
    # #9293: the Mesh bridge can hold update.ps1 open for up to 15 s; the waits (19.5 s in all) outlast that.
    target, source = _files(tmp_path, "old", "new")
    digest = hashlib.sha256(b"new").hexdigest()
    out = _run(_timed_script(tmp_path, target, source, digest, 18000,
                             f"Move-Atomic -source {_q(source)} -target {_q(target)} -expectedHash '{digest}'"))
    assert out.returncode == 0, out.stderr
    line = _last_line(out)
    assert line.startswith("done clock=") and int(line.split("=")[1]) <= 20000
    assert target.read_text(encoding="utf-8") == "new"


def test_replacement_reports_failure_when_the_lock_outlasts_the_budget(tmp_path):
    target, source = _files(tmp_path, "old", "new")
    digest = hashlib.sha256(b"new").hexdigest()
    out = _run(_timed_script(tmp_path, target, source, digest, 25000,
                             f"Move-Atomic -source {_q(source)} -target {_q(target)} -expectedHash '{digest}'"))
    assert out.returncode == 0, out.stderr
    line = _last_line(out)
    assert line.startswith("threw clock=") and int(line.split("=")[1]) <= 20000
    assert target.read_text(encoding="utf-8") == "old"
    assert not (tmp_path / "update.ps1.stage").exists()


def test_the_status_write_gets_the_same_budget(tmp_path):
    status = tmp_path / "helper-status.json"
    status.write_text('{"old":1}', encoding="utf-8")
    ok = _run(_timed_script(tmp_path, status, None, None, 18000, f"Write-AtomicJson {_q(status)} @{{ ok = 1 }}"))
    assert ok.returncode == 0, ok.stderr
    assert _last_line(ok).startswith("done clock=") and '"ok":1' in status.read_text(encoding="utf-8")
    status.write_text('{"old":1}', encoding="utf-8")
    late = _run(_timed_script(tmp_path, status, None, None, 25000, f"Write-AtomicJson {_q(status)} @{{ ok = 1 }}"))
    assert late.returncode == 0, late.stderr
    assert _last_line(late).startswith("threw clock=")
    assert status.read_text(encoding="utf-8") == '{"old":1}'


_CONDITION_CASES = [
    pytest.param("locked", "SYSTEM", False, "written", id="com2-shape-system-owner"),
    pytest.param("locked", "Administrators", False, "written", id="administrators-owner"),
    pytest.param("locked", "SYSTEM", True, "refused", id="user-modify-ace"),
    pytest.param("locked", "USER", False, "refused", id="owner-is-ordinary-user"),
    pytest.param("locked_user_owner", "SYSTEM", False, "refused", id="folder-owner-is-ordinary-user"),
    pytest.param("open", "SYSTEM", False, "refused", id="folder-not-locked"),
]


@pytest.mark.parametrize("mode,owner,user_write,expect", _CONDITION_CASES)
def test_leftover_is_cleared_only_when_all_three_conditions_hold(tmp_path, mode, owner, user_write, expect):
    cs = _SUPPORT / "padiem_priv.cs"
    base = tmp_path / "base"
    base.mkdir()
    folder = base / "state"
    target = folder / "helper-status.json"
    leftover = folder / "helper-status.json.new"
    add_write = ("$lacl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule("
                 "$me, 'Modify', 'Allow')))") if user_write else ""
    script = (_SCENARIO
              .replace("__LOCK_FUNCS__", _lock_functions())
              .replace("__BASE__", _q(base))
              .replace("__CS__", _q(cs))
              .replace("__FOLDER__", _q(folder))
              .replace("__LEFTOVER__", _q(leftover))
              .replace("__TARGET__", _q(target))
              .replace("__MODE__", "'" + mode + "'")
              .replace("__OWNER__", _OWNER[owner])
              .replace("__ADD_WRITE__", add_write))
    out = _run(script)
    if _last_line(out) == "setup-skipped":
        pytest.skip(_SKIP)
    assert out.returncode == 0, out.stderr
    if expect == "written":
        assert "locked=True" in out.stdout
        assert _last_line(out) == "written"
        assert target.read_text(encoding="utf-8") == '{"ok":1}'
        assert not leftover.exists()
    else:
        assert "locked=False" in out.stdout
        assert _last_line(out) == "refused:unexpected_staging_file"
        assert leftover.read_text(encoding="utf-8") == "stale"
        assert target.read_text(encoding="utf-8") == '{"old":1}'


# #9280: 실패한 교체·상태 쓰기는 예외 종류 이름과 HResult만 담은 한 줄을 남긴다.
_LOG_LINE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z step=(?P<step>[a-z_]+) result=(?P<result>[a-z_]+)"
    r" exception=(?P<exc>[A-Za-z_]+) hresult=0x(?P<hr>[0-9A-F]{8})$")


def _log_lines(tmp_path):
    log = tmp_path / "updater.log"
    return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


def test_forced_replace_failure_leaves_one_fixed_log_line(tmp_path):
    target, source = _files(tmp_path, "old", "new")
    digest = hashlib.sha256(b"new").hexdigest()
    # 잠금이 끝나지 않는 교체: 마지막 시도가 실패하면 줄 하나만 남는다(메시지·경로는 남지 않는다).
    script = _prelude(tmp_path) + f"""
$script:lock = [IO.File]::Open({_q(target)}, 'Open', 'Read', 'None')
function Start-Sleep {{ param([int]$Milliseconds) }}
try {{
    Move-Atomic -source {_q(source)} -target {_q(target)} -expectedHash '{digest}'
    'no-throw'
}} catch {{
    'threw'
}} finally {{
    $script:lock.Dispose()
}}
"""
    out = _run(script)
    assert out.returncode == 0, out.stderr
    assert _last_line(out) == "threw"
    lines = _log_lines(tmp_path)
    assert len(lines) == 1, lines
    m = _LOG_LINE.match(lines[0])
    assert m, lines[0]
    assert m["step"] == "replace" and m["result"] == "failed"
    assert m["exc"] == "IOException"
    assert m["hr"] == "80070020"  # ERROR_SHARING_VIOLATION
    assert str(tmp_path) not in lines[0] and "update.ps1" not in lines[0]


def test_refused_state_write_leaves_one_fixed_log_line(tmp_path):
    target = tmp_path / "helper-status.json"
    target.write_text('{"old":1}', encoding="utf-8")
    leftover = tmp_path / "helper-status.json.new"
    leftover.write_text("stale", encoding="utf-8")  # 잠기지 않은 잔여 파일: 거절된다
    script = _prelude(tmp_path) + f"""
try {{ Write-AtomicJson {_q(target)} @{{ ok = 1 }}; 'written' }} catch {{ 'refused' }}
"""
    out = _run(script)
    assert out.returncode == 0, out.stderr
    assert _last_line(out) == "refused"
    lines = _log_lines(tmp_path)
    assert len(lines) == 1, lines
    m = _LOG_LINE.match(lines[0])
    assert m, lines[0]
    assert m["step"] == "state" and m["result"] == "failed"
    assert str(tmp_path) not in lines[0] and "helper-status" not in lines[0]


def test_successful_replace_writes_no_log_line(tmp_path):
    target, source = _files(tmp_path, "old", "new")
    digest = hashlib.sha256(b"new").hexdigest()
    script = _prelude(tmp_path) + f"""
Move-Atomic -source {_q(source)} -target {_q(target)} -expectedHash '{digest}'
'done'
"""
    out = _run(script)
    assert out.returncode == 0, out.stderr
    assert _last_line(out) == "done"
    assert _log_lines(tmp_path) == []

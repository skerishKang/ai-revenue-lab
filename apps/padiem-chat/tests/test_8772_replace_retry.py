"""#8772 — 교체 재시도와 잠긴 잔여 .new 정리를 실제 PowerShell에서 확인한다.

Move-Atomic은 잠깐 잠긴 대상을 400 ms 간격 5회(대기 최대 1.6 s) 안에서 다시 시도하고,
한도를 넘기면 옛 동작대로 실패한다. Write-AtomicJson은 잠긴 ACL이 걸린 잔여 .new만
지우고, 잠기지 않은 잔여 파일은 계속 거절한다. 잠긴 잔여 파일은 소유자를
Administrators로 두어야 하므로 관리자 셸에서만 실행된다(아니면 건너뛴다).
임시 폴더에서만 실행하며 등록·스케줄러는 건드리지 않는다.
"""
from __future__ import annotations

import hashlib
import shutil
import subprocess
import sys

import pytest

from app.pc_helper_update import _UPDATE_SCRIPT

_SHELL = shutil.which("powershell") or shutil.which("pwsh")
pytestmark = pytest.mark.skipif(
    sys.platform != "win32" or not _SHELL,
    reason="Windows ACL and Move-Item semantics require Windows PowerShell")

# 템플릿의 잠긴 상태와 같은 모양: 소유자 Administrators, SYSTEM·Administrators만 접근.
_LOCKED_SDDL = "O:BAG:SYD:P(A;;FA;;;SY)(A;;FA;;;BA)"
_SKIP_NOT_ELEVATED = "needs an elevated shell to own the staging file as Administrators"


def _lock_functions() -> str:
    # $script:Trusted부터 Get-LogToken 전까지: Assert-Locked, Move-Atomic, Write-AtomicJson을 포함한다.
    start = _UPDATE_SCRIPT.index("$script:Trusted = ")
    end = _UPDATE_SCRIPT.index("function Get-LogToken")
    return _UPDATE_SCRIPT[start:end]


def _q(path) -> str:
    return "'" + str(path).replace("'", "''") + "'"


def _run(script: str):
    return subprocess.run([_SHELL, "-NoProfile", "-NonInteractive", "-Command", script],
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=120)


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
    # 잠금이 끝나지 않으면 5회 시도(대기 4회)로 끝나고 옛 동작대로 실패한다.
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
    assert _last_line(out) == "threw sleeps=4"
    assert target.read_text(encoding="utf-8") == "old"
    assert not (tmp_path / "update.ps1.stage").exists()


def test_locked_leftover_is_cleared_then_write_proceeds(tmp_path):
    target = tmp_path / "helper-status.json"
    target.write_text('{"old":1}', encoding="utf-8")
    leftover = tmp_path / "helper-status.json.new"
    leftover.write_text("stale", encoding="utf-8")
    script = _prelude(tmp_path) + f"""
try {{ Set-UpdateAcl {_q(leftover)} '{_LOCKED_SDDL}' }} catch {{ 'setup-skipped'; exit 0 }}
"locked=$(Test-LockedLeftover {_q(leftover)})"
Write-AtomicJson {_q(target)} @{{ ok = 1 }}
'written'
"""
    out = _run(script)
    if _last_line(out) == "setup-skipped":
        pytest.skip(_SKIP_NOT_ELEVATED)
    assert out.returncode == 0, out.stderr
    assert "locked=True" in out.stdout
    assert _last_line(out) == "written"
    assert target.read_text(encoding="utf-8") == '{"ok":1}'
    assert not leftover.exists()


@pytest.mark.parametrize("mode", ["inherited", "user_read"])
def test_unlocked_leftover_is_still_refused(tmp_path, mode):
    target = tmp_path / "helper-status.json"
    target.write_text('{"old":1}', encoding="utf-8")
    leftover = tmp_path / "helper-status.json.new"
    leftover.write_text("stale", encoding="utf-8")
    # inherited: 잠기지 않은(상속 ACL) 잔여 파일. user_read: 보호돼 있지만 사용자 읽기 ACE가 붙은 잔여 파일.
    if mode == "user_read":
        setup = ("$sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value\n"
                 f"try {{ Set-UpdateAcl {_q(leftover)} ('{_LOCKED_SDDL}' + '(A;;FR;;;' + $sid + ')') }}"
                 " catch { 'setup-skipped'; exit 0 }\n")
    else:
        setup = ""
    script = _prelude(tmp_path) + setup + f"""
"locked=$(Test-LockedLeftover {_q(leftover)})"
try {{ Write-AtomicJson {_q(target)} @{{ ok = 1 }}; 'written' }} catch {{ "refused:$($_.Exception.Message)" }}
"""
    out = _run(script)
    if _last_line(out) == "setup-skipped":
        pytest.skip(_SKIP_NOT_ELEVATED)
    assert out.returncode == 0, out.stderr
    assert "locked=False" in out.stdout
    assert _last_line(out) == "refused:unexpected_staging_file"
    assert leftover.read_text(encoding="utf-8") == "stale"
    assert target.read_text(encoding="utf-8") == '{"old":1}'

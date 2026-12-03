"""#71 폴더 삭제를 휴지통으로 보낸다 (pc_delete 가 source_remaining 으로 실패하던 문제).

- 명령 생성 시험(어디서나 실행): 삭제 명령이 폴더를 휴지통으로 보내는 분기를 가지고,
  폴더 안에 바로가기(정션·심볼릭 링크)가 있으면 아무것도 바꾸기 전에 거절하는지 본다.
- 실제 Windows PowerShell 시험(Windows 전용): 임시 폴더(파일 2개 + 하위 폴더)를 실제 휴지통으로
  보낸다. 휴지통에 들어가므로 이름을 시험용 접두어(padiem-test71-)로 짓고, 시험 뒤에는
  휴지통에 남겨 둔다(휴지통을 비우는 자동 동작은 넣지 않는다).
- 검증 시험: 폴더 삭제의 확인 판정은 원본 경로가 없고 백업 폴더가 있을 때 검증됨이다.
  파일 삭제는 백업이 파일이어야 한다는 기존 기대값을 그대로 둔다.
"""
from __future__ import annotations

import base64
import json
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from app.oracle_mesh_pc_write import PC_WRITE_ACCOUNT_PREFIX, _pc_write_command
from padiem_ai_core.pc_action_verification import verify_pc_action

ROOT = r"C:\work-root"
BACKUP = r"C:\work-backup"
POWERSHELL = ["powershell", "-NoProfile", "-NonInteractive", "-nologo", "-command", "-"]
LINK_REFUSAL = "바로가기 폴더"


# ── 명령 생성 시험 (플랫폼 무관) ──────────────────────────────────────────────


def test_delete_command_sends_a_folder_to_the_recycle_bin():
    command = _pc_write_command(
        op="delete", root=ROOT, target=ROOT + "\\폴더", backup_dir=BACKUP, relative="폴더")
    assert "Microsoft.VisualBasic.FileIO.FileSystem]::DeleteDirectory" in command
    assert "'SendToRecycleBin'" in command
    # 파일 삭제 분기는 그대로 남는다.
    assert "Remove-Item -LiteralPath $target -Force" in command


def test_delete_command_backs_up_a_folder_recursively():
    command = _pc_write_command(
        op="delete", root=ROOT, target=ROOT + "\\폴더", backup_dir=BACKUP, relative="폴더")
    assert "Copy-Item -LiteralPath $source_to_keep -Destination $backup -Force -Recurse" in command


def test_delete_command_checks_links_inside_a_folder_before_any_change():
    command = _pc_write_command(
        op="delete", root=ROOT, target=ROOT + "\\폴더", backup_dir=BACKUP, relative="폴더")
    # 하위 바로가기 검사는 범위 가드 단계에 있어야 백업·삭제 전에 거절한다.
    guard_at = command.index("Test-PadiemLinks")
    assert guard_at < command.index("Copy-Item")
    assert guard_at < command.index("DeleteDirectory")


# ── 검증 시험 (플랫폼 무관) ───────────────────────────────────────────────────


def _delete_account(*, folder: bool, source_exists: bool = False,
                    backup_is_file: bool | None = False,
                    backup_is_dir: bool | None = False) -> dict:
    verification = {
        "version": 1, "status": "observed", "source_exists": source_exists,
        "target_exists": False, "target_is_file": False, "target_bytes": None,
        "target_sha256": None, "backup_exists": True,
        "backup_is_file": backup_is_file, "backup_is_dir": backup_is_dir,
    }
    return {"ok": True, "op": "delete", "reason": None, "target": "G:/x/폴더",
            "backup": "G:\\.padiem-backup\\2026-12-03\\stamp-폴더", "bytes": 0,
            "kind": "folder" if folder else "file", "verification": verification}


def _verdict(account: dict) -> dict:
    return verify_pc_action(
        operation="delete", path="G:/x/폴더", extra={}, account=account,
        state="done", termination="no_exit_code", exit_code=None)


def test_folder_delete_is_verified_when_the_source_is_gone_and_the_backup_is_a_folder():
    verdict = _verdict(_delete_account(folder=True, backup_is_file=False, backup_is_dir=True))
    assert verdict["status"] == "verified"


def test_folder_delete_still_fails_when_the_source_remains():
    verdict = _verdict(_delete_account(folder=True, source_exists=True,
                                       backup_is_file=False, backup_is_dir=True))
    assert verdict["status"] == "failed" and verdict["reason"] == "source_remaining"


def test_folder_delete_without_a_folder_backup_is_refused_by_verification():
    verdict = _verdict(_delete_account(folder=True, backup_is_file=False, backup_is_dir=False))
    assert verdict["status"] == "failed" and verdict["reason"] == "backup_missing"


def test_file_delete_still_needs_a_file_backup():
    verdict = _verdict(_delete_account(folder=False, backup_is_file=False, backup_is_dir=True))
    assert verdict["status"] == "failed" and verdict["reason"] == "backup_missing"


# ── 실제 Windows PowerShell 시험 ──────────────────────────────────────────────

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="runs real Windows PowerShell")


def _run_pc(command: str) -> dict:
    raw = subprocess.run(POWERSHELL, input=command.encode("utf-8"),
                         capture_output=True, timeout=240)
    text = raw.stdout.decode("utf-8", errors="replace")
    lines = [line for line in text.splitlines() if line.startswith(PC_WRITE_ACCOUNT_PREFIX)]
    assert lines, f"account line missing: rc={raw.returncode} out={text[:300]!r}"
    return json.loads(base64.b64decode(lines[-1][len(PC_WRITE_ACCOUNT_PREFIX):]))


def _recycle_bin_names() -> list[str]:
    script = ("$shell = New-Object -ComObject Shell.Application; $bin = $shell.Namespace(10); "
              "$names = @(); foreach ($item in $bin.Items()) { $names += $item.Name }; "
              "Write-Output ('NAMES=' + ($names -join '|'))")
    raw = subprocess.run(POWERSHELL, input=script.encode("utf-8"),
                         capture_output=True, timeout=240)
    text = raw.stdout.decode("utf-8", errors="replace")
    for line in text.splitlines():
        if line.startswith("NAMES="):
            return line[len("NAMES="):].split("|")
    raise AssertionError(f"recycle bin listing missing: {text[:300]!r}")


@windows_only
def test_real_folder_with_two_files_and_a_subfolder_goes_to_the_recycle_bin(tmp_path):
    marker = "padiem-test71-" + uuid.uuid4().hex[:8]
    root = tmp_path / "root"
    folder = root / marker
    (folder / "sub").mkdir(parents=True)
    (folder / "a.txt").write_bytes(b"A")
    (folder / "b.txt").write_bytes(b"B")
    (folder / "sub" / "c.txt").write_bytes(b"C")
    backup_dir = tmp_path / "backup"

    account = _run_pc(_pc_write_command(
        op="delete", root=str(root), target=str(folder), relative=marker,
        backup_dir=str(backup_dir)))

    assert account["ok"] is True, account
    assert account["verification"]["source_exists"] is False
    assert not folder.exists()
    backup = Path(account["backup"])
    assert (backup / "a.txt").read_bytes() == b"A"
    assert (backup / "sub" / "c.txt").read_bytes() == b"C"
    assert marker in _recycle_bin_names()


@windows_only
def test_folder_with_a_junction_inside_is_refused_before_any_change(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_bytes(b"K")
    root = tmp_path / "root"
    folder = root / ("padiem-test71-link-" + uuid.uuid4().hex[:8])
    folder.mkdir(parents=True)
    (folder / "a.txt").write_bytes(b"A")
    link = folder / "jump"
    made = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)],
                          capture_output=True)
    assert made.returncode == 0, made.stdout + made.stderr
    try:
        account = _run_pc(_pc_write_command(
            op="delete", root=str(root), target=str(folder), relative=folder.name,
            backup_dir=str(tmp_path / "backup")))
        assert account["ok"] is False
        assert LINK_REFUSAL in account["reason"]
        assert (outside / "keep.txt").read_bytes() == b"K"   # 링크 대상은 온전
        assert (folder / "a.txt").read_bytes() == b"A"       # 원본 폴더도 온전
        assert link.exists()
    finally:
        subprocess.run(["cmd", "/c", "rmdir", str(link)], capture_output=True)

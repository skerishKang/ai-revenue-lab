"""#110 — old connector backup date folders are pruned once per day."""
from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

from app.oracle_mesh_pc_attachment import attachment_commit_command
from app.oracle_mesh_pc_backup_prune import (
    BACKUP_PRUNE_FAILED_PREFIX,
    BACKUP_PRUNE_MARKER,
    BACKUP_RETENTION_DAYS,
)
from app.oracle_mesh_pc_write import PC_WRITE_ACCOUNT_PREFIX, _pc_write_command

HAS_POWERSHELL = os.name == "nt" and bool(shutil.which("powershell"))
POWERSHELL = ["powershell", "-NoProfile", "-NonInteractive", "-nologo", "-command", "-"]


def _command(*, root: Path, target: Path, backup_dir: Path, relative: str = "notes.txt",
             op: str = "write", destination: str | None = None) -> str:
    return _pc_write_command(
        op=op,
        root=str(root),
        target=str(target),
        relative=relative,
        backup_dir=str(backup_dir),
        destination=destination,
        content_b64=(base64.b64encode("새 내용".encode("utf-8")).decode("ascii")
                     if op == "write" else None),
    )


def _run_pc(command: str) -> tuple[dict, str]:
    done = subprocess.run(POWERSHELL, input=command.encode("utf-8"),
                          capture_output=True, timeout=120)
    text = done.stdout.decode("utf-8", "replace")
    lines = [line for line in text.splitlines() if line.startswith(PC_WRITE_ACCOUNT_PREFIX)]
    assert lines, f"account line missing: rc={done.returncode} out={text[:400]!r}"
    return json.loads(base64.b64decode(lines[-1][len(PC_WRITE_ACCOUNT_PREFIX):]).decode("utf-8")), text


def _write_backup_state(tmp_path: Path):
    today = date.today()
    root = tmp_path / "work"
    root.mkdir()
    backup_root = tmp_path / ".padiem-backup"
    backup_root.mkdir()
    backup_dir = backup_root / today.isoformat()
    backup_dir.mkdir()
    target = root / "notes.txt"
    target.write_bytes("원본 내용".encode("utf-8"))
    return today, root, backup_root, backup_dir, target


@pytest.mark.parametrize("op,relative,destination", [
    ("write", "notes.txt", None),
    ("edit", "notes.txt", None),
    ("move", "notes.txt", "moved.txt"),
    ("delete", "notes.txt", None),
])
def test_every_backup_builder_carries_the_once_a_day_prune(op, relative, destination):
    command = _pc_write_command(
        op=op,
        root=r"C:\work",
        target=r"C:\work\notes.txt",
        relative=relative,
        backup_dir=r"C:\.padiem-backup\2026-12-19",
        destination=(r"C:\work\moved.txt" if destination else None),
        content_b64=(base64.b64encode(b"x").decode("ascii") if op == "write" else None),
        old_text_b64=(base64.b64encode(b"old").decode("ascii") if op == "edit" else None),
        new_text_b64=(base64.b64encode(b"new").decode("ascii") if op == "edit" else None),
    )
    assert BACKUP_PRUNE_MARKER in command
    assert "SendToRecycleBin" in command
    assert "AddDays(-" + str(BACKUP_RETENTION_DAYS) + ")" in command
    assert "TryParseExact" in command
    assert BACKUP_PRUNE_FAILED_PREFIX in command
    assert "\n" not in command and "\r" not in command
    assert command.isascii()


def test_attachment_commit_backup_carries_the_same_prune():
    command = attachment_commit_command(
        root=r"C:\work", target=r"C:\work\report.pdf",
        backup_dir=r"C:\.padiem-backup\2026-12-19", relative="report.pdf",
        token="0123456789abcdef", expected_bytes=3, expected_sha256="0" * 64,
    )
    assert BACKUP_PRUNE_MARKER in command
    assert "SendToRecycleBin" in command
    assert "AddDays(-" + str(BACKUP_RETENTION_DAYS) + ")" in command


@pytest.mark.skipif(not HAS_POWERSHELL, reason="real PowerShell prune needs Windows PowerShell")
def test_only_date_folders_seven_days_or_older_are_pruned(tmp_path):
    today, root, backup_root, backup_dir, target = _write_backup_state(tmp_path)
    old_7 = backup_root / (today - timedelta(days=7)).isoformat()
    old_8 = backup_root / (today - timedelta(days=8)).isoformat()
    recent = backup_root / (today - timedelta(days=6)).isoformat()
    for folder in (old_7, old_8, recent):
        folder.mkdir()
    (old_8 / "old.txt").write_text("old", encoding="utf-8")
    nondate = backup_root / "notes"
    nondate.mkdir()
    (nondate / "keep.txt").write_text("keep", encoding="utf-8")
    invalid_date = backup_root / "2026-13-99"
    invalid_date.mkdir()
    date_named_file = backup_root / (today - timedelta(days=30)).isoformat()
    date_named_file.write_text("file, not a folder", encoding="utf-8")

    account, _text = _run_pc(_command(
        root=root, target=target, backup_dir=backup_dir,
    ))

    assert account["ok"] is True, account
    assert target.read_bytes() == "새 내용".encode("utf-8")
    assert not old_7.exists() and not old_8.exists()
    assert recent.is_dir() and nondate.is_dir() and invalid_date.is_dir()
    assert date_named_file.is_file()
    assert (backup_root / BACKUP_PRUNE_MARKER).read_text(encoding="ascii").strip() == today.isoformat()
    assert account["backup_prune"] == {"status": "ok", "removed": 2, "failed": 0}
    backups = list(backup_dir.glob("*-notes.txt"))
    assert len(backups) == 1 and backups[0].read_bytes() == "원본 내용".encode("utf-8")


@pytest.mark.skipif(not HAS_POWERSHELL, reason="real PowerShell prune needs Windows PowerShell")
def test_prune_runs_once_per_day_and_retries_on_a_new_day(tmp_path):
    today, root, backup_root, backup_dir, target = _write_backup_state(tmp_path)
    first, _ = _run_pc(_command(root=root, target=target, backup_dir=backup_dir))
    assert first["backup_prune"]["status"] == "ok"
    marker = backup_root / BACKUP_PRUNE_MARKER
    assert marker.read_text(encoding="ascii").strip() == today.isoformat()

    # A new old folder appears after today's prune: the marker stops a second run.
    after_marker = backup_root / (today - timedelta(days=9)).isoformat()
    after_marker.mkdir()
    second, _ = _run_pc(_command(root=root, target=target, backup_dir=backup_dir))
    assert second["ok"] is True
    assert after_marker.is_dir()
    assert second["backup_prune"] == {"status": "not_due", "removed": 0, "failed": 0}

    # A marker from yesterday lets the next backup prune and refreshes the marker.
    marker.write_text((today - timedelta(days=1)).isoformat(), encoding="ascii")
    third, _ = _run_pc(_command(root=root, target=target, backup_dir=backup_dir))
    assert third["ok"] is True
    assert not after_marker.exists()
    assert marker.read_text(encoding="ascii").strip() == today.isoformat()
    assert third["backup_prune"] == {"status": "ok", "removed": 1, "failed": 0}


@pytest.mark.skipif(not HAS_POWERSHELL, reason="real PowerShell prune needs Windows PowerShell")
def test_prune_failure_is_recorded_and_the_original_write_still_succeeds(tmp_path):
    today, root, backup_root, backup_dir, target = _write_backup_state(tmp_path)
    old = backup_root / (today - timedelta(days=8)).isoformat()
    old.mkdir()
    locked = old / "locked.txt"
    locked.write_text("locked", encoding="utf-8")
    handle = open(locked, "rb")
    try:
        account, _text = _run_pc(_command(
            root=root, target=target, backup_dir=backup_dir,
        ))
    finally:
        handle.close()
    assert account["ok"] is True, account
    assert target.read_bytes() == "새 내용".encode("utf-8")
    assert account["backup_prune"] == {"status": "partial", "removed": 0, "failed": 1}
    assert old.is_dir()
    assert (backup_root / BACKUP_PRUNE_MARKER).read_text(encoding="ascii").strip() == today.isoformat()
    assert len(list(backup_dir.glob("*-notes.txt"))) == 1

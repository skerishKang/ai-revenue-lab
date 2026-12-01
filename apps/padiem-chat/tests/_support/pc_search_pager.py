"""Shared PowerShell harness for the PC search pager contract tests."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import sys

POWERSHELL = shutil.which("powershell.exe")


def make_files(root: Path, count: int) -> None:
    root.mkdir()
    for index in range(count):
        (root / f"item_{index:05}.txt").write_text("nothing\n", encoding="utf-8")


def page_command(
    root: Path,
    state: Path,
    *,
    cursor: str | None = None,
    owner: str = "owner",
    device: str = "device",
    query: str = "missing",
    mode: str = "content",
    page_size: int = 10,
    page_scan_cap: int = 25,
    page_time_ms: int | None = 60_000,
    session_time_ms: int | None = 600_000,
) -> str:
    from app.claw_pc_search_pager import pc_search_page_command

    return pc_search_page_command(
        root=str(root), query=query, mode=mode, owner_id=owner,
        device_id=device, cursor=cursor,
        page_size=page_size, page_scan_cap=page_scan_cap, total_scan_cap=50_000,
        page_time_ms=page_time_ms, session_time_ms=session_time_ms,
        test_state_root=str(state), test_only=True,
    )


def run_pager(tmp_path: Path, script: str) -> dict:
    if sys.platform != "win32" or POWERSHELL is None:
        raise RuntimeError("Windows PowerShell is required")
    target = tmp_path / "pager-test.ps1"
    target.write_text(script, encoding="utf-8-sig")
    result = subprocess.run(
        [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-File", str(target)],
        capture_output=True, text=True, timeout=35,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.strip())

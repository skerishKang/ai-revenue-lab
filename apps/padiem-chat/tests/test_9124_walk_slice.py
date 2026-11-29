"""#9124 item 4 - a long recursive search is served in slices of time and continues.

A slice is not a limit: the page ends with ``next_cursor`` and the next command carries on,
so one long walk never holds a read-only worker or the PC console for one long stretch.
The slice length is carried in the command, so the real PowerShell walk is tested with a
tiny slice. Every subprocess call has a timeout and the paging loop has a page bound.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from app.claw_pc_walk import PC_WALK_SLICE_MS, pc_walk_command

POWERSHELL = shutil.which("powershell.exe")
WINDOWS = pytest.mark.skipif(not POWERSHELL, reason="Windows PowerShell required")
REPO = Path(__file__).resolve().parents[3]
MAX_PAGES = 40


def _run(tmp_path, roots, **overrides):
    state = tmp_path / "checkpoints"
    state.mkdir(exist_ok=True)
    config = {
        "roots": roots, "mode": "name", "owner": "owner", "device": "device",
        "request_ref": "request", "query": "needle", "test_state_root": str(state),
    }
    script = pc_walk_command(**{**config, **overrides})
    env = {
        **os.environ,
        "PYTHONPATH": str(REPO / "packages" / "padiem-ai-core"),
        "PATH": str(Path(sys.executable).parent) + os.pathsep + os.environ.get("PATH", ""),
    }
    result = subprocess.run(
        [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", "-"],
        input=script.encode("ascii"), capture_output=True, timeout=35, env=env,
    )
    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
    return json.loads(result.stdout.decode("utf-8-sig"))


def _all_pages(tmp_path, roots, row_key, **options):
    page = _run(tmp_path, roots, **options)
    pages = [page]
    rows = list(page[row_key])
    while page["has_more"]:
        assert len(pages) < MAX_PAGES, "the walk did not reach EOF within the page bound"
        page = _run(tmp_path, roots, cursor=page["next_cursor"], **options)
        assert page["ok"], page
        pages.append(page)
        rows.extend(page[row_key])
    return pages, rows


def test_the_slice_is_carried_in_the_command_and_validated():
    roots = [("a", "C:/work")]
    assert PC_WALK_SLICE_MS == 20_000
    pc_walk_command(roots=roots, mode="name", owner="o", device="d", request_ref="r", query="x")
    pc_walk_command(roots=roots, mode="name", owner="o", device="d", request_ref="r", query="x",
                    slice_ms=1)
    for bad in (0, -1, 600_001, True, 1.5, "20"):
        with pytest.raises(ValueError):
            pc_walk_command(roots=roots, mode="name", owner="o", device="d",
                            request_ref="r", query="x", slice_ms=bad)


@WINDOWS
def test_a_search_in_one_millisecond_slices_still_finds_every_match_once(tmp_path):
    root = tmp_path / "tree"
    root.mkdir()
    expected = set()
    for index in range(9):
        name = f"needle-{index}.txt" if index % 3 == 0 else f"other-{index}.txt"
        (root / name).touch()
        if name.startswith("needle"):
            expected.add(name)
    pages, rows = _all_pages(tmp_path, [("a", str(root))], "entries", slice_ms=1)
    sliced = [p for p in pages if p.get("truncation_reason") == "page_time_limit"]
    assert sliced, "no page was ended by its slice of time"
    assert all(p["status"] == "running" and p["next_cursor"] for p in sliced)
    assert pages[-1]["status"] == "completed"
    assert sorted(row["path"].split("/")[-1] for row in rows) == sorted(expected)


@WINDOWS
def test_every_slice_makes_progress_so_the_walk_always_ends(tmp_path):
    root = tmp_path / "tree"
    root.mkdir()
    for index in range(6):
        (root / f"file-{index}.txt").touch()
    pages, _ = _all_pages(tmp_path, [("a", str(root))], "entries", slice_ms=1)
    assert len(pages) < MAX_PAGES
    assert pages[-1]["status"] == "completed"


@WINDOWS
def test_a_deep_listing_in_slices_returns_every_entry_once(tmp_path):
    root = tmp_path / "tree"
    (root / "sub").mkdir(parents=True)
    names = {"top-%d.txt" % n for n in range(4)} | {"sub"} | {"sub-%d.txt" % n for n in range(3)}
    for name in names - {"sub"}:
        (root / name if name.startswith("top") else root / "sub" / name).touch()
    pages, rows = _all_pages(
        tmp_path, [("a", str(root))], "items", mode="list", depth=2, slice_ms=1)
    assert len(pages) > 1
    assert sorted(row["Name"] for row in rows) == sorted(names)

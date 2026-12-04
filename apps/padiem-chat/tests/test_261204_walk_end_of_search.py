"""#106 pc_search: a search that has nothing left to look at gives no next_cursor; an empty page that does has one.

An administrator's recursive search is served in pages of up to 2,000 candidates. A page with no match
that stopped on that limit still has unread entries, so it names next_cursor and continues. A page that
read the last entry names none, however empty it is. These tests run the real page script and need
Windows PowerShell (they are skipped without it).
"""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess

import pytest

from app.claw_pc_walk import pc_walk_command

POWERSHELL = shutil.which("powershell.exe")
WINDOWS = pytest.mark.skipif(not POWERSHELL, reason="Windows PowerShell required")
PAGE_ROWS = 2000


def _page(tmp_path: Path, root: Path, **overrides) -> dict:
    state = tmp_path / "checkpoints"
    state.mkdir(exist_ok=True)
    config = {
        "roots": [("a", str(root))], "mode": "name", "owner": "owner", "device": "device",
        "request_ref": "request", "query": "needle", "test_state_root": str(state),
    }
    script = pc_walk_command(**{**config, **overrides})
    result = subprocess.run(
        [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", "-"],
        input=script.encode("ascii"), capture_output=True, timeout=60,
    )
    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
    answer = json.loads(result.stdout.decode("utf-8-sig"))
    assert answer["ok"], answer
    return answer


def _tree(tmp_path: Path, count: int) -> Path:
    root = tmp_path / "tree"
    root.mkdir()
    for index in range(count):
        (root / f"other-{index:04}.txt").touch()
    return root


def _agree(answer: dict) -> None:
    """has_more, continuation_allowed and next_cursor always say the same thing."""
    more = answer["next_cursor"] is not None
    assert answer["has_more"] is more and answer["continuation_allowed"] is more


@WINDOWS
def test_a_search_with_no_match_and_nothing_left_names_no_next_cursor(tmp_path):
    answer = _page(tmp_path, _tree(tmp_path, 3))
    assert answer["entries"] == [] and answer["status"] == "completed"
    assert answer["next_cursor"] is None and answer["has_more"] is False
    assert answer["continuation_allowed"] is False and isinstance(answer["search_id"], str)
    _agree(answer)


@WINDOWS
def test_exactly_one_page_of_candidates_ends_without_a_cursor(tmp_path):
    answer = _page(tmp_path, _tree(tmp_path, PAGE_ROWS))
    assert answer["entries"] == [] and answer["status"] == "completed"
    assert answer["truncation_reason"] == "none"
    _agree(answer)
    assert answer["next_cursor"] is None


@WINDOWS
def test_one_candidate_past_the_page_gives_an_empty_page_with_a_cursor_and_then_the_end(tmp_path):
    root = _tree(tmp_path, PAGE_ROWS + 1)
    first = _page(tmp_path, root)
    assert first["entries"] == [] and first["status"] == "running"
    assert first["truncation_reason"] == "scan_page_limit"
    _agree(first)
    assert isinstance(first["next_cursor"], str) and first["next_cursor"] != first["search_id"]

    last = _page(tmp_path, root, cursor=first["next_cursor"])
    assert last["entries"] == [] and last["status"] == "completed"
    assert last["search_id"] == first["search_id"]
    _agree(last)
    assert last["next_cursor"] is None

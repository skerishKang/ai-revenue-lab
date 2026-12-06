"""#9124 (15): the member multi-root search pages, stops and resumes.

The member and unknown grades used to get a one-shot multi-root command: 50 rows
in one answer, no cursor, no stop. They now ride the same walk checkpoint the
administrator lane uses, with the grade row's whole-search totals (2,000 rows /
50,000 scanned / 600 s) carried in that checkpoint. These tests run the real
Windows PowerShell page script: multiple roots to EOF without a gap or a repeat,
a stop that hands back a resume cursor, the three totals, the administrator's
absence of them, and cursor binding to owner, device and query.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from zipfile import ZipFile

import pytest

from app import claw_pc_walk as walk_module
from app.claw_pc_walk import pc_walk_command

CHECKPOINT_SUFFIX = "json"
POWERSHELL = shutil.which("powershell.exe")
WINDOWS = pytest.mark.skipif(not POWERSHELL, reason="Windows PowerShell required")
REPO = Path(__file__).resolve().parents[3]

MEMBER_BUDGET = {
    "max_results": 2_000, "total_scan_cap": 50_000, "session_seconds": 600,
}


def _run(tmp_path, roots, **overrides):
    state = tmp_path / "checkpoints"
    state.mkdir(exist_ok=True)
    config = {
        "roots": roots, "mode": "name", "owner": "owner", "device": "device",
        "request_ref": "request", "query": "needle", "test_state_root": str(state),
        **MEMBER_BUDGET,
        **overrides,
    }
    script = pc_walk_command(**config)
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


def _finish(tmp_path, roots, first, **options):
    rows = list(first["entries"])
    current = first
    seen = set()
    for _ in range(12):
        if not current["has_more"]:
            return rows, current
        cursor = current["next_cursor"]
        assert cursor is not None and cursor not in seen
        seen.add(cursor)
        current = _run(tmp_path, roots, cursor=cursor, **options)
        assert current["ok"], current
        rows.extend(current["entries"])
    pytest.fail("walk did not reach EOF")


def _roots(tmp_path, first_count: int, second_count: int):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    names = set()
    for label, root, count in (("a", a, first_count), ("b", b, second_count)):
        for index in range(count):
            name = f"needle-{index:03}.txt"
            (root / name).touch()
            names.add(f"{label}/{name}")
    return [("a", str(a)), ("b", str(b))], names


@WINDOWS
def test_member_multi_root_pages_to_the_end_without_gap_or_repeat(tmp_path):
    roots, expected = _roots(tmp_path, 61, 5)
    first = _run(tmp_path, roots)
    assert first["count"] == 50 and first["status"] == "running"
    assert first["truncation_reason"] == "page_full"
    assert first["next_cursor"] and first["continuation_allowed"] is True
    rows, last = _finish(tmp_path, roots, first)
    assert last["status"] == "completed"
    assert last["next_cursor"] is None and last["has_more"] is False
    paths = [row["path"].replace("\\", "/") for row in rows]
    assert len(paths) == len(set(paths)) == len(expected)
    assert set(paths) == expected


@WINDOWS
def test_member_stop_hands_back_a_resume_cursor_and_the_rest_is_received(tmp_path):
    roots, expected = _roots(tmp_path, 3, 2)
    first = _run(tmp_path, roots, page_size=1)
    search_id = first["search_id"]
    stopped = _run(tmp_path, roots, cursor=search_id, cancel=True, page_size=1)
    assert stopped["ok"] is True and stopped["status"] == "cancellation_requested"
    resume = stopped["next_cursor"]
    assert stopped["continuation_allowed"] is True and resume and resume != search_id
    resumed = _run(tmp_path, roots, cursor=resume, page_size=1)
    rows, last = _finish(tmp_path, roots, resumed, page_size=1)
    sent = {row["path"] for row in first["entries"]}
    assert {row["path"] for row in rows} == expected - sent
    assert last["status"] == "completed"


@WINDOWS
def test_member_result_budget_stops_at_the_grade_row_number(tmp_path):
    roots, _ = _roots(tmp_path, 10, 0)
    answer = _run(tmp_path, roots, max_results=3)
    assert answer["ok"] is True
    assert answer["count"] == 3
    assert answer["status"] == "truncated"
    assert answer["truncation_reason"] == "result_limit"
    assert answer["next_cursor"] is None and answer["continuation_allowed"] is False
    assert answer["has_more"] is True and answer["truncated"] is True


@WINDOWS
def test_member_scan_budget_stops_without_a_resume_cursor(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    for index in range(5):
        (root / f"other-{index}.txt").touch()
    (root / "zzz-needle.txt").touch()
    answer = _run(tmp_path, [("", str(root))], total_scan_cap=3)
    assert answer["count"] == 0
    assert answer["status"] == "truncated"
    assert answer["truncation_reason"] == "scan_total_limit"
    assert answer["scan_truncated"] is True
    assert answer["next_cursor"] is None and answer["continuation_allowed"] is False


@WINDOWS
def test_member_session_budget_stops_the_next_page(tmp_path):
    roots, _ = _roots(tmp_path, 4, 0)
    first = _run(tmp_path, roots, page_size=2)
    assert first["has_more"] is True and first["next_cursor"]
    # The session clock is carried in the checkpoint: age both checkpoints the
    # page would read next, then ask for the next page of the same session.
    for session in (first["search_id"], first["next_cursor"]):
        file = tmp_path / "checkpoints" / f"{session}.{CHECKPOINT_SUFFIX}"
        record = json.loads(file.read_text(encoding="utf-8"))
        record["started"] = "2020-01-01T00:00:00.0000000Z"
        file.write_text(json.dumps(record), encoding="utf-8")
    stopped = _run(tmp_path, roots, cursor=first["next_cursor"], page_size=2)
    assert stopped["status"] == "truncated"
    assert stopped["truncation_reason"] == "session_time_limit"
    assert stopped["time_truncated"] is True
    assert stopped["next_cursor"] is None and stopped["continuation_allowed"] is False


@WINDOWS
def test_administrator_budgets_are_absent_and_the_search_continues(tmp_path):
    roots, expected = _roots(tmp_path, 61, 5)
    unlimited = {"max_results": None, "total_scan_cap": None, "session_seconds": None}
    first = _run(tmp_path, roots, **unlimited)
    assert first["count"] == 50 and first["has_more"] is True
    rows, last = _finish(tmp_path, roots, first, **unlimited)
    assert last["status"] == "completed"
    assert {row["path"].replace("\\", "/") for row in rows} == expected
    # The administrator answer carries no total-stop framing either.
    assert first["truncation_reason"] == "page_full"


@WINDOWS
def test_member_content_file_ceiling_defers_a_large_document(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    with ZipFile(root / "needle-report.docx", "w") as archive:
        archive.writestr("word/document.xml", "<document><body>needle</body></document>")
    answer = _run(tmp_path, [("", str(root))], mode="content", query="needle",
                  parser_ready=False, content_max_bytes=10)
    assert answer["ok"] is True, answer
    row = answer["entries"][0]
    assert row["content_state"] == "deferred" and row["reason"] == "source_limit_exceeded"
    assert answer["status"] == "truncated" and answer["truncation_reason"] == "content_deferred"


@WINDOWS
def test_member_cursor_is_bound_to_owner_device_and_query(tmp_path):
    roots, _ = _roots(tmp_path, 3, 0)
    first = _run(tmp_path, roots, page_size=1)
    search_id = first["search_id"]
    for other in ({"owner": "elsewhere"}, {"device": "elsewhere"}, {"query": "other"}):
        assert _run(tmp_path, roots, cursor=search_id, **other) == {
            "ok": False, "error": "walk_cursor_invalid",
        }


@WINDOWS
def test_disabling_cursor_continuation_is_caught(tmp_path, monkeypatch):
    """변이 가드: 커서를 무시하고 첫 페이지부터 다시 걷게 만들면, 중복이 생긴다."""
    roots, _ = _roots(tmp_path, 6, 2)
    source = Path(walk_module.__file__).with_name("claw_pc_walk.ps1").read_text(encoding="utf-8")
    original = "$currentId = if ($config.cursor) { $config.cursor } else { $config.start }"
    assert original in source
    mutated = tmp_path / "mutated"
    mutated.mkdir()
    for name in ("claw_pc_walk.ps1", "claw_pc_walk_search.ps1", "claw_pc_walk_document.py"):
        shutil.copyfile(Path(walk_module.__file__).with_name(name), mutated / name)
    (mutated / "claw_pc_walk.ps1").write_text(
        source.replace(original, "$currentId = $config.start"), encoding="utf-8")
    monkeypatch.setattr(walk_module, "_SOURCE", mutated)
    first = _run(tmp_path, roots, page_size=2)
    assert first["has_more"] is True and first["next_cursor"]
    second = _run(tmp_path, roots, cursor=first["next_cursor"], page_size=2)
    assert second["ok"] is True
    assert [row["path"] for row in second["entries"]] == [
        row["path"] for row in first["entries"]
    ], "with cursor continuation disabled the second page must repeat the first page"

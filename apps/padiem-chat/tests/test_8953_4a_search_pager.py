"""#8953 4A: staged Windows cursor, access, cancellation and cap contracts."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from app.claw_pc_search_pager import (
    pc_search_page_command, pc_search_cancel_command,
    MAX_PAGE, MAX_RESULTS, RETENTION_SECONDS,
)
from _support.pc_paired_parser_fixture import make_bundle, rewrite_test_script

PS = shutil.which("powershell.exe")
pytestmark = pytest.mark.skipif(sys.platform != "win32" or not PS, reason="Windows PowerShell")


@pytest.fixture(scope="module", autouse=True)
def _paired_bundle(tmp_path_factory):
    global BUNDLE
    BUNDLE = make_bundle(tmp_path_factory.mktemp("paired_parser_pager")) if PS else None
    yield


def _run(tmp_path: Path, script: str) -> dict:
    if "Invoke-PadiemDocumentParser" in script:
        script = rewrite_test_script(script, BUNDLE)
    target = tmp_path / "pager-test.ps1"
    target.write_text(script, encoding="utf-8-sig")
    result = subprocess.run(
        [PS, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(target)],
        capture_output=True, text=True, timeout=35,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.strip())


def _page(root, state, *, cursor=None, owner="owner", device="device", query="NEEDLE",
          mode="content", page_size=10, page_scan_cap=25,
          page_time_ms=60000, session_time_ms=600000, parser_ready=True):
    return pc_search_page_command(
        root=str(root), query=query, mode=mode, owner_id=owner,
        device_id=device, cursor=cursor,
        page_size=page_size, page_scan_cap=page_scan_cap, total_scan_cap=50000,
        page_time_ms=page_time_ms, session_time_ms=session_time_ms,
        test_state_root=str(state), test_only=True, parser_ready=parser_ready,
    )


def test_cursor_pages_and_owner_device_are_bound(tmp_path):
    root, state = tmp_path / "root", tmp_path / "state"
    root.mkdir(); state.mkdir()
    for folder_id in range(3):
        directory = root / ("folder_" + str(folder_id))
        directory.mkdir()
        for item in range(40):
            (directory / f"item_{item:03}.txt").write_text(
                ("NEEDLE" if item % 3 == 0 else "other") + "\n", encoding="utf-8"
            )
    cursor = None
    paths = set()
    for _ in range(12):
        result = _run(tmp_path, _page(root, state, cursor=cursor))
        assert result["ok"] is True, result
        assert result["count"] <= MAX_PAGE
        for row in result["entries"]:
            assert row["path"] not in paths
            paths.add(row["path"])
        if result["status"] == "completed":
            assert result["next_cursor"] is None
            break
        assert result["has_more"] is True
        assert result["next_cursor"] is not None
        assert result["truncation_reason"] in ("scan_page_limit", "page_full")
        cursor = result["next_cursor"]
    else:
        pytest.fail("search never completed")
    assert len(paths) == 42
    wrong = _run(tmp_path, _page(root, state, cursor=result["search_id"], owner="other"))
    assert wrong["error"] == "search_cursor_owner_mismatch"


def _many_files(root: Path, count: int) -> None:
    root.mkdir()
    for index in range(count):
        (root / f"item_{index:05}.txt").write_text("nothing\n", encoding="utf-8")


def test_page_time_limit_pauses_and_allows_continuation(tmp_path):
    root, state = tmp_path / "root", tmp_path / "state"
    state.mkdir()
    _many_files(root, 2000)
    row = _run(tmp_path, _page(root, state, query="missing",
                               page_scan_cap=5000, page_time_ms=1))
    assert row["status"] == "running" and row["truncation_reason"] == "page_time_limit"
    assert row["continuation_allowed"] is True and row["next_cursor"] == row["search_id"]
    assert row["has_more"] is True


def test_session_time_limit_ends_search_as_truncated(tmp_path):
    root, state = tmp_path / "root", tmp_path / "state"
    state.mkdir()
    _many_files(root, 2000)
    row = _run(tmp_path, _page(root, state, query="missing",
                               page_scan_cap=5000, session_time_ms=1))
    assert row["status"] == "truncated"
    assert row["truncation_reason"] == "session_time_limit"
    assert row["continuation_allowed"] is False and row["next_cursor"] is None
    assert row["has_more"] is True


def test_cancel_requires_owner_and_stops_next_page(tmp_path):
    root, state = tmp_path / "root", tmp_path / "state"
    root.mkdir(); state.mkdir()
    for i in range(100):
        (root / f"item_{i}.txt").write_text("nothing\n", encoding="utf-8")
    first = _run(tmp_path, _page(root, state, query="missing", page_scan_cap=3))
    assert first["status"] == "running"
    search_id = first["search_id"]
    denied = _run(tmp_path, pc_search_cancel_command(
        search_id=search_id, owner_id="other", device_id="device",
        test_only=True, test_state_root=str(state)))
    assert denied["error"] == "search_cursor_owner_mismatch"
    allowed = _run(tmp_path, pc_search_cancel_command(
        search_id=search_id, owner_id="owner", device_id="device",
        test_only=True, test_state_root=str(state)))
    assert allowed["status"] == "cancellation_requested"
    stopped = _run(tmp_path, _page(root, state, cursor=search_id, query="missing", page_scan_cap=3))
    assert stopped["status"] == "cancelled"
    assert stopped["truncation_reason"] == "cancelled"
    assert stopped["next_cursor"] is None


def test_untrusted_shapes_are_refused_before_pc_execution(tmp_path):
    args=dict(root=str(tmp_path),query="needle",mode="content",
              owner_id="owner",device_id="device")
    assert MAX_RESULTS == 2000 and RETENTION_SECONDS == 600
    for override in ({"page_size": 51}, {"page_size": 0}, {"cursor": "bad"},
                     {"page_time_ms": 60001}, {"session_time_ms": 600001},
                     {"test_state_root": str(tmp_path)}):
        with pytest.raises(ValueError):
            pc_search_page_command(**args, **override)

def test_hidden_system_or_junction_never_included(tmp_path):
    root, state = tmp_path / "root", tmp_path / "state"
    root.mkdir(); state.mkdir()
    (root / "visible.txt").write_text("NEEDLE", encoding="utf-8")
    for name, kind in (("hidden", "+h"), ("system", "+s")):
        directory = root / name
        directory.mkdir()
        (directory / "sentinel.txt").write_text("NEEDLE", encoding="utf-8")
        subprocess.run(["attrib", kind, str(directory)], check=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "sentinel.txt").write_text("NEEDLE", encoding="utf-8")
    junction = root / "junction"
    made = subprocess.run(["cmd", "/c", "mklink", "/J", str(junction), str(outside)],
                          capture_output=True, text=True)
    answer = _run(tmp_path, _page(root, state, page_scan_cap=50, query="NEEDLE"))
    paths = {item["path"] for item in answer["entries"]}
    assert paths == {"visible.txt"}, (paths, made.stderr)


def test_legacy_recursive_scan_cap_sets_has_more(tmp_path):
    from app.oracle_mesh_pc_read import _pc_files_command
    folder = tmp_path / "owned"
    folder.mkdir()
    for index in range(2100):
        (folder / f"{index:05}.txt").write_text("x", encoding="utf-8")
    command = _pc_files_command(op="list", root=str(folder), relative="",
                                recursive=True, filter_term="NO_MATCH",
                                offset=0, page_size=50, depth=1)
    answer = _run(tmp_path, command)
    assert answer["scan_truncated"] is True
    assert answer["has_more"] is True
    assert answer["items"] == []


def test_unc_source_is_never_admitted():
    with pytest.raises(ValueError):
        pc_search_page_command(root=r"\\server\share", query="needle", mode="content",
                               owner_id="owner", device_id="device")


def test_2400_file_search_collects_all_300_matches(tmp_path):
    import time
    root, state = tmp_path / "root", tmp_path / "state"
    root.mkdir(); state.mkdir()
    for directory_number in range(12):
        folder = root / f"dir_{directory_number:02}"
        folder.mkdir()
        for number in range(200):
            index = directory_number * 200 + number
            (folder / f"doc_{index:05}.txt").write_text(
                "NEEDLE_8953_4\n" if index % 8 == 0 else "other\n", encoding="utf-8")
    cursor = None
    unique = set()
    pages = 0
    max_memory_bytes = 0
    started = time.monotonic()
    while True:
        command = pc_search_page_command(
            root=str(root), query="NEEDLE_8953_4", mode="content",
            owner_id="owner", device_id="device", cursor=cursor,
            page_size=50, page_scan_cap=2000, total_scan_cap=5000,
            page_time_ms=60000, test_state_root=str(state), test_only=True,
        )
        result = _run(tmp_path, command)
        assert result["ok"] is True, result
        pages += 1
        assert result["count"] <= 50
        max_memory_bytes = max(max_memory_bytes, result["peak_working_set_bytes"])
        for item in result["entries"]:
            assert item["path"] not in unique
            unique.add(item["path"])
        if result["status"] == "completed":
            assert result["truncation_reason"] == "none"
            assert result["has_more"] is False
            break
        assert result["status"] == "running"
        assert result["has_more"] is True and result["next_cursor"]
        cursor = result["next_cursor"]
        assert pages < 12, result
    assert len(unique) == 300
    assert pages >= 6
    assert max_memory_bytes < 350 * 1024 * 1024
    assert time.monotonic() - started < 120


def test_junction_root_is_rejected_before_scanning(tmp_path):
    outside = tmp_path / "target"
    outside.mkdir()
    (outside / "secret.txt").write_text("SECRET_NEEDLE", encoding="utf-8")
    link = tmp_path / "junction"
    created = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(outside)],
        capture_output=True, text=True)
    if created.returncode:
        pytest.skip("junction creation not supported")
    state = tmp_path / "state"
    state.mkdir()
    result = _run(tmp_path, _page(link, state, query="SECRET_NEEDLE"))
    assert result["ok"] is False
    assert result["error"] == "search_root_invalid"


def test_cursor_is_bound_to_device_and_time_budget(tmp_path):
    root, state = tmp_path / "root", tmp_path / "state"
    root.mkdir(); state.mkdir()
    for index in range(100):
        (root / f"item_{index}.txt").write_text("nothing", encoding="utf-8")
    first = _run(tmp_path, _page(root, state, query="absent", page_scan_cap=5))
    assert first["status"] == "running"
    token = first["search_id"]
    denied = _run(tmp_path, _page(root, state, query="absent", cursor=token,
                                  device="other", page_scan_cap=5))
    assert denied["error"] == "search_cursor_owner_mismatch"
    with pytest.raises(ValueError):
        _page(root, state, query="absent", cursor=token, page_size=51)


def test_cursor_refuses_changed_directory_between_pages(tmp_path):
    import os
    import time
    root, state = tmp_path / "root", tmp_path / "state"
    root.mkdir(); state.mkdir()
    for index in range(12):
        (root / f"file_{index}.txt").write_text("no match", encoding="utf-8")
    first = _run(tmp_path, _page(root, state, query="missing",
                                 page_scan_cap=2))
    assert first["status"] == "running"
    (root / "added.txt").write_text("new file", encoding="utf-8")
    future = time.time() + 3
    os.utime(root, (future, future))
    second = _run(tmp_path, _page(root, state, query="missing",
                                  cursor=first["search_id"], page_scan_cap=2))
    assert second["ok"] is False
    assert second["error"] == "search_directory_changed"


def test_name_mode_returns_matching_folder_and_file_names(tmp_path):
    root, state = tmp_path / "root", tmp_path / "state"
    root.mkdir(); state.mkdir()
    matching = root / "match_folder"
    matching.mkdir()
    (matching / "match_file.txt").write_text("content", encoding="utf-8")
    ordinary = root / "ordinary"
    ordinary.mkdir()
    (ordinary / "match_extra.txt").write_text("content", encoding="utf-8")
    answer = _run(tmp_path, _page(root, state, query="match", mode="name",
                                  page_size=50, page_scan_cap=100))
    assert answer["ok"] is True
    assert answer["status"] == "completed"
    assert {item["path"].replace("\\", "/") for item in answer["entries"]} == {
        "match_folder", "match_folder/match_file.txt", "ordinary/match_extra.txt",
    }
    assert all(item["content_state"] == "name_only" for item in answer["entries"])


def test_office_file_content_is_deferred_not_falsely_complete(tmp_path):
    root, state = tmp_path / "root", tmp_path / "state"
    root.mkdir(); state.mkdir()
    (root / "document.pdf").write_bytes(b"%PDF-1.4 test-only")
    (root / "sheet.xlsx").write_bytes(b"not a real workbook")
    answer = _run(tmp_path, _page(root, state, query="absent",
                                  mode="content", page_scan_cap=100))
    assert answer["ok"] is True
    assert answer["status"] == "truncated"
    assert answer["truncation_reason"] == "content_deferred"
    assert answer["deferred_files"] == 2
    assert answer["count"] == 0
    assert answer["has_more"] is True
    assert answer["next_cursor"] is None


def test_office_file_content_uses_the_paired_parser_and_reaches_eof(tmp_path):
    from zipfile import ZipFile

    root, state = tmp_path / "root", tmp_path / "state"
    root.mkdir(); state.mkdir()
    with ZipFile(root / "document.docx", "w") as archive:
        archive.writestr("word/document.xml", (
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            '<w:body><w:p><w:r><w:t>paired NEEDLE body</w:t></w:r></w:p></w:body></w:document>'
        ))
    answer = _run(tmp_path, _page(root, state, query="NEEDLE", page_scan_cap=100))
    assert answer["ok"] is True and answer["status"] == "completed", answer
    assert answer["next_cursor"] is None and answer["has_more"] is False
    assert answer["office"] == "parser" and answer["deferred_files"] == 0
    assert answer["count"] == 1
    assert answer["entries"][0]["content_state"] == "matched"
    assert "paired NEEDLE body" in answer["entries"][0]["snippet"]


def test_unpaired_pc_search_preserves_text_and_marks_documents_unavailable(tmp_path):
    root, state = tmp_path / "root", tmp_path / "state"
    root.mkdir(); state.mkdir()
    (root / "notes.txt").write_text("NEEDLE in text", encoding="utf-8")
    (root / "NEEDLE.pdf").write_bytes(b"%PDF-1.4 test-only")
    answer = _run(tmp_path, _page(root, state, query="NEEDLE", page_scan_cap=100,
                                  parser_ready=False))
    assert answer["ok"] is True, answer
    assert answer["status"] == "truncated"
    assert answer["truncation_reason"] == "content_deferred"
    assert answer["office"] == "unavailable"
    assert answer["parser_error"] == "parser_not_installed"
    assert answer["deferred_files"] == 1
    assert {row["path"]: row["content_state"] for row in answer["entries"]} == {
        "notes.txt": "matched", "NEEDLE.pdf": "deferred",
    }


def test_office_search_fails_closed_when_the_paired_parser_is_missing(tmp_path):
    root, state = tmp_path / "root", tmp_path / "state"
    root.mkdir(); state.mkdir()
    (root / "document.pdf").write_bytes(b"%PDF-1.4 test-only")
    parser = BUNDLE / "padiem-document-parser.exe"
    parked = BUNDLE / "parser-pager-test.parked"
    parser.rename(parked)
    try:
        answer = _run(tmp_path, _page(root, state, query="NEEDLE", page_scan_cap=100))
        assert answer == {"ok": False, "error": "parser_unavailable"}, answer
    finally:
        parked.rename(parser)

def test_name_mode_never_exposes_hidden_system_or_junction(tmp_path):
    root, state = tmp_path / "root", tmp_path / "state"
    root.mkdir(); state.mkdir()
    (root / "visible_match.txt").write_text("x", encoding="utf-8")
    hidden, system = root / "hidden", root / "system"
    hidden.mkdir(); system.mkdir()
    (hidden / "hidden_match.txt").write_text("x", encoding="utf-8")
    (system / "system_match.txt").write_text("x", encoding="utf-8")
    subprocess.run(["attrib", "+h", str(hidden)], check=True)
    subprocess.run(["attrib", "+s", str(system)], check=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "outside_match.txt").write_text("x", encoding="utf-8")
    junction = root / "link"
    made = subprocess.run(["cmd", "/c", "mklink", "/J", str(junction), str(outside)],
                          capture_output=True, text=True)
    if made.returncode:
        pytest.skip("junction unavailable on test runner")
    answer = _run(tmp_path, _page(root, state, mode="name", query="match",
                                  page_size=50, page_scan_cap=100))
    assert answer["status"] == "completed"
    names = {entry["path"].replace("\\", "/") for entry in answer["entries"]}
    assert names == {"visible_match.txt"}, names

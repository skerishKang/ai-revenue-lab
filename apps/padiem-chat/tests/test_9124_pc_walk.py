"""Real Windows cursor pages, including retry, account binding and EOF."""
from __future__ import annotations

import asyncio
import base64
import json
import os
import re
from collections import Counter
from pathlib import Path
import shutil
import subprocess
import sys
from time import time
from zipfile import ZIP_STORED, ZipFile

import pytest

from app.claw_pc_walk import pc_walk_command
from app.claw_pc_walk_document import search_document
from app.mcp_gateway_transport import _list_properties, validate_tool_arguments
from app import oracle_mesh_engine_files
from padiem_ai_core.pc_tool_limits import ADMIN_LIMITS, MEMBER_LIMITS
from _support.pc_paired_parser_fixture import make_bundle, rewrite_test_script


POWERSHELL = shutil.which("powershell.exe")
WINDOWS = pytest.mark.skipif(not POWERSHELL, reason="Windows PowerShell required")
REPO = Path(__file__).resolve().parents[3]
_WALK_CONFIG = re.compile(
    r"\$config=\[Text\.Encoding\]::UTF8\.GetString\(\[Convert\]::FromBase64String\('([^']+)'\)\)")


def _walk_config(command: str) -> dict:
    match = _WALK_CONFIG.search(command)
    assert match is not None, "a walk page carries its own config"
    return json.loads(base64.b64decode(match.group(1)).decode("utf-8"))


@pytest.fixture(scope="module", autouse=True)
def _paired_bundle(tmp_path_factory):
    global BUNDLE
    BUNDLE = make_bundle(tmp_path_factory.mktemp("paired_parser_walk")) if POWERSHELL else None
    yield


def _run(tmp_path, roots, **overrides):
    state = tmp_path / "checkpoints"
    state.mkdir(exist_ok=True)
    config = {
        "roots": roots, "mode": "name", "owner": "owner", "device": "device",
        "request_ref": "request", "query": "needle", "test_state_root": str(state),
        "parser_ready": True,
    }
    script = pc_walk_command(**{**config, **overrides})
    if "Invoke-PadiemDocumentParser" in script:
        script = rewrite_test_script(script, BUNDLE)
        assert "Get-Command python" not in script
    elif overrides.get("mode", config["mode"]) == "content":
        assert "Get-Command python" in script
    else:
        assert "Get-Command python" not in script
    assert "$documentCode" not in script or "function Find-DocumentMatch" in script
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


def _finish(tmp_path, roots, first, *, row_key="entries", **options):
    rows = list(first[row_key])
    current = first
    seen = set()
    for _ in range(12):
        if not current["has_more"]:
            assert current.get("next_cursor") is None
            return rows, current
        cursor = current["next_cursor"]
        assert cursor not in seen
        seen.add(cursor)
        current = _run(tmp_path, roots, cursor=cursor, **options)
        assert current["ok"], current
        rows.extend(current[row_key])
    pytest.fail("walk did not reach EOF within the fixture's page count")


@WINDOWS
def test_name_search_reaches_result_51_and_second_root_and_replays_exactly(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    expected = []
    for label, root, count in (("a", a, 62), ("b", b, 6)):
        for index in range(count):
            name = f"needle-{index:03}.txt"
            (root / name).touch()
            expected.append(f"{label}/{name}")
    roots = [("a", str(a)), ("b", str(b))]
    first = _run(tmp_path, roots)
    assert first["count"] == 50 and first["status"] == "running"
    cursor = first["next_cursor"]
    assert cursor != first["search_id"]
    checkpoint = tmp_path / "checkpoints" / (cursor + ".json")
    old = time() - 181
    os.utime(checkpoint, (old, old))
    second = _run(tmp_path, roots, cursor=cursor)
    assert _run(tmp_path, roots, cursor=cursor) == second
    rows, last = _finish(tmp_path, roots, first)
    assert last["status"] == "completed"
    assert Counter(row["path"] for row in rows) == Counter(expected)


@WINDOWS
def test_empty_scan_page_crosses_two_thousand_candidates(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    for index in range(2001):
        (a / f"other-{index:04}.txt").touch()
    (b / "needle.txt").touch()
    roots = [("a", str(a)), ("b", str(b))]
    first = _run(tmp_path, roots)
    assert first["entries"] == []
    assert first["truncation_reason"] == "scan_page_limit"
    rows, last = _finish(tmp_path, roots, first)
    assert [row["path"] for row in rows] == ["b/needle.txt"]
    assert last["status"] == "completed"


@WINDOWS
def test_content_search_reaches_ninth_office_file_and_text_after_16_mib(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    expected = set()
    for index in range(9):
        root = a if index < 8 else b
        name = f"report-{index:02}.docx"
        expected.add(f"{root.name}/{name}")
        with ZipFile(root / name, "w", compression=ZIP_STORED) as archive:
            if index == 8:
                # Put the actual document body and ZIP directory past the old prefix.
                with archive.open("word/media/padding.bin", "w") as padding:
                    block = b"x" * (1024 * 1024)
                    for _ in range(17):
                        padding.write(block)
            archive.writestr(
                "word/document.xml",
                "<document><body><p><r><t>nee</t></r><r><t>dle</t></r></p></body></document>",
            )
    roots = [("a", str(a)), ("b", str(b))]
    options = {"mode": "content"}
    first = _run(tmp_path, roots, **options)
    assert first["count"] == 8 and first["office"] == "parser"
    assert first["truncation_reason"] == "office_page_limit"
    rows, last = _finish(tmp_path, roots, first, **options)
    assert last["status"] == "completed"
    assert len(rows) == len(expected)
    assert {row["path"] for row in rows} == expected
    assert all(row["content_state"] == "matched" and "needle" in row["snippet"] for row in rows)
    assert next(row for row in rows if row["path"].startswith("b/"))["size_bytes"] > 16 * 1024 * 1024


@WINDOWS
def test_unpaired_pc_walk_search_uses_existing_python_document_reader(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    with ZipFile(root / "document.docx", "w") as archive:
        archive.writestr("word/document.xml", (
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            '<w:body><w:p><w:r><w:t>legacy NEEDLE body</w:t></w:r></w:p></w:body></w:document>'
        ))
    (root / "notes.txt").write_text("legacy NEEDLE text", encoding="utf-8")
    parser = BUNDLE / "padiem-document-parser.exe"
    parked = BUNDLE / "parser-walk-legacy.parked"
    parser.rename(parked)
    try:
        answer = _run(tmp_path, [("owned", str(root))], mode="content",
                      query="NEEDLE", parser_ready=False)
    finally:
        parked.rename(parser)
    assert answer["ok"] is True and answer["status"] == "completed", answer
    assert answer["office"] == "parser"
    assert {row["path"]: row["content_state"] for row in answer["entries"]} == {
        "document.docx": "matched", "notes.txt": "matched",
    }


@WINDOWS
def test_deep_list_reaches_four_levels_and_more_than_200_files(tmp_path):
    root = tmp_path / "root"
    leaf = root / "one" / "two" / "three"
    leaf.mkdir(parents=True)
    expected = {"one", r"one\two", r"one\two\three"}
    for index in range(207):
        name = f"row-{index:03}.txt"
        (leaf / name).touch()
        expected.add(r"one\two\three" + "\\" + name)
    roots = [("", str(root))]
    options = {"mode": "list", "depth": 4}
    first = _run(tmp_path, roots, **options)
    assert first["has_more"] is True and first["offset"] == 0
    cursor = first["next_cursor"]
    assert _run(tmp_path, roots, cursor=cursor, **options) == _run(
        tmp_path, roots, cursor=cursor, **options,
    )
    rows, last = _finish(tmp_path, roots, first, row_key="items", **options)
    assert last["offset"] + len(last["items"]) == len(expected)
    assert Counter(row["relative_path"] for row in rows) == Counter(expected)
    assert sum(row["depth"] == 4 for row in rows) == 207


@WINDOWS
def test_cancel_is_bound_to_original_account_device_and_query(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    (root / "needle-one.txt").touch()
    (root / "needle-two.txt").touch()
    roots = [("", str(root))]
    first = _run(tmp_path, roots, page_size=1)
    search_id = first["search_id"]
    for other in ({"owner": "elsewhere"}, {"device": "elsewhere"}, {"query": "other"}):
        assert _run(tmp_path, roots, cursor=search_id, cancel=True, **other) == {
            "ok": False, "error": "walk_cursor_invalid",
        }
    next_id = first["next_cursor"]
    stopped = _run(tmp_path, roots, cursor=search_id, cancel=True)
    assert stopped["ok"] is True and stopped["status"] == "cancellation_requested"
    resume = stopped["next_cursor"]
    assert stopped["continuation_allowed"] is True and resume and resume != search_id
    last = _run(tmp_path, roots, cursor=next_id)
    assert last["status"] == "cancelled" and not last["has_more"]
    assert last["entries"] == [] and last["next_cursor"] is None
    # #106: the stop hands back the rows it had not sent; they are received
    # with the resume cursor full pages use, and the resumed walk ends cleanly.
    resumed = _run(tmp_path, roots, cursor=resume)
    assert resumed["ok"] is True
    rows, end = _finish(tmp_path, roots, resumed)
    first_paths = {row["path"] for row in first["entries"]}
    assert {row["path"] for row in rows} == {"needle-one.txt", "needle-two.txt"} - first_paths
    assert end["status"] == "completed"


@WINDOWS
def test_walk_fails_closed_if_the_directory_position_changed(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    for name in ("needle-one.txt", "needle-two.txt"):
        (root / name).touch()
    roots = [("", str(root))]
    first = _run(tmp_path, roots, page_size=1)
    stamp = root.stat()
    (root / "needle-new.txt").touch()
    os.utime(root, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 2_000_000_000))
    assert _run(tmp_path, roots, cursor=first["next_cursor"]) == {
        "ok": False, "error": "walk_directory_changed",
    }


def test_member_limits_and_the_mcp_arguments_stay_grade_owned():
    assert (MEMBER_LIMITS.legacy_search_max_results, MEMBER_LIMITS.legacy_search_scan_cap,
            MEMBER_LIMITS.legacy_search_max_office_files, MEMBER_LIMITS.legacy_search_office_prefix_bytes,
            MEMBER_LIMITS.legacy_search_seconds) == (50, 2000, 8, 16 * 1024 * 1024, 180)
    assert (MEMBER_LIMITS.list_max_depth, MEMBER_LIMITS.list_max_rows, MEMBER_LIMITS.list_max_offset) == (
        3, 200, 10_000,
    )
    for field in (
        "legacy_search_max_results", "legacy_search_scan_cap", "legacy_search_max_office_files",
        "legacy_search_office_prefix_bytes", "legacy_search_seconds", "list_max_depth",
        "list_max_rows", "list_max_offset",
    ):
        assert getattr(ADMIN_LIMITS, field) is None
    assert "maximum" not in _list_properties(ADMIN_LIMITS)["depth"]
    assert _list_properties(MEMBER_LIMITS)["depth"]["maximum"] == 3
    cursor = "walk_" + "a" * 32
    args = {"path": "folder", "depth": 4, "cursor": cursor}
    assert not validate_tool_arguments("pc_list", args)
    assert validate_tool_arguments("pc_list", args, file_limits=ADMIN_LIMITS)
    assert not validate_tool_arguments("pc_list", {**args, "offset": 1}, file_limits=ADMIN_LIMITS)
    assert validate_tool_arguments("pc_search", {"query": "needle", "recursive": True})
    assert validate_tool_arguments("pc_search_contents", {"query": "needle", "cursor": cursor, "cancel": True})
    assert not validate_tool_arguments("pc_search_contents", {"query": "needle", "cancel": True})


def test_xlsx_search_matches_cell_values_and_skips_unreferenced_shared_strings(tmp_path):
    path = tmp_path / "fixture.xlsx"
    with ZipFile(path, "w") as archive:
        archive.writestr("xl/worksheets/sheet1.xml", (
            '<worksheet><sheetData><row><c t="s"><v>0</v></c>'
            '<c t="inlineStr"><is><t>second match</t></is></c></row></sheetData></worksheet>'
        ))
        archive.writestr("xl/sharedStrings.xml", "<sst><si><t>needle</t></si><si><t>stale</t></si></sst>")
    cancel = tmp_path / "cancel"
    assert search_document(path, "needle", cancel) == {"ok": True, "snippet": "needle"}
    assert search_document(path, "match", cancel) == {"ok": True, "snippet": "second match"}
    assert search_document(path, "stale", cancel) == {"ok": True, "snippet": None}


def test_admin_share_page_requires_a_registered_share_without_the_legacy_clock():
    config = {
        "roots": [("", "//server/share/folder")], "mode": "list", "owner": "owner",
        "device": "device", "request_ref": "test", "depth": 4,
    }
    command = pc_walk_command(**config, registered_share_roots=["//server/share"])
    assert "function Invoke-Page" in command
    assert "$padiemShareTargets" not in command
    with pytest.raises(ValueError):
        pc_walk_command(**config, registered_share_roots=["//server/elsewhere"])


@pytest.mark.parametrize("limits", [ADMIN_LIMITS, MEMBER_LIMITS])
def test_signed_dispatch_uses_the_verified_grade_for_multiple_roots_and_depth(monkeypatch, limits):
    async def verified(_request, _owner):
        return limits

    async def workspace(*args, **kwargs):
        return "workspace"

    commands = []

    async def dispatch(_request, *, command, **kwargs):
        assert kwargs["read_only"] is True
        commands.append(command)
        return oracle_mesh_engine_files._response({"ok": True})

    monkeypatch.setattr("app.member_grade_access.verified_pc_tool_limits", verified)
    monkeypatch.setattr(oracle_mesh_engine_files, "_dispatch_workspace_id", workspace)
    monkeypatch.setattr(oracle_mesh_engine_files, "dispatch_oracle_mesh_command_intent", dispatch)

    options = {
        "requested_mode": "dispatch", "mode": "dispatch", "session": object(),
        "scope_claim": {"ops": ["list", "search_content"]},
        "uid": "owner", "selected": "device", "target": {},
        "roots": [{"label": "a", "path": "D:/a"}, {"label": "b", "path": "D:/b"}],
    }

    async def stage(**payload):
        return (await oracle_mesh_engine_files._engine_pc_files_call_dispatch(
            object(), payload={"run_id": "run", "tool_call_ref": "test-ref", **payload}, **options,
        ))[0]

    response = asyncio.run(stage(op="search", path=".", query="needle", search_mode="content"))
    assert response.status_code == 200
    # The multi-root search is the bounded walk for both grades; the member row
    # adds its own totals and the administrator row sends None for them.
    assert "function Invoke-Page" in commands[0]
    assert "function Find-DocumentMatch" in commands[0]
    assert "$timeLimit=180" not in commands[0]
    if limits is MEMBER_LIMITS:
        assert "next_cursor=$next" in commands[0]
        config = _walk_config(commands[0])
        assert (config["max_results"], config["total_scan_cap"], config["session_ms"]) == (
            MEMBER_LIMITS.search_max_results, MEMBER_LIMITS.search_total_scan_cap,
            MEMBER_LIMITS.search_session_seconds * 1000,
        )
    else:
        config = _walk_config(commands[0])
        assert (config["max_results"], config["total_scan_cap"], config["session_ms"]) == (
            None, None, None,
        )
    response = asyncio.run(stage(op="list", path="a/", depth=4))
    assert response.status_code == (200 if limits is ADMIN_LIMITS else 422), response.body
    if limits is ADMIN_LIMITS:
        assert "function Invoke-Page" in commands[1] and "Add-DepthRow" not in commands[1]
    else:
        assert len(commands) == 1
        assert asyncio.run(stage(op="list", path="a/", depth=3)).status_code == 200
        assert "$cap=200" in commands[1] and "$maxDepth=3" in commands[1]

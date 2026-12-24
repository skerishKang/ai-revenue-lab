"""#9124 files level 6: which parser this helper starts, and what it does with one that fails, hangs or is stopped.

A folder of this test stands in for the installed one; no installed program is started.
"""
from __future__ import annotations

import hashlib
import io
import json
import subprocess
import sys
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[1]
for _path in (str(APP), str(APP.parents[1] / "packages" / "padiem-ai-core")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from claw_connect import helper_document_parser as parser  # noqa: E402
from claw_connect import helper_file_content as content  # noqa: E402
from claw_connect import helper_file_ops as ops  # noqa: E402
from claw_connect import helper_file_walk as walk  # noqa: E402
from claw_connect import helper_file_wire as mine  # noqa: E402
from padiem_ai_core import pc_file_op_wire as wire  # noqa: E402

VERSION, BYTES = "1.2.3", b"the parser"
WALK = {"v": 1, "op": "walk_content", "roots": [{"label": "문서", "root": "D:/문서", "relative": ""}], "mode": "content",
        "query": "말", "depth": 1, "page_size": 50, "cursor": None, "cancel": False, "binding": "c" * 64,
        "slice_ms": 1000, "max_results": None, "total_scan_cap": None, "session_ms": None, "content_max_bytes": None}


@pytest.fixture()
def installed(tmp_path, monkeypatch):
    folder = tmp_path / "Padiem"
    folder.mkdir()
    (folder / "padiem-document-parser.exe").write_bytes(BYTES)

    def manifest(**changes):
        row = {"filename": "padiem-document-parser.exe", "sha256": hashlib.sha256(BYTES).hexdigest(),
               "size_bytes": len(BYTES), **changes}
        (folder / "pc-helper-manifest.json").write_text(json.dumps({
            "schema": 1, "version": VERSION, "artifacts": [{"filename": "padiem-user-helper.exe"}, row]}), encoding="utf-8")

    manifest()
    monkeypatch.setattr(parser, "install_folder", lambda: folder)
    monkeypatch.setattr(parser, "_CHECKED", {})
    asked = []

    def run(argv, **_options):
        asked.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout=(run.version + "\r\n").encode("ascii"))

    run.version = VERSION
    monkeypatch.setattr(parser.subprocess, "run", run)
    return folder, manifest, asked, run


def test_the_manifests_own_parser_is_checked_once_and_again_when_it_changes(installed):
    folder, _manifest, asked, _run = installed
    exe = str(folder / "padiem-document-parser.exe")
    assert parser.parser_command() == parser.parser_command() == [exe] and asked == [[exe, "--version"]]
    (folder / "padiem-document-parser.exe").write_bytes(b"something else")
    with pytest.raises(parser.ParserMissing):
        parser.parser_command()
    assert len(asked) == 1                                  # a changed file is not even asked its version


@pytest.mark.parametrize("wrong", ["digest", "size", "name", "version", "no-manifest", "no-parser", "broken-manifest"])
def test_any_other_parser_is_no_parser(installed, wrong):
    folder, manifest, asked, run = installed
    if wrong == "digest":
        manifest(sha256="0" * 64)
    elif wrong == "size":
        manifest(size_bytes=1)
    elif wrong == "name":
        manifest(filename="other.exe")
    elif wrong == "version":
        run.version = "9.9.9"
    elif wrong == "broken-manifest":
        (folder / "pc-helper-manifest.json").write_bytes(b"{")
    else:
        name = "pc-helper-manifest.json" if wrong == "no-manifest" else "padiem-document-parser.exe"
        (folder / name).rename(folder / "moved")
    with pytest.raises(parser.ParserMissing):
        parser.parser_command()
    assert bool(asked) is (wrong == "version")


def _ask(monkeypatch, code, tick=lambda: None):
    monkeypatch.setattr(parser, "parser_command", lambda: [sys.executable, "-c", code])
    return parser.search_document(io.BytesIO(b"x" * 300_000), name="글.pdf", size=300_000, query="말", tick=tick)


def test_the_document_goes_in_as_bytes_and_a_broken_answer_is_said(monkeypatch):
    seen = ("import sys,json;d=sys.stdin.buffer.read();n=int.from_bytes(d[16:20],'big');h=json.loads(d[20:20+n]);"
            "print(json.dumps({'ok':True,'snippet':'%s %s %d %d'%(h['mode'],h['media_type'],h['size_bytes'],len(d)-20-n)}))")
    assert _ask(monkeypatch, seen) == {"snippet": "search application/pdf 300000 300000"}
    assert _ask(monkeypatch, "print('{\"ok\":true,\"snippet\":null}')") == {"snippet": None}
    assert _ask(monkeypatch, "print('{\"ok\":false,\"error\":\"encrypted\"}')") == {"error": "encrypted"}
    for broken in ("pass", "print('no json')", "print('[]')", "raise SystemExit(3)"):
        assert _ask(monkeypatch, broken) == {"error": "parser_execution_failed"}


def test_a_parser_that_never_answers_is_ended_and_a_stop_ends_it_at_once(monkeypatch):
    monkeypatch.setattr(parser, "FILE_OP_DEADLINE_SECONDS", 1)
    assert _ask(monkeypatch, "import time;time.sleep(60)") == {"error": "parser_timeout"}

    def stopped():
        raise ops.FileOpRefused("file_op_stopped")

    with pytest.raises(ops.FileOpRefused):
        _ask(monkeypatch, "import time;time.sleep(60)", tick=stopped)


def test_the_two_copies_judge_the_new_searches_the_same():
    page = {key: value for key, value in WALK.items() if key not in ("roots", "mode", "depth", "slice_ms")}
    page.update(op="search_content", root="D:/문서", relative="", page_scan_cap=1, page_ms=1)
    find = {"v": 1, "op": "find_names", "roots": [{"root": "D:/문서", "relative": "하위"}], "term": "*", "deep": True}
    for good in (WALK, page, find):
        assert mine.checked_op(good) == wire.checked_file_op(good) == good
        assert wire.op_level(good) == wire.LEVEL_CONTENT and wire.op_job(good) == "search"
        assert wire.op_roots(good) == ["D:/문서"] and wire.decode_file_op(wire.file_op_header(good)) == good
    bad = [{**WALK, "mode": "name"}, {**WALK, "mode": "list"}, {**WALK, "content_max_bytes": 0}, {**WALK, "op": "walk"},
           {**page, "content_max_bytes": "1"}, {**page, "op": "search_page"}, {**find, "roots": []}, {**find, "term": ""},
           {**find, "deep": 1}, {**find, "roots": [{"root": "//server/share", "relative": ""}]},
           {**find, "roots": [{"root": "D:/문서", "relative": "../밖"}]}, {**find, "roots": find["roots"] * 65}]
    for value in bad:
        assert mine.checked_op(value) is None and wire.checked_file_op(value) is None, value


def test_the_cursor_carries_that_some_file_was_left_out():
    place = walk.Place(7, 3, 1_760_000_000, 50, "abcd", True)
    read = walk.place_of(walk.cursor_of(place, "c" * 64))
    assert read == place and walk.place_of(walk.cursor_of(place._replace(deferred=False), "c" * 64)).deferred is False


def test_a_cloud_only_file_is_never_opened(tmp_path, monkeypatch):
    (tmp_path / "말 하나.txt").write_bytes("말".encode("utf-8"))
    monkeypatch.setattr(walk, "_NOT_DOWNLOADED", 0xFFFFFFFF)
    monkeypatch.setattr(content, "_text", lambda *_a, **_k: pytest.fail("opened"))
    op = {**WALK, "roots": [{"label": "문서", "root": str(tmp_path).replace("\\", "/"), "relative": ""}]}
    if sys.platform == "win32":
        answer = json.loads(ops.run_file_op(op))
        assert [row["content_state"] for row in answer["entries"]] == ["not_downloaded"]


@pytest.mark.parametrize("text,index", [("앞 찾", 2), ("😀😀찾", 2), ("a\0찾", 2), ("없음", -1), ("찾", 0)])
def test_a_place_in_a_text_counts_characters(text, index):
    assert content.place(text, "찾") == index

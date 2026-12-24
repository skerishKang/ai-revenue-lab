"""#9124 files level 6: searches inside files and the panel's search, helper and server command side by side.

Both really run on the same folder: the server's own PowerShell on one side, this helper on the other. The
documents are read by the same parser code on both sides; here a small folder with a release manifest and
a start command stands in for the installed one, which no test starts.
"""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import uuid
from pathlib import Path

import pytest

HERE = Path(__file__).resolve()
REPO = HERE.parents[3]
for _path in (str(HERE.parents[1]), str(REPO / "apps" / "padiem-chat"), str(REPO / "packages" / "padiem-ai-core"),
              str(HERE.parent / "_support")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from app.claw_pc_search_pager import pc_search_page_command  # noqa: E402
from app.claw_pc_walk import pc_walk_command  # noqa: E402
from app.pc_file_exchange_routes import _seed_search_command, _sweep_command  # noqa: E402
from claw_connect import helper_document_parser as parser  # noqa: E402
from helper_powershell_side import POWERSHELL, attrib, both_pages, helper, junction, powershell, spell  # noqa: E402

pytestmark = pytest.mark.skipif(sys.platform != "win32" or POWERSHELL is None,
                                reason="the server's own command needs Windows PowerShell")
BINDING, ID = "c" * 64, "0" * 32
FILLER = "아무 말이나 적은 줄입니다\r\n"


def _docx(text):
    import zipfile

    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr("[Content_Types].xml", '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
        archive.writestr("word/document.xml", '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/'
                         '2006/main"><w:body><w:p><w:r><w:t>%s</w:t></w:r></w:p></w:body></w:document>' % text)
    return out.getvalue()


@pytest.fixture(scope="module")
def tree():
    # Not below the usual temporary folder: that lies in a hidden one, where a search finds nothing.
    with tempfile.TemporaryDirectory(dir=Path.home(), prefix="padiem-parity-") as place:
        yield from _tree(Path(place))


def _tree(base):
    root = base / "승인 폴더"
    for folder in ("", "하위", "하위/깊은", "숨은"):
        (root / folder).mkdir()
    files = {
        "첫 줄.txt": "찾을말 이 첫 줄에 있다\n둘째\n", "가운데.md": FILLER * 5 + "앞말 " * 12 + "찾을말 뒤" + " 긴 말" * 90 + "\r\n끝",
        "큰 글.log": FILLER * 3000 + "드디어 찾을말\r\n" + FILLER, "경계.csv": "x" * 8190 + "찾을말",
        "영문.py": "a = 'Budget 2026'\n", "BUDGET.TXT": "nothing here\n", "없음.ini": "값=1\n", "빈.json": "",
        "utf8표식.txt": "\ufeff찾을말", "이모지.txt": "😀😀 찾을말 😀", "그림 찾을말.png": "찾을말", "하위/안쪽.sql": "-- 찾을말",
        "하위/깊은/더.html": "<b>찾을말</b>", "숨은/비밀.txt": "찾을말",
    }
    for name, text in files.items():
        (root / name).write_bytes(text.encode("utf-8"))
    (root / "utf16.txt").write_bytes("앞\r\n찾을말 뒤".encode("utf-16"))
    (root / "cp949.txt").write_bytes("찾을말".encode("cp949"))
    (root / "보고.docx").write_bytes(_docx("여기 찾을말 이 있다"))
    (root / "찾을말 이름만.docx").write_bytes(_docx("다른 내용"))
    (root / "찾을말 깨진.pdf").write_bytes(b"not a pdf")
    (root / "깨진.xlsx").write_bytes(b"PK\x03\x04")
    attrib("+h", root / "숨은")
    outside = base / "밖"
    outside.mkdir()
    (outside / "찾을말 비밀.txt").write_bytes("찾을말".encode("utf-8"))
    linked = junction(root / "바로가기", outside)
    (base / "state").mkdir()
    for folder in [path for path in root.rglob("*") if path.is_dir() and path.name != "바로가기"] + [root]:
        os.utime(folder, (1_760_000_000, 1_760_000_000))
    yield base, root
    attrib("-h", root / "숨은")
    if linked:
        os.rmdir(root / "바로가기")


@pytest.fixture()
def installed(monkeypatch):
    """The same parser code the installed file is built from, started with this Python."""
    paths = os.pathsep.join((str(REPO / "packages" / "padiem-ai-core"), str(REPO / "apps" / "korean-ai-code-agent" / "src")))
    monkeypatch.setenv("PYTHONPATH", paths)
    monkeypatch.setenv("PATH", os.path.dirname(sys.executable) + os.pathsep + os.environ["PATH"])
    monkeypatch.setattr(parser, "parser_command",
                        lambda: [sys.executable, "-P", "-m", "kagent.pc_document_binary_wire"])


def _same_word(page):
    """The older parser code this command falls back to has one word for every broken document."""
    for row in page["entries"]:
        row["reason"] = {"pdf_magic_mismatch": "invalid_document"}.get(row["reason"], row["reason"])
    return page


def _walk(base, folders, query, *, page_size=50, bound=None):
    ref = uuid.uuid4().hex

    def command(cursor=None):
        return pc_walk_command(
            roots=[(label, spell(path)) for label, path in folders], mode="content", owner="o", device="d",
            request_ref=ref, cursor=cursor, query=query, page_size=page_size, test_state_root=str(base / "state"),
            slice_ms=600_000, content_max_bytes=bound)

    op = {"op": "walk_content", "roots": [{"label": label, "root": spell(path), "relative": ""} for label, path in folders],
          "mode": "content", "query": query, "depth": 1, "page_size": page_size, "cursor": None, "cancel": False,
          "binding": BINDING, "slice_ms": 600_000, "max_results": None, "total_scan_cap": None, "session_ms": None,
          "content_max_bytes": bound}
    return list(both_pages(base, command, command, op, same=_same_word))


@pytest.mark.parametrize("query,page_size", [("찾을말", 50), ("찾을말", 3), ("budget", 50), ("없는 말", 50)])
def test_the_paged_walk_finds_the_same_files_lines_and_words(tree, installed, query, page_size):
    base, root = tree
    pages = _walk(base, [("문서", root)], query, page_size=page_size)
    rows = [row for page in pages for row in page["entries"]]
    assert not any("비밀" in row["path"] for row in rows)
    if query == "찾을말":
        states = {row["path"]: row["content_state"] for row in rows}
        assert states["보고.docx"] == states["큰 글.log"] == states["경계.csv"] == "matched"
        assert states["찾을말 이름만.docx"] == "name_only" and states["찾을말 깨진.pdf"] == "deferred"
        assert "cp949.txt" not in states and pages[-1]["truncation_reason"] == "content_deferred"


def test_several_folders_and_a_bound_on_documents(tree, installed):
    base, root = tree
    pages = _walk(base, [("가", root / "하위"), ("나", root)], "찾을말", bound=300)
    assert any(row["path"].startswith("가/") for page in pages for row in page["entries"])
    assert any(row["reason"] == "source_limit_exceeded" for page in pages for row in page["entries"])


def _member(root, query, cursor=None, *, state, page_size=50, bound=64 * 1024 * 1024):
    return pc_search_page_command(
        root=spell(root), query=query, mode="content", owner_id=ID, device_id=ID, cursor=cursor, page_size=page_size,
        max_content_file_bytes=bound, test_state_root=str(state), test_only=True)


def test_a_members_search_without_the_parser_is_the_same(tree, monkeypatch):
    """Without an installed parser both sides say so, and still show a document whose name matches."""
    base, root = tree
    monkeypatch.setattr(parser, "install_folder", lambda: base / "no such place")
    op = {"op": "search_content", "root": spell(root), "relative": "", "query": "찾을말", "page_size": 4, "cursor": None,
          "cancel": False, "binding": BINDING, "page_scan_cap": 4000, "total_scan_cap": 50_000, "max_results": 2000,
          "page_ms": 60_000, "session_ms": 600_000, "content_max_bytes": 50_000}
    ask = lambda cursor=None: _member(root, "찾을말", cursor, state=base / "state", page_size=4, bound=50_000)  # noqa: E731
    left_out = ("deferred_files",)                       # the helper counts a page's own, the command all so far
    pages = list(both_pages(base, ask, ask, op, apart=left_out))
    assert pages[-1]["office"] == "unavailable" or any(page["office"] == "unavailable" for page in pages)
    assert pages[-1]["truncation_reason"] == "content_deferred" and pages[-1]["has_more"] is True


def _found(rows):
    rows = rows if isinstance(rows, list) else [rows]
    return sorted(json.dumps(row, ensure_ascii=False, sort_keys=True) for row in rows)


@pytest.mark.parametrize("term", ["찾을말", "BUDGET", "*", "없는 이름"])
def test_the_panels_search_gives_the_same_rows(tree, term):
    base, root = tree
    seed = {"op": "find_names", "term": term, "deep": False, "roots": [{"root": spell(root), "relative": ""}]}
    legacy = powershell(_seed_search_command([{"path": spell(root)}], term), base, empty=[])
    assert _found(helper(seed)) == _found(legacy)
    for below in ("하위", "숨은"):
        deep = {**seed, "deep": True, "roots": [{"root": spell(root), "relative": below}]}
        assert _found(helper(deep)) == _found(powershell(_sweep_command(spell(root / below), term), base, empty=[]))


def test_the_panels_search_never_goes_through_a_link(tree):
    _base, root = tree
    asked = {"op": "find_names", "term": "비밀", "deep": True, "roots": [{"root": spell(root), "relative": ""}]}
    assert [row["Name"] for row in helper(asked)] == ["비밀.txt"]
    assert helper({**asked, "roots": [{"root": spell(root), "relative": "바로가기"}]}) == []

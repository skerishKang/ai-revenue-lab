"""#9124 files, second slice: the helper's answers are the server's PowerShell commands' answers.

Windows only. The same real folder is asked both ways - the command the server builds, run by Windows
PowerShell, and the helper's own read - and the parsed JSON must be the same, page by page: the rows and
their order, where a page ends and why, Korean and decomposed names, link and hidden folders.
Only what names a page (cursor, search id, expiry), one process measurement and the helper's own count
of folders it could not open differ by nature. Three answers differ on purpose and are pinned here as
such: which rows a cut deep listing keeps, a later line of a file that is not UTF-8, and a folder
below the start this account may not open (the helper leaves it out and counts it; the command ends).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[1]
ROOT = APP.parents[1]
for _path in (str(APP), str(ROOT / "apps" / "padiem-chat"), str(ROOT / "packages" / "padiem-ai-core")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from app.claw_pc_read_command import pc_read_chunk_command  # noqa: E402
from app.claw_pc_search_pager import pc_search_page_command  # noqa: E402
from app.claw_pc_walk import pc_walk_command  # noqa: E402
from app.oracle_mesh_pc_read import _pc_files_command  # noqa: E402
from claw_connect import helper_file_ops as ops  # noqa: E402

POWERSHELL = shutil.which("powershell.exe")
pytestmark = pytest.mark.skipif(sys.platform != "win32" or POWERSHELL is None,
                                reason="the server's own command needs Windows PowerShell")
BINDING = "c" * 64
ID = "0" * 32
BY_NATURE = ("next_cursor", "search_id", "expires_utc", "peak_working_set_bytes", "peak_buffer_chars",
             "skipped_folders")  # 옛 명령에 없는 도우미 칸(건너뛴 폴더 수)


def _spell(path) -> str:
    return str(path).replace("\\", "/")


def _powershell(script: str, base: Path) -> dict:
    target = base / "legacy-run.ps1"
    target.write_bytes(b"\xef\xbb\xbf" + ("[Console]::OutputEncoding=New-Object Text.UTF8Encoding $false\n"
                                           + script).encode("utf-8"))
    run = subprocess.run([POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(target)],
                         capture_output=True, timeout=120)
    return json.loads(run.stdout.decode("utf-8").strip())


def _helper(op: dict) -> dict:
    return json.loads(ops.run_file_op({"v": 1, **op}).decode("utf-8"))


def _attrib(flags: str, path) -> None:
    subprocess.run(["attrib", *flags.split(), str(path)], check=True, capture_output=True)


def _junction(link, target) -> bool:
    return subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                          capture_output=True).returncode == 0


NAMES = ["보고서.txt", "보고서 최종.TXT", "Report.txt", "REPORT-2.md", "it's <보고서> 아님".replace("<", "(").replace(">", ")"),
         "보고서&보고서's.txt", "z10.txt", "z2.txt", "résumé 보고서.txt", "co-op.txt", "coop.txt", "가나다.txt"]


@pytest.fixture(scope="module")
def tree():
    # Not below the usual temporary folder: that lies in a hidden one, where a search finds nothing.
    with tempfile.TemporaryDirectory(dir=Path.home(), prefix="padiem-parity-") as place:
        yield from _tree(Path(place))


def _tree(base):
    root = base / "승인 폴더"
    for folder in ("", "하위", "하위/보고서 모음", "하위/보고서 모음/깊은", "Beta", "alpha-dir", "빈 폴더"):
        (root / folder).mkdir()
        if folder != "빈 폴더":
            for name in NAMES:
                (root / folder / name).write_bytes(("내용 " + name).encode("utf-8"))
    (root / "Beta" / (unicodedata.normalize("NFD", "보고서 풀어쓴") + ".txt")).write_bytes(b"nfd")
    many = root / "많은 것"
    many.mkdir()
    for index in range(130):
        (many / ("보고서 %03d.txt" % index)).write_bytes(b"x" * index)
    hidden, system = root / "숨은 보고서", root / "시스템 보고서"
    for folder, flags in ((hidden, "+h"), (system, "+s")):
        folder.mkdir()
        (folder / "보고서 안.txt").write_bytes(b"x")
        _attrib(flags, folder)
    (root / "숨은 보고서.txt").write_bytes(b"x")
    _attrib("+h", root / "숨은 보고서.txt")
    outside = base / "밖 보고서"
    outside.mkdir()
    (outside / "보고서 비밀.txt").write_bytes(b"secret")
    link = root / "바로가기 보고서"
    made = _junction(link, outside)
    (base / "state").mkdir()
    # Written once more, so a folder's own record and its parent's say the same time from here on.
    for folder in [path for path in root.rglob("*") if path.is_dir() and path != link] + [root]:
        os.utime(folder, (1_760_000_000, 1_760_000_000))
    yield base, root
    for path in (hidden, system, root / "숨은 보고서.txt"):
        _attrib("-h -s", path)
    if made:
        os.rmdir(link)


def _plain(page: dict) -> dict:
    return {key: value for key, value in page.items() if key not in BY_NATURE}


def _both_pages(base, first_command, next_command, op):
    """Every page both ways, side by side."""
    legacy_cursor = mine_cursor = None
    pages = 0
    while True:
        legacy = _powershell(first_command() if legacy_cursor is None else next_command(legacy_cursor), base)
        mine = _helper({**op, "cursor": mine_cursor})
        assert _plain(mine) == _plain(legacy), pages
        assert (mine["next_cursor"] is None) == (legacy["next_cursor"] is None)
        yield mine
        pages += 1
        assert pages < 60
        legacy_cursor, mine_cursor = legacy["next_cursor"], mine["next_cursor"]
        if mine_cursor is None:
            return


# -- walk: the administrator's search and deep listing, and a search over several folders ------------
def _walk_op(roots, mode, query="", depth=1, page_size=50, **more):
    return {"op": "walk", "roots": roots, "mode": mode, "query": query, "depth": depth,
            "page_size": page_size, "cursor": None, "cancel": False, "binding": BINDING,
            "slice_ms": 600_000, "max_results": None, "total_scan_cap": None, "session_ms": None, **more}


def _walk_both(base, folders, mode, *, query="", depth=1, page_size=50, max_results=None, scans=None):
    import uuid

    ref = uuid.uuid4().hex

    def command(cursor=None):
        return pc_walk_command(
            roots=[(label, _spell(path)) for label, path, _root, _below in folders], mode=mode, owner="o",
            device="d", request_ref=ref, cursor=cursor, query=query, depth=depth, page_size=page_size,
            test_state_root=str(base / "state"), slice_ms=600_000, max_results=max_results,
            total_scan_cap=scans)

    roots = [{"label": label, "root": _spell(root), "relative": below} for label, _path, root, below in folders]
    return list(_both_pages(base, command, command, _walk_op(
        roots, mode, query, depth, page_size, max_results=max_results, total_scan_cap=scans)))


@pytest.mark.parametrize("query,page_size", [("보고서", 50), ("보고서", 7), ("REPORT", 50), ("없는 이름", 50)])
def test_a_name_search_gives_the_same_rows_on_the_same_pages(tree, query, page_size):
    base, root = tree
    pages = _walk_both(base, [("문서", root, root, "")], "name", query=query, page_size=page_size)
    paths = [row["path"] for page in pages for row in page["entries"]]
    assert len(paths) == len(set(paths)) and not any("숨은" in p or "시스템" in p or "바로가기" in p for p in paths)
    assert not any("비밀" in path for path in paths)
    if query == "보고서":
        assert any("풀어쓴" in unicodedata.normalize("NFC", path) for path in paths)


def test_a_search_over_several_folders_names_each_one_the_same(tree):
    base, root = tree
    folders = [("첫째", root / "하위", root, "하위"), ("둘째", root / "Beta", root, "Beta"),
               ("빈", root / "빈 폴더", root, "빈 폴더")]
    pages = _walk_both(base, folders, "name", query="보고서", page_size=5)
    assert {row["path"].split("/")[0] for page in pages for row in page["entries"]} == {"첫째", "둘째"}


@pytest.mark.parametrize("budget", [{"max_results": 9}, {"scans": 30}, {"max_results": 7}])
def test_a_search_with_a_total_stops_at_the_same_row_for_the_same_reason(tree, budget):
    base, root = tree
    pages = _walk_both(base, [("문서", root, root, "")], "name", query="보고서", page_size=7, **budget)
    assert pages[-1]["status"] == "truncated"


@pytest.mark.parametrize("depth", [2, 4])
def test_a_deep_listing_pages_the_same(tree, depth):
    base, root = tree
    pages = _walk_both(base, [("", root, root, "")], "list", depth=depth, page_size=50)
    names = [row["relative_path"] for page in pages for row in page["items"]]
    assert "숨은 보고서" in names and "숨은 보고서\\보고서 안.txt" not in names
    assert "바로가기 보고서\\보고서 비밀.txt" not in names


def test_a_page_ends_at_the_same_byte_budget(tmp_path):
    root = tmp_path / "긴 이름"
    root.mkdir()
    (tmp_path / "state").mkdir()
    for index in range(90):
        (root / (("%02d" % index) + "'&가" * 60 + ".txt")).write_bytes(b"x")
    pages = _walk_both(tmp_path, [("", root, root, "")], "list", depth=2)
    assert len(pages) > 2 and len(pages[0]["items"]) < 50


@pytest.mark.parametrize("where", ["없는 폴더", "가나다.txt"])
def test_a_folder_that_is_not_there_is_the_same_word(tree, where):
    base, root = tree
    legacy = _powershell(pc_walk_command(
        roots=[("", _spell(root / where))], mode="name", owner="o", device="d", request_ref=where, query="x",
        test_state_root=str(base / "state")), base)
    mine = _helper(_walk_op([{"label": "", "root": _spell(root), "relative": where}], "name", "x"))
    assert mine == legacy == {"ok": False, "error": "path_not_found"}


@pytest.mark.parametrize("where", ["바로가기 보고서", "숨은 보고서"])
def test_a_search_started_in_a_link_or_a_hidden_folder_is_refused_the_same(tree, where):
    base, root = tree
    if not os.path.lexists(root / where):
        pytest.skip("this account cannot make a junction")
    legacy = _powershell(pc_walk_command(
        roots=[("", _spell(root / where))], mode="name", owner="o", device="d", request_ref=where, query="보고서",
        test_state_root=str(base / "state")), base)
    mine = _helper(_walk_op([{"label": "", "root": _spell(root), "relative": where}], "name", "보고서"))
    assert mine == legacy == {"ok": False, "error": "walk_directory_changed"}


# -- search_page: a member's search below one folder ----------------------------------------------
def _search_op(root, query, relative="", page_size=50, **more):
    return {"op": "search_page", "root": _spell(root), "relative": relative, "query": query,
            "page_size": page_size, "cursor": None, "cancel": False, "binding": BINDING,
            "page_scan_cap": 4000, "total_scan_cap": 50_000, "max_results": 2000, "page_ms": 60_000,
            "session_ms": 600_000, **more}


def _search_command(base, root, query, *, relative="", page_size=50, cursor=None, scans=4000, total=50_000,
                    results=2000):
    return pc_search_page_command(
        root=_spell(root / relative), query=query, mode="name", owner_id=ID, device_id=ID, cursor=cursor,
        page_size=page_size, page_scan_cap=scans, total_scan_cap=total, max_results=results,
        test_state_root=str(base / "state"), test_only=True)


@pytest.mark.parametrize("query,options", [
    ("보고서", {}), ("보고서", {"page_size": 7}), ("report", {"page_size": 3}), ("없는 이름", {}),
    ("보고서", {"scans": 20}), ("보고서", {"total": 41}), ("보고서", {"results": 11, "page_size": 5}),
    ("보고서", {"relative": "하위/보고서 모음"}),
])
def test_a_members_search_gives_the_same_pages(tree, query, options):
    base, root = tree
    fields = {"scans": "page_scan_cap", "total": "total_scan_cap", "results": "max_results"}
    op = _search_op(root, query, **{fields.get(key, key): value for key, value in options.items()})
    pages = list(_both_pages(base, lambda: _search_command(base, root, query, **options),
                             lambda cursor: _search_command(base, root, query, cursor=cursor, **options), op))
    assert not any("비밀" in row["path"] for page in pages for row in page["entries"])


def test_a_members_search_below_a_hidden_folder_finds_nothing_the_same(tree):
    base, root = tree
    inside = root / "숨은 보고서" / "더 안쪽"
    (inside / "보고서 방").mkdir(parents=True, exist_ok=True)
    (inside / "보고서.txt").write_bytes(b"x")
    legacy = _powershell(_search_command(base, root, "보고서", relative="숨은 보고서/더 안쪽"), base)
    mine = _helper(_search_op(root, "보고서", relative="숨은 보고서/더 안쪽"))
    assert _plain(mine) == _plain(legacy) and mine["entries"] == [] and mine["scanned_total"] == 2


@pytest.mark.parametrize("where", ["없는 폴더", "가나다.txt", "숨은 보고서", "바로가기 보고서"])
def test_a_members_search_that_cannot_start_is_refused_the_same(tree, where):
    base, root = tree
    legacy = _powershell(_search_command(base, root, "보고서", relative=where), base)
    assert _helper(_search_op(root, "보고서", relative=where)) == legacy
    assert legacy == {"ok": False, "error": "search_root_invalid"}


# -- a folder this user may not open --------------------------------------------------------------
@pytest.fixture()
def plain_rights():
    """This process without its administrator privileges (backup rights open any folder)."""
    import ctypes
    from ctypes import wintypes

    kernel, security = ctypes.WinDLL("kernel32"), ctypes.WinDLL("advapi32")
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    security.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    security.AdjustTokenPrivileges.argtypes = [wintypes.HANDLE, wintypes.BOOL, ctypes.c_void_p, wintypes.DWORD,
                                               ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD)]
    token, size, before = wintypes.HANDLE(), wintypes.DWORD(), ctypes.create_string_buffer(4096)
    assert security.OpenProcessToken(kernel.GetCurrentProcess(), 0x28, ctypes.byref(token))  # adjust, query
    assert security.AdjustTokenPrivileges(token, True, None, len(before), before, ctypes.byref(size))
    yield
    security.AdjustTokenPrivileges(token, False, before, 0, None, None)


@pytest.fixture()
def closed(plain_rights):
    with tempfile.TemporaryDirectory(dir=Path.home(), prefix="padiem-closed-") as place:
        yield from _closed(Path(place))


def _closed(tmp_path):
    root = tmp_path / "섞인 폴더"
    for name in ("가", "나 닫힘", "다"):
        (root / name).mkdir(parents=True)
        (root / name / "보고서.txt").write_bytes(b"x")
    for folder in (*root.iterdir(), root):
        os.utime(folder)  # a folder's time in its parent's record is otherwise written a moment later
    (tmp_path / "state").mkdir()
    user = os.environ.get("USERNAME", "")
    shut = root / "나 닫힘"
    done = subprocess.run(["icacls", str(shut), "/deny", user + ":(RD)"], capture_output=True)
    try:
        if done.returncode != 0:
            pytest.skip("this account cannot deny itself a folder")
        try:
            os.listdir(shut)
        except PermissionError:
            yield tmp_path, root
        else:
            pytest.skip("this account can open the folder all the same")
    finally:
        subprocess.run(["icacls", str(shut), "/remove:d", user], capture_output=True)


def test_a_closed_folder_below_the_start_is_skipped_on_the_helper_and_stops_the_command(closed):
    """Deliberate difference (#10273, CTO decision).

    The command runs as SYSTEM and ends the whole read when it meets a folder below the start it may
    not open: the walk answers walk_read_failed and a member's search answers directory_changed. The
    helper reads as the signed-in user, so it leaves that folder out, goes on with the rest and says
    how many folders it could not open - the number only, never the folder's name. A folder that
    changed or vanished, a disk error and the start folder itself still end both reads the same way.
    """
    base, root = closed
    legacy = _powershell(pc_walk_command(
        roots=[("", _spell(root))], mode="name", owner="o", device="d", request_ref="r", query="보고서",
        test_state_root=str(base / "state")), base)
    assert legacy == {"ok": False, "error": "walk_read_failed"}
    mine = _helper(_walk_op([{"label": "", "root": _spell(root), "relative": ""}], "name", "보고서"))
    assert mine["ok"] is True and mine["status"] == "completed" and mine["skipped_folders"] == 1
    assert sorted(row["path"] for row in mine["entries"]) == ["가\\보고서.txt", "다\\보고서.txt"]
    assert "닫힘" not in json.dumps(mine, ensure_ascii=False)
    legacy = _powershell(_search_command(base, root, "보고서"), base)
    assert legacy["status"] == "truncated" and legacy["truncation_reason"] == "directory_changed"
    assert [row["path"] for row in legacy["entries"]] == ["가\\보고서.txt"]
    mine = _helper(_search_op(root, "보고서"))
    assert mine["status"] == "completed" and mine["skipped_folders"] == 1
    assert sorted(row["path"] for row in mine["entries"]) == ["가\\보고서.txt", "다\\보고서.txt"]
    assert "닫힘" not in json.dumps(mine, ensure_ascii=False)
    legacy, mine = _deep_both(base, root, "", 3, 200)  # the deep listing reads one folder level only
    assert mine == legacy and len(mine["items"]) == 5


# -- list_deep, list_named and read_lines -----------------------------------------------------------
def _deep_both(base, root, relative, depth, rows):
    from dataclasses import replace

    from padiem_ai_core.pc_tool_limits import MEMBER_LIMITS

    command = _pc_files_command(op="list", root=_spell(root), relative=relative, depth=depth,
                                limits=replace(MEMBER_LIMITS, list_max_rows=rows))
    return _powershell(command, base), _helper({"op": "list_deep", "root": _spell(root), "relative": relative,
                                                "depth": depth, "max_rows": rows})


@pytest.mark.parametrize("relative,depth,rows", [
    ("", 2, 200), ("", 3, 200), ("", 3, 2000), ("", 2, 5), ("하위", 2, 24), ("하위", 2, 25), ("하위", 2, 26),
    ("하위", 3, 37), ("하위", 3, 38), ("하위", 3, 39), ("하위", 3, 40), ("가나다.txt", 2, 200), ("없는 폴더", 2, 200),
    ("바로가기 보고서", 2, 200), ("빈 폴더", 3, 200),
])
def test_a_bounded_deep_listing_is_the_same(tree, relative, depth, rows):
    base, root = tree
    legacy, mine = _deep_both(base, root, relative, depth, rows)
    if not mine.get("truncated"):
        assert mine == legacy
        return
    # Cut: the same number of rows and the same words around them, every row one the whole listing has.
    assert {**mine, "items": len(mine["items"])} == {**legacy, "items": len(legacy["items"])}
    whole, _ = _deep_both(base, root, relative, depth, 2000)
    assert all(row in whole["items"] for row in mine["items"])
    assert [row for row in whole["items"] if row in mine["items"]] == mine["items"]


@pytest.mark.parametrize("relative,term,offset", [
    ("", "보고서", 0), ("", "REPORT", 0), ("", "없는 이름", 0), ("많은 것", "1", 0), ("많은 것", "1", 10),
    ("많은 것", "1", 500), ("하위", "'s", 0), ("하위", "*", 0), ("하위", ".", 0), ("하위/가나다.txt", "가나", 0),
    ("하위/가나다.txt", "없음", 0), ("없는 폴더", "가", 0), ("바로가기 보고서", "보고서", 0),
])
def test_the_panels_name_filter_is_the_same(tree, relative, term, offset):
    base, root = tree
    legacy = _powershell(_pc_files_command(op="list", root=_spell(root), relative=relative, offset=offset,
                                           page_size=10, filter_term=term), base)
    mine = _helper({"op": "list_named", "root": _spell(root), "relative": relative, "offset": offset,
                    "page_size": 10, "term": term})
    assert mine == legacy


KOREAN = "가나다라마바사 'PADIEM' <한글> & 문장 입니다."
LINES = {
    "lf.txt": "\n".join(KOREAN + str(n) for n in range(300)).encode("utf-8"),
    "crlf.txt": "\r\n".join(KOREAN + str(n) for n in range(300)).encode("utf-8") + b"\r\n",
    "cr.txt": b"a\rb\r\rc\n\nd\r", "bom.txt": b"\xef\xbb\xbf" + "첫 줄\n둘째 줄".encode("utf-8"),
    "empty.txt": b"", "newline.txt": b"\n", "zero.txt": b"one\ntwo\x00\nthree",
    "bad-near.txt": b"one\ntwo\nthree\xff\nfour", "bad-far.txt": b"one\ntwo\n" + b"x" * 3000 + b"\xff\n",
    "utf16.txt": "유니코드\n둘째".encode("utf-16"), "cut.txt": "줄\n끝".encode("utf-8")[:-1],
    "wide.txt": b"\n".join([b"a" * 100_000, b"<" * 30_000, b"b" * 100_000, b"c"]),
    "huge.txt": b"x" * 300_000 + b"\nshort", "huge-second.txt": b"short\n" + b"x" * 300_000 + b"\nlast",
    "huge-zero.txt": b"short\n" + b"x" * 300_000 + b"\x00\nlast", "edge.txt": b"y" * 1023 + b"\r\nnext\r" + b"z" * 1018 + b"\r\nq",
}


@pytest.mark.parametrize("name", sorted(LINES) + ["없음.txt", "하위"])
def test_line_ranges_are_the_same(tmp_path_factory, name):
    base = tmp_path_factory.mktemp("lines")
    root = base / "줄 폴더"
    (root / "하위").mkdir(parents=True)
    if name in LINES:
        (root / name).write_bytes(LINES[name])
    for start, count in ((1, 1000), (1, 1), (2, 1), (2, 2), (4, 3), (299, 5), (302, 5)):
        legacy = _powershell(pc_read_chunk_command(root=_spell(root), relative=name, start_line=start,
                                                   line_count=count), base)
        mine = _helper({"op": "read_lines", "root": _spell(root), "relative": name, "start_line": start,
                        "line_count": count})
        if name in ("bad-near.txt", "utf16.txt") and start > 1:
            assert mine == {"ok": False, "error": "encoding_unsupported"}
            assert legacy.get("text") == "" or legacy["error"] == "line_out_of_range"
            continue
        assert mine == legacy, (start, count)

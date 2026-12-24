"""#9124 files, second slice: the helper's paged searches and line reads, on their own.

What a comparison with the server's command cannot show: a page run twice, a helper restarted in the
middle of a search, a stop, a deadline, a cursor of another search, what is kept in memory, and that
nothing is written. Real temporary folders; no server, no PC and no secret is touched.
"""
from __future__ import annotations

import base64
import errno
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import tracemalloc
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

APP = Path(__file__).resolve().parents[1]
ROOT = APP.parents[1]
for _path in (str(APP), str(ROOT / "packages" / "padiem-ai-core")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from claw_connect import helper_direct_jobs as direct  # noqa: E402
from claw_connect import helper_file_more as more  # noqa: E402
from claw_connect import helper_file_ops as ops  # noqa: E402
from claw_connect import helper_file_walk as walk  # noqa: E402
from claw_connect import helper_file_wire as mine  # noqa: E402
from claw_connect.helper_door_client import DoorAnswer  # noqa: E402
from padiem_ai_core import pc_file_op_wire as wire  # noqa: E402

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="file reads run on Windows only")
BINDING, OTHER = "a1b2c" + "0" * 59, "d" * 64


@pytest.fixture()
def tree():
    # Not below the usual temporary folder: it lies in a hidden one, where a search finds nothing.
    with tempfile.TemporaryDirectory(dir=Path.home(), prefix="padiem-search-") as place:
        root = Path(place) / "승인 폴더"
        for folder in ("가", "가/깊은", "나", "다"):
            (root / folder).mkdir(parents=True)
            for index in range(9):
                (root / folder / ("보고서 %d.txt" % index)).write_bytes(b"x")
            (root / folder / "다른 것.txt").write_bytes(b"x")
        walk.forget_places()
        yield root


def _spell(path) -> str:
    return str(path).replace("\\", "/")


def _walk_op(root, query="보고서", **changes):
    return {"v": 1, "op": "walk", "roots": [{"label": "문서", "root": _spell(root), "relative": ""}],
            "mode": "name", "query": query, "depth": 1, "page_size": 7, "cursor": None, "cancel": False,
            "binding": BINDING, "slice_ms": 600_000, "max_results": None, "total_scan_cap": None,
            "session_ms": None, **changes}


def _search_op(root, query="보고서", **changes):
    return {"v": 1, "op": "search_page", "root": _spell(root), "relative": "", "query": query, "page_size": 7,
            "cursor": None, "cancel": False, "binding": BINDING, "page_scan_cap": 4000,
            "total_scan_cap": 50_000, "max_results": 2000, "page_ms": 60_000, "session_ms": 600_000, **changes}


def _lines_op(root, relative, start=1, count=10):
    return {"v": 1, "op": "read_lines", "root": _spell(root), "relative": relative, "start_line": start,
            "line_count": count}


def _run(op, **options):
    return json.loads(ops.run_file_op(op, **options).decode("utf-8"))


def _all(op, between=lambda: None):
    rows, pages = [], 0
    while True:
        page = _run(op)
        assert page["ok"] is True, page
        rows += [row["path"] for row in page["entries"]]
        pages += 1
        if page["next_cursor"] is None:
            return rows, pages
        between()
        op = {**op, "cursor": page["next_cursor"]}


KINDS = pytest.mark.parametrize("make", [_walk_op, _search_op], ids=["walk", "search_page"])


# -- run twice, restarted, stopped -------------------------------------------------------------
@KINDS
def test_a_helper_restarted_between_any_two_pages_gives_every_row_once(tree, make):
    rows, pages = _all(make(tree))
    assert len(rows) == len(set(rows)) == 36 and pages > 4
    assert _all(make(tree), between=walk.forget_places) == (rows, pages)


@KINDS
def test_a_page_run_twice_is_the_same_page_and_the_search_goes_on_from_either(tree, make):
    first = _run(make(tree))
    op = make(tree, cursor=first["next_cursor"])
    once = _run(op)
    walk.forget_places()                                            # the second run is another process
    again = _run(op)
    assert once == again
    follow = [_run({**op, "cursor": page["next_cursor"]})["entries"] for page in (once, again)]
    assert follow[0] == follow[1] != once["entries"]


@KINDS
def test_a_search_writes_nothing_on_the_pc(tree, make, tmp_path, monkeypatch):
    for name in ("LOCALAPPDATA", "PROGRAMDATA", "TEMP", "TMP"):
        monkeypatch.setenv(name, str(tmp_path))
    before = sorted((str(path), path.stat().st_mtime_ns) for path in tree.parent.rglob("*"))
    opened = []
    real = open
    monkeypatch.setattr("builtins.open", lambda *args, **kwargs: opened.append(args) or real(*args, **kwargs))
    _all(make(tree))
    assert opened == [] and list(tmp_path.iterdir()) == []
    assert sorted((str(path), path.stat().st_mtime_ns) for path in tree.parent.rglob("*")) == before


@KINDS
@pytest.mark.parametrize("restarted", [False, True])
def test_a_folder_on_the_way_that_changed_ends_the_search_with_the_servers_word(tree, make, restarted):
    page = _run(make(tree, page_size=3))
    time.sleep(0.02)
    (tree / "가" / "새 보고서.txt").write_bytes(b"x")
    os.utime(tree / "가")
    if restarted:
        walk.forget_places()
    answer = _run(make(tree, page_size=3, cursor=page["next_cursor"]))
    assert answer == {"ok": False, "error": ("walk_" if make is _walk_op else "search_") + "directory_changed"}


class Sink:
    def __init__(self, stop=None):
        self.frames, self.stop = [], stop or threading.Event()

    def send(self, frame):
        self.frames.append(frame)
        return True


@KINDS
def test_a_stop_in_the_middle_of_a_search_ends_the_job_as_cancelled(tree, make, monkeypatch):
    stop = threading.Event()
    monkeypatch.setattr(walk, "_CHECK_EVERY", 1)
    seen = []
    monkeypatch.setattr(walk, "holds", lambda name, part: (seen.append(name), len(seen) == 5 and stop.set())[1])
    sink = Sink(stop)
    ops.serve_file_op(make(tree), sink)
    assert [frame["status"] for frame in sink.frames] == ["started", "cancelled"]
    assert len(seen) == 5


def _late():
    ticks = iter(range(0, 10_000_000, ops.FILE_OP_DEADLINE_SECONDS + 1))
    return lambda: next(ticks)


def test_every_read_that_runs_past_the_deadline_ends_with_the_closed_word(tree):
    lines = tree / "줄.txt"
    lines.write_bytes(b"a\nb\n")
    folder = {"v": 1, "root": _spell(tree), "relative": ""}
    for op in (_walk_op(tree), _search_op(tree), _lines_op(tree, "줄.txt"),
               {**folder, "op": "list_named", "offset": 0, "page_size": 5, "term": "보"},
               {**folder, "op": "list_deep", "depth": 2, "max_rows": 200}):
        with pytest.raises(ops.FileOpRefused) as refused:
            ops.run_file_op(op, clock=_late())
        assert refused.value.code == "file_op_timed_out", op["op"]


@KINDS
def test_a_stop_that_names_the_cursor_ends_the_page_that_is_running_from_it(tree, make, monkeypatch):
    cursor = _run(make(tree))["next_cursor"]
    real, asked = walk.holds, []

    def holds(name, part):
        if not asked:
            asked.append(_run(make(tree, cursor=cursor, cancel=True)))
        return real(name, part)

    monkeypatch.setattr(walk, "holds", holds)
    page = _run(make(tree, cursor=cursor))
    assert asked[0]["ok"] is True and asked[0]["status"] == "cancellation_requested"
    assert page["status"] == "cancelled" and page["next_cursor"] is None and len(page["entries"]) <= 1
    assert walk._RUNNING == {}


def test_a_stopped_walk_can_be_gone_on_with_from_the_cursor_the_stop_gives_back(tree):
    cursor = _run(_walk_op(tree))["next_cursor"]
    stopped = _run(_walk_op(tree, cursor=cursor, cancel=True))
    assert _run(_walk_op(tree, cursor=stopped["next_cursor"])) == _run(_walk_op(tree, cursor=cursor))


# -- clocks and totals ----------------------------------------------------------------------------
@KINDS
def test_a_slow_page_ends_with_a_cursor_and_always_gets_somewhere(tree, make, monkeypatch):
    real = walk.holds
    monkeypatch.setattr(walk, "holds", lambda name, part: (time.sleep(0.004), real(name, part))[1])
    quick = {"slice_ms": 1} if make is _walk_op else {"page_ms": 30}
    page = _run(make(tree, page_size=50, **quick))
    assert page["status"] == "running" and page["truncation_reason"] == "page_time_limit"
    rows, pages = _all(make(tree, page_size=50, **quick))
    assert len(rows) == len(set(rows)) == 36 and pages > 1


def test_a_page_never_outlasts_the_time_one_job_may_take():
    assert walk.PAGE_SLICE_MS < ops.FILE_OP_DEADLINE_SECONDS * 1000
    page = walk._Page({**_search_op("D:/x")}, SimpleNamespace(), "")
    page._began -= walk.PAGE_SLICE_MS / 1000 + 1
    assert page.slice_over(60_000) and page.slice_over(None)


def test_a_search_older_than_its_session_is_over(tree, monkeypatch):
    member, wide = _run(_search_op(tree)), _run(_walk_op(tree, session_ms=600_000))
    monkeypatch.setattr(walk, "wall_clock", lambda: time.time() + 601)
    assert _run(_search_op(tree, cursor=member["next_cursor"])) == {"ok": False, "error": "search_cursor_expired"}
    late = _run(_walk_op(tree, session_ms=600_000, cursor=wide["next_cursor"]))
    assert late["status"] == "truncated" and late["truncation_reason"] == "session_time_limit"
    assert late["time_truncated"] is True and late["next_cursor"] is None


@KINDS
def test_totals_count_over_all_pages_even_after_a_restart(tree, make):
    rows, _ = _all(make(tree, max_results=10), between=walk.forget_places)
    assert len(rows) == 10


# -- confinement -----------------------------------------------------------------------------------
def test_a_cursor_of_another_search_or_of_the_servers_command_is_refused(tree):
    cursor = _run(_walk_op(tree))["next_cursor"]
    for op in (_walk_op(tree, cursor=cursor, binding=OTHER), _walk_op(tree, cursor="walk_" + "4" * 32),
               _walk_op(tree, cursor=cursor[len("walk_"):]), _search_op(tree, cursor=cursor),
               _walk_op(tree, cancel=True)):
        with pytest.raises(ops.FileOpRefused) as refused:
            ops.run_file_op(op)
        assert refused.value.code == "file_op_invalid"


@KINDS
def test_a_cursor_with_another_position_or_check_does_not_go_on(tree, make):
    cursor = _run(make(tree))["next_cursor"]
    head, digits = cursor[:-32], cursor[-32:]
    beyond = head + "ffffffff" + digits[8:]
    other = head + digits[:23] + "%04x" % (int(digits[23:27], 16) ^ 1) + digits[27:]
    for changed in (beyond, other):
        assert _run(make(tree, cursor=changed))["error"].endswith("directory_changed")


@pytest.mark.parametrize("relative", ["../밖", "..", "가/../..", "C:/Windows", "가:x", "가*", "가. ", "가//깊은"])
def test_no_new_read_accepts_a_path_that_leaves_or_disguises_the_folder(tree, relative):
    folder = {"v": 1, "root": _spell(tree), "relative": relative}
    walked = _walk_op(tree)
    walked["roots"][0]["relative"] = relative
    for op in (walked, _search_op(tree, relative=relative), _lines_op(tree, relative),
               {**folder, "op": "list_named", "offset": 0, "page_size": 5, "term": "보"},
               {**folder, "op": "list_deep", "depth": 2, "max_rows": 200}):
        with pytest.raises(ops.FileOpRefused) as refused:
            ops.run_file_op(op)
        assert refused.value.code == "file_op_invalid", op["op"]
        if op["op"] != "walk":
            with pytest.raises(ops.FileOpRefused):
                ops.run_file_op({**op, "relative": "가", "root": "//server/share"})


def test_no_read_goes_through_a_junction_or_reports_what_lies_behind_it(tree):
    outside = tree.parent / "밖"
    outside.mkdir()
    (outside / "보고서 비밀.txt").write_bytes("비밀\n".encode("utf-8"))
    link = tree / "보고서 바로가기"
    if subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)], capture_output=True).returncode:
        pytest.skip("this account cannot make a junction")
    try:
        for make in (_walk_op, _search_op):
            rows, _ = _all(make(tree))
            assert len(rows) == 36 and not any("비밀" in row or "바로가기" in row for row in rows)
        walked = _walk_op(tree)
        walked["roots"][0]["relative"] = link.name
        folder = {"v": 1, "root": _spell(tree), "relative": link.name}
        assert _run(walked) == {"ok": False, "error": "walk_directory_changed"}
        assert _run(_search_op(tree, relative=link.name)) == {"ok": False, "error": "search_root_invalid"}
        assert _run(_lines_op(tree, link.name + "/보고서 비밀.txt"))["error"] == "link_refused"
        for op in ({**folder, "op": "list_named", "offset": 0, "page_size": 5, "term": "보"},
                   {**folder, "op": "list_deep", "depth": 2, "max_rows": 200}):
            assert _run(op) == {"error": ops.LINK_MESSAGE_LIST}
        deep = _run({**folder, "relative": "", "op": "list_deep", "depth": 3, "max_rows": 200})
        assert link.name in [row["Name"] for row in deep["items"]]
        assert not any("비밀" in row["Name"] for row in deep["items"])
    finally:
        os.rmdir(link)


def test_a_folder_swapped_for_a_junction_between_two_pages_is_not_entered(tree):
    outside = tree.parent / "밖"
    outside.mkdir()
    (outside / "보고서 비밀.txt").write_bytes(b"x")
    page = _run(_walk_op(tree, page_size=3))
    inside = tree / "가"
    stamp = os.stat(inside).st_mtime_ns
    inside.rename(tree.parent / "치운 것")
    if subprocess.run(["cmd", "/c", "mklink", "/J", str(inside), str(outside)], capture_output=True).returncode:
        pytest.skip("this account cannot make a junction")
    try:
        os.utime(tree, ns=(stamp, stamp))
        answer = _run(_walk_op(tree, page_size=3, cursor=page["next_cursor"]))
        assert answer == {"ok": False, "error": "walk_directory_changed"}
    finally:
        os.rmdir(inside)


def test_a_link_in_the_way_is_refused_even_when_it_leads_back_into_the_approved_folder(tree):
    link = tree / "안쪽 바로가기"
    if subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(tree / "가")], capture_output=True).returncode:
        pytest.skip("this account cannot make a junction")
    try:
        relative = link.name + "/깊은"
        walked = _walk_op(tree)
        walked["roots"][0]["relative"] = relative
        assert _run(walked) == {"ok": False, "error": "walk_directory_changed"}
        assert _run(_search_op(tree, relative=relative)) == {"ok": False, "error": "search_root_invalid"}
        assert _run(_lines_op(tree, relative + "/보고서 1.txt"))["error"] == "link_refused"
    finally:
        os.rmdir(link)


@KINDS
def test_a_folder_that_was_hidden_between_two_pages_is_not_gone_on_in(tree, make):
    page = _run(make(tree, page_size=3))                       # hiding a folder leaves its time as it was
    assert subprocess.run(["attrib", "+h", str(tree / "가")], capture_output=True).returncode == 0
    answer = _run(make(tree, page_size=3, cursor=page["next_cursor"]))
    assert answer == {"ok": False, "error": ("walk_" if make is _walk_op else "search_") + "directory_changed"}


def test_the_system_account_runs_none_of_the_new_reads(tree):
    for op in (_walk_op(tree), _search_op(tree), _lines_op(tree, "가/보고서 1.txt")):
        with pytest.raises(ops.FileOpRefused) as refused:
            ops.run_file_op(op, env={"USERNAME": "SYSTEM"})
        assert refused.value.code == "file_op_not_user_session"


# -- a folder below the start this account may not open (#10273) ----------------------------------
@pytest.fixture()
def plain_rights():
    """This process without its administrator privileges (backup rights open any folder)."""
    import ctypes
    from ctypes import wintypes

    kernel, security = ctypes.WinDLL("kernel32"), ctypes.WinDLL("advapi32")
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    security.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    security.AdjustTokenPrivileges.argtypes = [wintypes.HANDLE, wintypes.BOOL, ctypes.c_void_p,
                                               wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD)]
    token, size, before = wintypes.HANDLE(), wintypes.DWORD(), ctypes.create_string_buffer(4096)
    assert security.OpenProcessToken(kernel.GetCurrentProcess(), 0x28, ctypes.byref(token))  # adjust, query
    assert security.AdjustTokenPrivileges(token, True, None, len(before), before, ctypes.byref(size))
    yield
    security.AdjustTokenPrivileges(token, False, before, 0, None, None)


@contextmanager
def _closed_folder(path: Path):
    """This account may list the folder's own record but not what lies inside it."""
    user = os.environ.get("USERNAME", "")
    if not user:
        pytest.skip("this account has no name to deny")
    done = subprocess.run(["icacls", str(path), "/deny", user + ":(RD)"], capture_output=True)
    try:
        if done.returncode != 0:
            pytest.skip("this account cannot deny itself a folder")
        try:
            os.listdir(path)
        except PermissionError:
            yield path
        else:
            pytest.skip("this account can open the folder all the same")
    finally:
        subprocess.run(["icacls", str(path), "/remove:d", user], capture_output=True)


@contextmanager
def _gated_tree(*, empty_first: bool = False):
    """Three folders at the top: two this account can list, one in the middle it may not open."""
    with tempfile.TemporaryDirectory(dir=Path.home(), prefix="padiem-gated-") as place:
        root = Path(place) / "승인 폴더"
        for folder in ("가", "나 닫힘", "다"):
            (root / folder).mkdir(parents=True)
            if empty_first and folder == "가":
                continue                     # made empty and never written to, so its own time never moves
            for index in range(4):
                (root / folder / ("보고서 %d.txt" % index)).write_bytes(b"x")
            (root / folder / "다른 것.txt").write_bytes(b"x")
        # A folder's own time reaches its parent's record a moment after the write; written once more
        # with one fixed time, the folder and the parent's record say the same thing before any read.
        for folder in [root, *(path for path in root.iterdir() if path.is_dir())]:
            os.utime(folder, (1_760_000_000, 1_760_000_000))
        with _closed_folder(root / "나 닫힘") as shut:
            walk.forget_places()
            yield root, shut


@pytest.fixture()
def gated(plain_rights):
    with _gated_tree() as tree:
        yield tree


@pytest.fixture()
def gated_empty_first(plain_rights):
    """The same tree with the first folder empty from the start: nothing is deleted to make it so."""
    with _gated_tree(empty_first=True) as tree:
        yield tree


def _answers(op, between=lambda: None):
    pages = []
    while True:
        page = _run(op)
        assert page["ok"] is True, page
        pages.append(page)
        if page["next_cursor"] is None:
            return pages
        between()
        op = {**op, "cursor": page["next_cursor"]}


@KINDS
def test_a_folder_below_the_start_this_account_may_not_open_is_skipped_and_counted(gated, make):
    root, _shut = gated
    pages = _answers(make(root))
    rows = [row["path"] for page in pages for row in page["entries"]]
    assert sorted(rows) == sorted("%s\\보고서 %d.txt" % (where, index) for where in ("가", "다") for index in range(4))
    assert sum(page["skipped_folders"] for page in pages) == 1
    assert not any("닫힘" in json.dumps(page, ensure_ascii=False) for page in pages)
    listed = _answers({**_walk_op(root, query=""), "mode": "list", "depth": 2, "page_size": 4})
    names = [item["relative_path"] for page in listed for item in page["items"]]
    assert "나 닫힘" in names and not any(name.startswith("나 닫힘\\") for name in names)
    assert sum(page["skipped_folders"] for page in listed) == 1


def test_several_closed_folders_are_skipped_and_each_is_counted(gated):
    root, _shut = gated
    other = root / "다 닫힘"
    other.mkdir()
    (other / "보고서 9.txt").write_bytes(b"x")
    with _closed_folder(other):
        for make in (_walk_op, _search_op):
            pages = _answers(make(root))
            rows = [row["path"] for page in pages for row in page["entries"]]
            assert len(rows) == 8 and not any("닫힘" in row for row in rows)
            assert sum(page["skipped_folders"] for page in pages) == 2
            assert all(page["skipped_folders"] in (0, 1) for page in pages)


def test_a_closed_folder_at_a_page_boundary_is_counted_on_the_same_page_every_time(gated_empty_first):
    root, _shut = gated_empty_first                   # the first folder is empty, so the first page ends at the closed one
    op = {**_walk_op(root, query=""), "mode": "list", "depth": 2, "page_size": 2}
    first = _run(op)
    assert [item["Name"] for item in first["items"]] == ["가", "나 닫힘"]
    assert first["skipped_folders"] == 1
    again = _run(op)
    walk.forget_places()
    restarted = _run(op)
    for other in (again, restarted):
        assert other["items"] == first["items"] and other["skipped_folders"] == first["skipped_folders"]
        assert other["offset"] == first["offset"] and other["has_more"] == first["has_more"]
    second = _run({**op, "cursor": first["next_cursor"]})
    walk.forget_places()
    second_restarted = _run({**op, "cursor": first["next_cursor"]})
    assert second == second_restarted and second["skipped_folders"] == 0
    assert [item["Name"] for item in second["items"]] == ["다", "다른 것.txt"]


@KINDS
def test_a_search_with_a_closed_folder_gives_the_same_rows_and_count_after_a_restart(gated, make):
    root, _shut = gated
    straight = _answers(make(root, page_size=3))
    restarted = _answers(make(root, page_size=3), between=walk.forget_places)
    shape = lambda pages: [([row["path"] for row in page["entries"]], page["skipped_folders"], page["status"])
                           for page in pages]
    assert shape(restarted) == shape(straight) and len(straight) > 2
    assert sum(page["skipped_folders"] for page in straight) == 1


def test_starting_in_a_closed_folder_still_answers_with_the_same_error(gated):
    root, shut = gated
    walked = _walk_op(root, query="보고서")
    walked["roots"][0]["relative"] = shut.name
    assert _run(walked) == {"ok": False, "error": "walk_read_failed"}
    searched = _run(_search_op(root, "보고서", relative=shut.name))
    assert searched["status"] == "truncated" and searched["truncation_reason"] == "directory_changed"
    assert searched["entries"] == [] and searched["next_cursor"] is None


@KINDS
@pytest.mark.parametrize("failure", [FileNotFoundError, OSError])
def test_an_error_that_is_not_permission_denied_still_ends_the_read(gated, make, monkeypatch, failure):
    root, shut = gated
    real, closed = os.scandir, os.path.normcase(str(shut))

    def scandir(path):
        if os.path.normcase(str(path)) == closed:
            raise (FileNotFoundError(errno.ENOENT, "gone") if failure is FileNotFoundError
                   else OSError(errno.EIO, "disk error"))
        return real(path)

    monkeypatch.setattr(walk.os, "scandir", scandir)
    answer = _run(make(root))
    if make is _walk_op:
        assert answer == {"ok": False, "error": "walk_read_failed"}
    else:
        assert answer["status"] == "truncated" and answer["truncation_reason"] == "directory_changed"


# -- memory -----------------------------------------------------------------------------------------
def _peak(op):
    tracemalloc.start()
    try:
        answer = _run(op)
        return answer, tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def test_a_line_or_a_file_far_larger_than_the_answer_is_not_held_in_memory(tree):
    big = tree / "한 줄.txt"
    with open(big, "wb") as handle:
        for _ in range(24):
            handle.write(b"x" * (1 << 20))
        handle.write(b"\nlast")
    answer, peak = _peak(_lines_op(tree, big.name))
    assert answer == {"ok": False, "error": "line_too_large"} and peak < 6 * (1 << 20)
    answer, peak = _peak(_lines_op(tree, big.name, start=2))
    assert answer["text"] == "last" and answer["eof"] is True and peak < 6 * (1 << 20)


def test_a_cut_deep_listing_keeps_only_the_rows_it_answers_with(tree, monkeypatch):
    kept = []
    real = more._children
    monkeypatch.setattr(more, "_children", lambda *args: kept.append(real(*args)) or kept[-1])
    answer = _run({"v": 1, "op": "list_deep", "root": _spell(tree), "relative": "가", "depth": 3, "max_rows": 4})
    assert answer["truncated"] is True and answer["total"] == 4 and [len(rows) for rows in kept] == [5]


def test_a_name_with_half_a_surrogate_pair_does_not_fail_the_folder(tree):
    (tree / "나" / "보고서 \ud83d.txt").write_bytes(b"x")
    rows, _ = _all(_walk_op(tree))
    assert len(rows) == 37 and any("\ufffd" in row for row in rows)


# -- the wire is a copy of the server's, and the helper says its level ----------------------------------
def _corpus():
    walked, page = _walk_op("D:/문서"), _search_op("D:/문서")
    good = "0" * 12 + "f" + "0" * 14 + BINDING[:5]
    listed = {**walked, "mode": "list", "query": "", "depth": 3}
    root = walked["roots"][0]
    named = {"v": 1, "op": "list_named", "root": "D:", "relative": "", "offset": 0, "page_size": 5, "term": "가"}
    deep = {"v": 1, "op": "list_deep", "root": "D:", "relative": "", "depth": 2, "max_rows": 200}
    lines = _lines_op("D:/문서", "a.txt")
    yes = [walked, page, listed, named, deep, lines, {**walked, "cursor": "walk_" + good}, {**page, "cursor": good},
           {**walked, "roots": [root, {**root, "relative": "가"}]}, {**page, "cursor": good, "cancel": True}]
    no = [{**walked, "cursor": good}, {**page, "cursor": "walk_" + good}, {**walked, "binding": "x"},
          {**walked, "roots": []}, {**walked, "roots": [root] * 65}, {**walked, "roots": [{**root, "extra": 1}]},
          {**walked, "roots": [{**root, "root": "//s/share"}]}, {**walked, "roots": [{**root, "relative": ".."}]},
          {**walked, "mode": "content"}, {**walked, "query": ""}, {**walked, "query": " x"}, {**walked, "depth": 2},
          {**listed, "query": "x"}, {**listed, "depth": 1}, {**listed, "roots": [root, root]},
          {**walked, "page_size": 51}, {**walked, "page_size": 0}, {**walked, "slice_ms": 0},
          {**walked, "max_results": 0}, {**walked, "max_results": True}, {**walked, "cancel": 1},
          {**page, "query": "가" * 201}, {**page, "query": "a\nb"}, {**page, "page_ms": "1"},
          {**page, "relative": "a/../b"}, {**page, "extra": 1}, {**named, "term": ""}, {**named, "term": "a\x00"},
          {**named, "page_size": 2001}, {**deep, "depth": 1}, {**deep, "max_rows": 2001}, {**deep, "depth": True},
          {**lines, "relative": ""}, {**lines, "start_line": 0}, {**lines, "line_count": 1001}]
    return [(op, True) for op in yes] + [(op, False) for op in no]


@pytest.mark.parametrize("op,good", _corpus(), ids=lambda value: None if isinstance(value, dict) else str(value))
def test_the_helper_and_the_server_judge_every_new_operation_the_same_way(op, good):
    assert mine.checked_op(op) == wire.checked_file_op(op) == (op if good else None)
    if good:
        assert wire.decode_file_op(wire.file_op_header(op) + "x") == op


def test_the_two_copies_hold_the_same_limits_and_this_helper_runs_the_second_level():
    names = [name for name in dir(wire) if name.endswith("_MAX") and name != "TOKEN_CHARS_MAX"]
    assert len(names) > 8
    for name in names:
        assert getattr(mine, name) == getattr(wire, name), name
    assert mine._KEYS == wire._KEYS
    assert max(wire.op_level({"op": name}) for name in wire.FILE_OPS) == 2
    assert max(wire.op_level({"op": name}) for name in (*wire.WRITE_OPS, *wire.MOVE_OPS)) == 4
    assert mine.FILES_LEVEL == wire.op_level({"op": wire.OP_EDIT_LARGE}) == wire.LEVEL_LARGE_EDIT == 8


def test_the_take_says_the_level_only_when_file_reads_are_run(tree):
    sent = {}

    def take_post(path, headers, body):
        sent.clear()
        sent.update(headers)
        return DoorAnswer(200, {}, json.dumps({"ok": True, "job": None, "server_time": 1}).encode())

    key = SimpleNamespace(public_hex="a" * 64, node="node//x", sign=lambda message: b"s" * 64)
    door = SimpleNamespace(now=lambda: 1_900_000_000, learn=lambda *args: None)
    for files in (True, False):
        jobs = direct.JobsDoor(door=door, key=key, take_post=take_post, report_post=None, files=files)
        assert jobs.take()[0] == "empty"
        assert sent.get(direct.FILES_LEVEL_HEADER) == (str(mine.FILES_LEVEL) if files else None)
        assert sent.get(direct.FILES_OPT_IN_HEADER) == ("1" if files else None)


def test_a_search_page_goes_through_the_job_frames_like_every_read(tree):
    sink = Sink()
    ops.serve_file_op(_walk_op(tree), sink)
    assert [frame["status"] for frame in sink.frames] == ["started", "stdout", "ok"]
    assert len(json.loads(base64.b64decode(sink.frames[1]["data_b64"]))["entries"]) == 7

"""#9124 files, second slice - one page of a listing or a name search below approved folders.

Two operations, because the server has two commands and a caller reads the answer of the one it asked:
``walk`` (an administrator's deep listing or name search, and any search over several folders) and
``search_page`` (a member's name search below one folder). Each visits entries in the folder's own
order, never enters or reports a hidden, system or link entry in a search, and ends its page at the
same places the server's command ends it.

* Nothing is written. The server's commands keep their place in a file; here the page cursor itself
  holds it: how many entries were visited, how many rows were given, when the search began, the
  page size, a check of the folders it stands in, and the search it belongs to. So a page that is
  run twice (the helper went away in the middle) gives the same rows, a helper that was restarted
  goes on from any cursor by visiting the entries again without reporting them, and no half-written
  state can be left.
* This process also remembers the last few places it stopped, to go on without that second visit.
  Losing that memory changes no answer, only the time.
* A folder on the way that changed between two pages ends the search with the server's own word.
* A folder below the start that this account may not open (permission denied) is left out: the walk
  goes on and the answer says how many folders were skipped, never their names. Every other error
  (the folder changed or vanished, a disk error) and the start folder itself still end the read as
  they always did. The helper reads as the signed-in user while the PowerShell command read as
  SYSTEM, so this reaches folders the command rarely met.
* The same two pages also look inside files (``walk_content``, ``search_content``; helper_file_content
  says how). One page starts at most one batch of documents. A file that could not be looked into makes
  the finished search say so, on whichever page it was met: the cursor carries that one fact along.
* A cursor only works for the search it was given for, and never reaches outside the operation's own
  approved folders: it holds numbers, not a path.
"""
from __future__ import annotations

import hashlib
import json
import os
import stat
import threading
import time
import unicodedata
from collections import OrderedDict
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Callable, Iterator, Mapping, NamedTuple

from .helper_file_content import NOTHING, Found, is_document, look_into, looks_inside
from .helper_file_more import HIDDEN_SYSTEM_LINK, attributes_of, holds, printed_bytes
from .helper_file_ops import _CHECK_EVERY, _fail, _inside, _jdump, _spell, _target, _ticks
from .helper_file_wire import OP_SEARCH_CONTENT, OP_SEARCH_PAGE, OP_WALK, OP_WALK_CONTENT

_LINK = 0x400
_SYSTEM = 0x4
_NOT_DOWNLOADED = 0x1000 | 0x0040_0000  # Windows: the bytes are not on this PC (offline, recall on access)
WALK_PAGE_ENTRIES = 2000  # tier-limit-keep: 4 서버 명령이 한 답에서 보는 항목 수와 같은 값(표식으로 이어짐)
WALK_PAGE_BYTES = 49_152  # tier-limit-keep: 4 서버 명령의 한 답 크기와 같은 값(표식으로 이어짐)
PAGE_SLICE_MS = 20_000  # tier-limit-keep: 2 한 쪽이 쓰는 시간 조각(표식으로 이어짐, 총량 제한 아님)
_PLACES_KEPT = 64  # tier-limit-keep: 4 기억해 두는 멈춘 자리 수(잊어도 답은 같고 시간만 더 듦)
_DOCUMENTS_A_PAGE = 8
_LEFT_OUT = 0x80  # the bit beside the page size (at most 50): some file could not be looked into
_ROWS_COUNTED = 0xFFFF  # tier-limit-keep: 4 표식에 적는 줄 수의 칸 크기(총 줄 상한은 2,000)

#: The one clock a cursor's start is measured on; a test may move it.
wall_clock: Callable[[], float] = time.time


class WalkRefused(Exception):
    """A page that ends with one of the server's own closed words."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


# -- the cursor -----------------------------------------------------------------------------
class Place(NamedTuple):
    """What a cursor holds."""

    visited: int
    rows: int
    started: int
    page_size: int
    check: str
    deferred: bool = False

    def told(self) -> Place:
        """The place with the one fact written beside its page size read out of it."""
        return self._replace(page_size=self.page_size & ~_LEFT_OUT, deferred=bool(self.page_size & _LEFT_OUT))


def cursor_of(place: Place, binding: str) -> str:
    return "%08x%04xf%08x%02x%s%s" % (place.visited, min(place.rows, _ROWS_COUNTED), place.started,
                                      place.page_size | (_LEFT_OUT if place.deferred else 0), place.check, binding[:5])  # tier-limit-keep: 3 표식의 칸 자리(형식)


def place_of(cursor: str) -> Place:
    digits = cursor[-32:]
    return Place(int(digits[:8], 16), int(digits[8:12], 16), int(digits[13:21], 16),  # tier-limit-keep: 3 표식의 칸 자리(형식)
                 int(digits[21:23], 16), digits[23:27]).told()  # tier-limit-keep: 3 표식의 칸 자리(형식)


# -- the walk itself ------------------------------------------------------------------------
class _Frame:
    """One folder being visited: its path below the walk's folder, and how many entries were."""

    __slots__ = ("path", "relative", "index", "stamp", "scan")

    def __init__(self, path: str, relative: str, index: int = 0, stamp: int | None = None) -> None:
        self.path = path
        self.relative = relative
        self.index = index
        self.stamp = os.lstat(path).st_mtime_ns if stamp is None else stamp
        self.scan: Any = None

    def close(self) -> None:
        if self.scan is not None:
            self.scan.close()
            self.scan = None


class Visit(NamedTuple):
    root: int
    level: int
    name: str
    relative: str
    status: os.stat_result
    attributes: int

    @property
    def folder(self) -> bool:
        return bool(self.attributes & stat.FILE_ATTRIBUTE_DIRECTORY)


class _Trail:
    """Visits every entry below some folders, one at a time, each folder's own entries in its order."""

    def __init__(self, folders: list[str], *, tick: Callable[[], None], changed: str,
                 may_open: Callable[[str, str], bool], deepest: int | None = None) -> None:
        self._folders = folders
        self.tick = self._tick = tick
        self._changed = changed
        self._may_open = may_open
        self._deepest = deepest
        self.root = 0
        self.frames: list[_Frame] = []
        self.visited = 0
        self.skipped = 0  # folders below the start this account may not open, left out of the walk
        self._next: Visit | None = None
        self._again = False

    def folder_of(self, visit: Visit) -> str:
        return self._folders[visit.root]

    def _leave(self, frame: _Frame) -> None:
        frame.close()
        self.frames.pop()
        if not self.frames:
            self.root += 1

    def peek(self) -> Visit | None:
        """The entry that comes next, or None after the last one."""
        while self._next is None:
            if not self.frames:
                if self.root >= len(self._folders):
                    return None
                folder = self._folders[self.root]
                if not os.path.isdir(folder):
                    raise WalkRefused("path_not_found")
                self.frames.append(_Frame(folder, ""))
            frame = self.frames[-1]
            if frame.scan is None:
                try:
                    self._open(frame)
                except PermissionError:
                    # Only permission denied, and only below the folder the read started in: that
                    # folder alone is left out and counted. The start folder itself, a folder that
                    # changed or vanished and any other error still end the read.
                    if not frame.relative:
                        raise
                    self.skipped += 1
                    self._leave(frame)
                    continue
            found = next(frame.scan, None)
            if found is None:
                self._leave(frame)
                continue
            status = found.stat(follow_symlinks=False)
            relative = frame.relative + "\\" + found.name if frame.relative else found.name
            self._next = Visit(self.root, len(self.frames), found.name, relative, status,
                               attributes_of(status))
        return self._next

    def _open(self, frame: _Frame) -> None:
        # Entries only visited again were judged when they were first visited, and the places the
        # walk goes on from are judged when that is done (resume).
        if not self._again and not self._may_open(frame.path, self._folders[self.root]):
            raise WalkRefused(self._changed)
        if os.lstat(frame.path).st_mtime_ns != frame.stamp:
            raise WalkRefused(self._changed)
        frame.scan = os.scandir(frame.path)
        for _ in range(frame.index):
            if next(frame.scan, None) is None:
                raise WalkRefused(self._changed)

    def advance(self) -> None:
        """Count the entry just peeked at as visited, and enter it when it is a folder to enter."""
        visit, self._next = self._next, None
        if visit is None:
            raise ValueError("nothing was looked at")
        if self.visited % _CHECK_EVERY == 0:
            self._tick()
        frame = self.frames[-1]
        frame.index += 1
        self.visited += 1
        if (visit.folder and not visit.attributes & HIDDEN_SYSTEM_LINK
                and (self._deepest is None or visit.level < self._deepest)):
            try:
                child = _Frame(os.path.join(frame.path, visit.name), visit.relative)
            except PermissionError:  # its own record cannot be read either: left out like a closed one
                self.skipped += 1
                return
            self.frames.append(child)

    def settle(self) -> None:
        """Stand right before the next entry, so one place always looks the same."""
        try:
            self.peek()
        except (OSError, WalkRefused):
            pass  # the next page meets the same folder and says so itself

    def check(self) -> str:
        """Four digits that differ when a folder on the way, or the place in it, is another one."""
        told = [self.root, [[frame.relative, frame.index, frame.stamp] for frame in self.frames]]
        return hashlib.sha256(json.dumps(told).encode("ascii")).hexdigest()[:4]  # tier-limit-keep: 3 표식의 칸 자리(형식)

    def resume(self, place: Place, kept: tuple[int, tuple[tuple[str, str, int, int], ...]] | None) -> None:
        """Go back to a cursor's place: from this process's memory, else by visiting again."""
        if kept is not None:
            self.root = kept[0]
            self.frames = [_Frame(*frame) for frame in kept[1]]
            self.visited = place.visited
        else:
            self._again = True
            while self.visited < place.visited:
                if self.peek() is None:
                    raise WalkRefused(self._changed)
                self.advance()
            self.settle()
            self._again = False
        folder = self._folders[self.root] if self.root < len(self._folders) else ""
        for frame in self.frames:
            if (not self._may_open(frame.path, folder)
                    or os.lstat(frame.path).st_mtime_ns != frame.stamp):
                raise WalkRefused(self._changed)
        if self.check() != place.check:
            raise WalkRefused(self._changed)

    def kept(self) -> tuple[int, tuple[tuple[str, str, int, int], ...]]:
        return self.root, tuple((f.path, f.relative, f.index, f.stamp) for f in self.frames)

    def close(self) -> None:
        for frame in self.frames:
            frame.close()


# -- what this process remembers: places it stopped at, and pages a stop may name -----------------
_LOCK = threading.Lock()
_PLACES: OrderedDict[str, Any] = OrderedDict()
_RUNNING: dict[str, threading.Event] = {}


def _remember(cursor: str, kept: Any) -> None:
    with _LOCK:
        _PLACES[cursor] = kept
        _PLACES.move_to_end(cursor)
        while len(_PLACES) > _PLACES_KEPT:
            _PLACES.popitem(last=False)


def forget_places() -> None:
    """What a restart does to this memory."""
    with _LOCK:
        _PLACES.clear()


@contextmanager
def _page_of(cursor: str | None) -> Iterator[threading.Event]:
    """The stop signal of the page that continues this cursor."""
    stopped = threading.Event()
    if cursor is not None:
        with _LOCK:
            stopped = _RUNNING.setdefault(cursor, stopped)
    try:
        yield stopped
    finally:
        if cursor is not None:
            with _LOCK:
                _RUNNING.pop(cursor, None)


def _stop_page(cursor: str) -> None:
    with _LOCK:
        running = _RUNNING.get(cursor)
    if running is not None:
        running.set()


# -- parts both pages share -------------------------------------------------------------------
def _is_folder(path: str, denied: int) -> bool:
    try:
        attributes = attributes_of(os.lstat(path))
    except OSError:
        return False
    return bool(attributes & stat.FILE_ATTRIBUTE_DIRECTORY) and not attributes & denied


def _above(folder: str) -> list[str]:
    """Every folder from below the drive down to this one."""
    drive, rest = os.path.splitdrive(os.path.normpath(folder))
    paths, walk = [], drive + os.sep
    for part in rest.split(os.sep):
        if part:
            walk = os.path.join(walk, part)
            paths.append(walk)
    return paths


def _start(op: Mapping[str, Any]) -> str | None:
    """The folder one search starts in, or None when a link lies in the way or it is outside."""
    target, linked = _target(op)
    if linked or (os.path.lexists(target) and not _inside(str(target), _spell(op["root"]))):
        return None
    return os.path.normpath(str(target))


class _Page:
    """One page: where it starts, its clocks, and the cursor it ends with."""

    def __init__(self, op: Mapping[str, Any], trail: _Trail, prefix: str) -> None:
        self.op = op
        self.trail = trail
        self._prefix = prefix
        self.place = place_of(op["cursor"]) if op["cursor"] is not None else Place(
            0, 0, int(wall_clock()), op["page_size"], "")
        self.rows: list[dict[str, Any]] = []
        self.visited = 0
        self.deferred = 0  # files of this page that could not be looked into
        self.office = "none"
        self._began = time.monotonic()
        self._skipped = 0

    def resume(self) -> None:
        if self.op["cursor"] is not None:
            with _LOCK:
                kept = _PLACES.get(self.op["cursor"])
            self.trail.resume(self.place, kept)
        # Skipped before the place this page starts at belong to the pages before it: a helper that
        # visits the entries again to get here counts them the same way and does not report them.
        self._skipped = self.trail.skipped

    @property
    def skipped(self) -> int:
        """Folders left out while making this page, counted from its own start."""
        return self.trail.skipped - self._skipped

    @property
    def total(self) -> int:
        return self.place.rows + len(self.rows)

    def full(self) -> bool:
        return len(self.rows) >= self.place.page_size

    def results_reached(self) -> bool:
        return self.op["max_results"] is not None and self.total >= self.op["max_results"]

    def scans_reached(self) -> bool:
        return self.op["total_scan_cap"] is not None and self.trail.visited >= self.op["total_scan_cap"]

    def session_over(self) -> bool:
        session = self.op["session_ms"]
        return session is not None and (wall_clock() - self.place.started) * 1000 >= session

    def slice_over(self, slice_ms: int | None) -> bool:
        most = PAGE_SLICE_MS if slice_ms is None else min(slice_ms, PAGE_SLICE_MS)
        return (time.monotonic() - self._began) * 1000 >= most

    @property
    def left_out(self) -> bool:
        return self.place.deferred or self.deferred > 0

    def inside(self, visit: Visit, *, whole_line: bool, bounded_text: bool) -> Found:
        """Look into one visited file, and keep what the page has to say about it."""
        if visit.attributes & _NOT_DOWNLOADED:
            found = Found("deferred", reason="not_downloaded")
        else:
            path = os.path.join(self.trail.folder_of(visit), visit.relative)
            found = look_into(path, visit.status.st_size, self.op, self.trail.tick,
                              whole_line=whole_line, bounded_text=bounded_text)
            if is_document(visit.name):
                if found.reason == "extractor_unavailable":
                    self.office = "unavailable" if self.office == "none" else self.office
                elif found.state != "deferred" or bounded_text:
                    self.office = "parser"
        self.deferred += found.state == "deferred"
        return found

    def add(self, row: dict[str, Any] | None) -> None:
        if row is not None:
            self.rows.append(row)
        self.trail.advance()
        self.visited += 1

    def cursor(self) -> str:
        """The cursor of the place this page ends at."""
        self.trail.settle()
        place = Place(self.trail.visited, self.total, self.place.started, self.place.page_size,
                      self.trail.check(), self.left_out)
        cursor = self._prefix + cursor_of(place, self.op["binding"])
        _remember(cursor, self.trail.kept())
        return cursor


# -- walk -----------------------------------------------------------------------------------
def _walk_may_open(listing: bool) -> Callable[[str, str], bool]:
    def may_open(path: str, folder: str) -> bool:
        # Above the folder: no link. The folder itself: no link, and for a search not hidden or
        # system. Below it: neither, whichever is asked.
        above = {os.path.normcase(part) for part in _above(folder)}
        top = os.path.normcase(folder)
        for part in _above(path):
            key = os.path.normcase(part)
            strict = key not in above or (key == top and not listing)
            if not _is_folder(part, HIDDEN_SYSTEM_LINK if strict else _LINK):
                return False
        return _is_folder(os.path.splitdrive(path)[0] + os.sep, _LINK)

    return may_open


def _walk_row(page: _Page, visit: Visit) -> dict[str, Any] | None:
    op = page.op
    size = 0 if visit.folder else visit.status.st_size
    if op["mode"] == "list":
        return {"Name": visit.name, "Length": size, "Modified": _ticks(visit.status),
                "PSIsContainer": visit.folder, "relative_path": visit.relative, "depth": visit.level}
    if visit.attributes & HIDDEN_SYSTEM_LINK:
        return None
    named = holds(unicodedata.normalize("NFC", visit.name), op["query"])
    offline = bool(visit.attributes & _NOT_DOWNLOADED)
    found = NOTHING
    if op["op"] == OP_WALK_CONTENT:
        if visit.folder:
            return None
        if not offline and looks_inside(visit.name):
            found = page.inside(visit, whole_line=True, bounded_text=False)
            # The server's command shows a text file only for what is in it, a document for its name too.
            named = named and is_document(visit.name)
    if not named and found.state != "matched":
        return None
    label = op["roots"][visit.root]["label"]
    several = len(op["roots"]) > 1  # tier-limit-keep: 3 옛 명령과 같은 모양: 폴더가 여럿이면 이름표를 붙임
    return {"path": label + "/" + visit.relative if several else visit.relative,
            "size_bytes": size, "modified_utc": _ticks(visit.status),
            "content_state": "not_downloaded" if offline else "name_only" if found is NOTHING else found.state,
            "line": found.line, "snippet": found.snippet, "reason": found.reason}


def _walk_rows(page: _Page, stopped: threading.Event) -> tuple[str, str]:
    """Fill the page: (``more``, ``end``, ``budget`` or ``cancelled``, why)."""
    op, trail = page.op, page.trail
    used = documents = 0
    if page.session_over():
        return "budget", "session_time_limit"
    while True:
        if stopped.is_set():
            return "cancelled", "cancelled"
        if page.scans_reached():
            return "budget", "scan_total_limit"
        visit = trail.peek()
        if visit is None:
            return "end", "none"
        if page.full():
            return "more", "page_full"
        if page.visited >= WALK_PAGE_ENTRIES:
            return "more", "scan_page_limit"
        if op["op"] == OP_WALK_CONTENT and is_document(visit.name) and not (
                visit.folder or visit.attributes & (HIDDEN_SYSTEM_LINK | _NOT_DOWNLOADED)):
            if documents >= _DOCUMENTS_A_PAGE:
                return "more", "office_page_limit"
            documents += 1
        if page.visited and page.slice_over(op["slice_ms"]):
            return "more", "page_time_limit"
        row = _walk_row(page, visit)
        if stopped.is_set():
            return "cancelled", "cancelled"
        if row is not None:
            size = printed_bytes(row) + 1
            if page.rows and used + size > WALK_PAGE_BYTES:
                return "more", "page_full"
            used += size
        page.add(row)
        if page.scans_reached():
            return "budget", "scan_total_limit"
        if page.results_reached():
            return "budget", "result_limit"


def _walk(op: Mapping[str, Any], *, tick: Callable[[], None]) -> bytes:
    if op["cancel"]:
        _stop_page(op["cursor"])
        return _jdump({"ok": True, "status": "cancellation_requested", "search_id": op["cursor"],
                       "next_cursor": op["cursor"], "continuation_allowed": True})
    listing = op["mode"] == "list"
    folders = [_start(entry) for entry in op["roots"]]
    if None in folders:
        return _fail("walk_directory_changed")
    trail = _Trail(folders, tick=tick, changed="walk_directory_changed", may_open=_walk_may_open(listing),
                   deepest=op["depth"] if listing else None)
    page = _Page(op, trail, "walk_")
    try:
        with _page_of(op["cursor"]) as stopped:
            page.resume()
            ending, reason = _walk_rows(page, stopped)
            here = page.cursor()
            skipped = page.skipped
    except WalkRefused as refused:
        return _fail(refused.code)
    except OSError:  # as the server's command: a folder this user may not open ends the page
        return _fail("walk_read_failed")
    finally:
        trail.close()
    more = ending == "more"
    if listing:
        return _jdump({"ok": True, "offset": page.place.visited, "has_more": more, "truncated": False,
                       "next_cursor": here if more else None, "skipped_folders": skipped,
                       "items": page.rows})
    status = {"more": "running", "end": "completed", "budget": "truncated"}.get(ending, ending)
    if ending == "end" and page.left_out:
        status, reason = "truncated", "content_deferred"
    return _jdump({
        "ok": True, "status": status, "truncation_reason": reason, "mode": op["mode"],
        "query": op["query"], "engine": "bounded-stream", "office": page.office, "search_id": here,
        "next_cursor": here if more else None, "continuation_allowed": more,
        "has_more": more or ending == "budget", "truncated": status == "truncated",
        "scan_truncated": reason == "scan_total_limit",
        "time_truncated": reason == "session_time_limit", "count": len(page.rows),
        "skipped_folders": skipped, "entries": page.rows})


# -- search_page ------------------------------------------------------------------------------
def _search_may_open(path: str, _folder: str) -> bool:
    return _is_folder(path, HIDDEN_SYSTEM_LINK)


def _search_row(page: _Page, visit: Visit) -> dict[str, Any] | None:
    if visit.attributes & HIDDEN_SYSTEM_LINK:
        return None
    named, found = holds(visit.name, page.op["query"]), NOTHING
    if page.op["op"] == OP_SEARCH_CONTENT:
        if visit.folder or not looks_inside(visit.name):
            return None
        found = page.inside(visit, whole_line=False, bounded_text=True)
        named = named and is_document(visit.name)
    if not named and found.state != "matched":
        return None
    return {"path": visit.relative,
            "size_bytes": 0 if visit.folder else visit.status.st_size,  # tier-limit-keep: 3 옛 답의 칸 이름(상한 아님)
            "modified_utc": _ticks(visit.status), "line": found.line,
            "content_state": "name_only" if found is NOTHING else found.state, "snippet": found.snippet}


def _search_limit(page: _Page, stopped: threading.Event) -> tuple[str, str] | None:
    """The first limit this page has reached, in the order the server's command looks at them."""
    op = page.op
    if stopped.is_set():
        return "cancelled", "cancelled"
    if page.session_over():
        return "truncated", "session_time_limit"
    if page.slice_over(op["page_ms"]):
        return "running", "page_time_limit"
    if op["page_scan_cap"] is not None and page.visited >= op["page_scan_cap"]:
        return "running", "scan_page_limit"
    if page.scans_reached():
        return "truncated", "scan_total_limit"
    if page.full():
        return "running", "page_full"
    if page.results_reached():
        return "truncated", "result_limit"
    return None


def _search_rows(page: _Page, stopped: threading.Event, visible: bool) -> tuple[str, str]:
    """Fill the page: (the search's status, why it stopped here)."""
    ending: tuple[str, str] | None = None
    while ending is None:
        ending = _search_limit(page, stopped)
        if ending is not None:
            break
        try:
            visit = page.trail.peek()
        except (OSError, WalkRefused):  # as the server's command: such a folder ends the search here
            return "truncated", "directory_changed"
        if visit is None:
            return ("truncated", "content_deferred") if page.left_out else ("completed", "none")
        row = _search_row(page, visit) if visible else None
        if stopped.is_set():
            return "cancelled", "cancelled"
        page.add(row)
    if ending[0] == "running" and page.results_reached():
        return "truncated", "result_limit"
    return ending


def _expiry(op: Mapping[str, Any], started: int) -> str | None:
    if op["session_ms"] is None:
        return None
    moment = datetime.fromtimestamp(started + op["session_ms"] / 1000, tz=timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.%f") + "0Z"


def _search_page(op: Mapping[str, Any], *, tick: Callable[[], None]) -> bytes:
    if op["cancel"]:
        _stop_page(op["cursor"])
        return _jdump({"ok": True, "status": "cancellation_requested"})
    folder = _start(op)
    if (folder is None or not all(_is_folder(part, _LINK | _SYSTEM) for part in _above(folder))
            or not _is_folder(folder, HIDDEN_SYSTEM_LINK)):
        return _fail("search_root_invalid")
    # Below a hidden folder the server's command looks at the first level and finds nothing in it.
    visible = all(_is_folder(part, HIDDEN_SYSTEM_LINK) for part in _above(folder))
    trail = _Trail([folder], tick=tick, changed="search_directory_changed", may_open=_search_may_open,
                   deepest=None if visible else 0)
    page = _Page(op, trail, "")
    if op["cursor"] is not None and page.session_over():
        return _fail("search_cursor_expired")
    try:
        with _page_of(op["cursor"]) as stopped:
            try:
                page.resume()
            except OSError:
                return _fail("search_directory_changed")
            status, reason = _search_rows(page, stopped, visible)
            here = page.cursor()
            skipped = page.skipped
    except WalkRefused as refused:
        return _fail(refused.code)
    finally:
        trail.close()
    running = status == "running"
    return _jdump({
        "ok": True, "status": status, "truncation_reason": reason, "search_id": here,
        "next_cursor": here if running else None, "continuation_allowed": running,
        "has_more": status in ("running", "truncated"), "truncated": status == "truncated",
        "scan_truncated": reason in ("scan_total_limit", "session_time_limit", "directory_changed",
                                     "result_limit", "content_deferred"),
        "engine": "bounded-stream" if op["op"] == OP_SEARCH_CONTENT else "list", "office": page.office,
        "parser_error": "parser_not_installed" if page.office == "unavailable" else "", "page_size": page.place.page_size,
        "session_time_ms": op["session_ms"], "count": len(page.rows), "total_results": page.total,
        "scanned_page": page.visited, "scanned_total": trail.visited, "deferred_files": page.deferred,
        "skipped_folders": skipped,
        "expires_utc": _expiry(op, page.place.started), "entries": page.rows})


RUNNERS = {OP_WALK: _walk, OP_WALK_CONTENT: _walk, OP_SEARCH_PAGE: _search_page, OP_SEARCH_CONTENT: _search_page}

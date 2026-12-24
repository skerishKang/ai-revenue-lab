"""#9124 files, second slice - the bounded reads that need no page cursor.

* ``list_named``: one page of the entries of one folder whose name holds a fragment (the file panel's
  filter), folders first, hidden, system and link entries left out.
* ``list_deep``: a folder a few levels deep in one bounded answer (at most ``max_rows`` rows).
* ``read_lines``: a range of whole lines of one UTF-8 text file, the answer at most 256 KiB.

Each prints what the server's own PowerShell command prints (helper_file_ops says how that is held),
stops at a stop signal or the deadline between steps, and keeps no more than its own answer in
memory: a file is read a kilobyte at a time and a line that cannot fit the answer is not kept.
"""
from __future__ import annotations

import codecs
import os
import sys
from typing import Any, Callable, Iterator, Mapping

from .helper_file_ops import (
    LINK_MESSAGE_LIST, LINK_MESSAGE_READ, _CHECK_EVERY, _CULTURE_KEY, _entry, _fail, _inside, _jdump,
    _name_key, _row, _spell, _target,
)
from .helper_file_wire import OP_LIST_DEEP, OP_LIST_NAMED, OP_READ_LINES

#: Hidden, system and reparse-point (link) entries: never found by a search, never walked into.
HIDDEN_SYSTEM_LINK = 0x2 | 0x4 | 0x400
LINES_ANSWER_BYTES = 262_144  # tier-limit-keep: 3 받는 쪽 한계 - 서버 줄 읽기 명령의 답 크기와 같은 값
_READER_BYTES = 1024  # tier-limit-keep: 4 옛 명령의 글 읽기 버퍼 크기(깨진 글자를 알아채는 위치가 같도록)
_FILE_BUFFER = 1 << 20  # tier-limit-keep: 4 파일 읽기 버퍼(한 번에 메모리에 두는 크기)
_FIND_FROM_START = 0x0040_0000  # Windows search flag: look from the start of the name


def _ordinal_find() -> Callable[[str, str], int]:
    """Where a text holds a fragment (-1: nowhere), case ignored the way the server's command ignores it."""
    if sys.platform != "win32":
        return lambda text, part: text.lower().find(part.lower())
    import ctypes

    find = ctypes.windll.kernel32.FindStringOrdinal
    find.argtypes = [ctypes.c_ulong, ctypes.c_wchar_p, ctypes.c_int, ctypes.c_wchar_p, ctypes.c_int,
                     ctypes.c_int]
    find.restype = ctypes.c_int
    return lambda text, part: find(_FIND_FROM_START, text, -1, part, -1, 1)


_find_ordinal = _ordinal_find()


def holds(text: str, part: str) -> bool:
    return _find_ordinal(text, part) >= 0


def place(text: str, part: str) -> int:
    """The position of the fragment in the text (which may hold any character), or -1."""
    index = _find_ordinal(text.replace("\0", "\x01"), part)
    if index <= 0 or sys.platform != "win32" or text.isascii() or max(text) <= "\uffff":
        return index
    # Windows counts UTF-16 units; a character past the first plane is two of them.
    units = 0
    for at, char in enumerate(text):
        if units >= index:
            return at
        units += 1 + (char > "\uffff")
    return index


def attributes_of(status: os.stat_result) -> int:
    return getattr(status, "st_file_attributes", 0)


def printed_bytes(value: Any) -> int:
    """How many bytes the server's command prints for this value: it spells a few characters longer."""
    data = _jdump(value)
    longer = 5 * sum(data.count(mark) for mark in (b"'", b"<", b">", b"&"))
    return (longer + len(data) + 4 * data.count("\u0085".encode("utf-8"))
            + 3 * (data.count("\u2028".encode("utf-8")) + data.count("\u2029".encode("utf-8"))))


def _listed_target(op: Mapping[str, Any]) -> tuple[Any, bytes | None]:
    """The folder (or file) a listing names, or the answer that refuses it."""
    target, linked = _target(op)
    if linked:
        return target, _jdump({"error": LINK_MESSAGE_LIST})
    if not os.path.lexists(target):
        return target, _jdump({"error": "path_not_found"})
    if not _inside(str(target), _spell(op["root"])):
        return target, _jdump({"error": LINK_MESSAGE_LIST})
    return target, None


# -- list_named -----------------------------------------------------------------------------
def _list_named(op: Mapping[str, Any], *, tick: Callable[[], None]) -> bytes:
    target, refusal = _listed_target(op)
    if refusal is not None:
        return refusal
    status = os.stat(target)
    itself = _row(target.name, status)
    target_is_file = not itself["PSIsContainer"]
    entries: list[dict[str, Any]] = []
    if target_is_file:
        if holds(target.name, op["term"]) and not attributes_of(status) & HIDDEN_SYSTEM_LINK:
            entries.append(itself)
    else:
        with os.scandir(target) as scan:
            for count, found in enumerate(scan):
                if count % _CHECK_EVERY == 0:
                    tick()
                if not holds(found.name, op["term"]):
                    continue
                if not attributes_of(found.stat(follow_symlinks=False)) & HIDDEN_SYSTEM_LINK:
                    entries.append(_entry(found))
    entries.sort(key=_name_key)
    offset, size = op["offset"], op["page_size"]
    page = entries[offset:offset + size]
    return _jdump({"offset": offset, "total": len(entries),
                   "has_more": len(page) + offset < len(entries),
                   "target_is_file": target_is_file, "items": page})


# -- list_deep ------------------------------------------------------------------------------
def _children(folder: str, keep: int, tick: Callable[[], None]) -> list[tuple[dict[str, Any], int]]:
    """The first ``keep`` entries of one folder, folders before files, as Get-ChildItem gives them."""
    folders: list[tuple[dict[str, Any], int]] = []
    files: list[tuple[dict[str, Any], int]] = []
    try:
        with os.scandir(folder) as scan:
            for count, found in enumerate(scan):
                if count % _CHECK_EVERY == 0:
                    tick()
                row = _entry(found)
                chosen = folders if row["PSIsContainer"] else files
                if len(chosen) < keep:
                    chosen.append((row, attributes_of(found.stat(follow_symlinks=False))))
                if len(folders) >= keep:
                    break
    except OSError:
        return []  # a folder this user may not open adds no rows, as in the server's command
    return (folders + files)[:keep]


def _list_deep(op: Mapping[str, Any], *, tick: Callable[[], None]) -> bytes:
    """A listing that fits is the server's row for row. One that is cut keeps the first rows in the
    folders' own order; the server's command keeps as many, picked by an unstable sort of equal keys.
    """
    target, refusal = _listed_target(op)
    if refusal is not None:
        return refusal
    rows: list[dict[str, Any]] = []
    truncated = False
    cap, depth = op["max_rows"], op["depth"]
    status = os.stat(target)
    alone = _row(target.name, status)
    frontier = [(str(target), "")]
    level = 1
    while frontier and level <= depth and not truncated:
        below: list[tuple[str, str]] = []
        for folder, prefix in frontier:
            tick()
            # One entry past the cap is enough to know that something was left out.
            keep = cap - len(rows) + 1
            found = (_children(folder, keep, tick) if level > 1 or alone["PSIsContainer"]
                     else [(alone, attributes_of(status))])
            for row, attributes in found:
                if len(rows) >= cap:
                    truncated = True
                    break
                relative = prefix + "\\" + row["Name"] if prefix else row["Name"]
                rows.append({"Name": row["Name"], "Length": 1 if row["PSIsContainer"] else row["Length"],
                             "Modified": row["Modified"], "PSIsContainer": row["PSIsContainer"],
                             "relative_path": relative, "depth": level})
                if row["PSIsContainer"] and not attributes & HIDDEN_SYSTEM_LINK:
                    below.append((os.path.join(folder, row["Name"]), relative))
            if truncated:
                break
        if len(rows) >= cap:
            # Exactly full is only a cut when a deeper folder is still to be listed.
            truncated = truncated or (bool(below) and level < depth)
            break
        frontier = below
        level += 1
    rows.sort(key=lambda row: (_CULTURE_KEY or str.casefold)(row["relative_path"]))
    return _jdump({"offset": 0, "total": len(rows), "has_more": False, "truncated": truncated,
                   "depth": depth, "items": rows})


# -- read_lines -----------------------------------------------------------------------------
class _LineReader:
    """Lines of a strict UTF-8 file, ended by CR, LF or CRLF, read a kilobyte at a time.

    One answer is not the server's on purpose: asked for a later line of a file whose first kilobyte
    is not UTF-8, its command answers "nothing here, end of file"; this says encoding_unsupported,
    as both say when asked for the first line.

    It looks ahead exactly as far as the server's reader does, so bytes that are not UTF-8 are
    noticed after the same line. A line keeps at most ``room`` bytes of text; the rest is only
    looked through.
    """

    def __init__(self, handle: Any, tick: Callable[[], None]) -> None:
        self._handle = handle
        self._tick = tick
        self._decoder = codecs.getincrementaldecoder("utf-8")("strict")
        self._text = ""
        self._at = 0
        self._reads = 0

    def _fill(self) -> bool:
        self._text, self._at = "", 0
        while not self._text:
            if self._reads % _CHECK_EVERY == 0:
                self._tick()
            self._reads += 1
            data = self._handle.read(_READER_BYTES)
            if not data:
                return False
            self._text = self._decoder.decode(data)
        return True

    def at_end(self) -> bool:
        return self._at >= len(self._text) and not self._fill()

    def _pieces(self) -> Iterator[str]:
        """The parts of the next line, without its end; the reader stands after that end."""
        while True:
            ends = [at for at in (self._text.find("\r", self._at), self._text.find("\n", self._at)) if at >= 0]
            if not ends:
                yield self._text[self._at:]
                self._at = len(self._text)
                if not self._fill():
                    return
                continue
            end = min(ends)
            yield self._text[self._at:end]
            self._at = end + 1
            if self._text[end] == "\r" and (self._at < len(self._text) or self._fill()):
                if self._text[self._at] == "\n":
                    self._at += 1
            return

    def skip(self) -> None:
        for _piece in self._pieces():
            pass

    def line(self, room: int) -> tuple[str | None, bool]:
        """(the line, or None when it is longer than ``room`` bytes; whether it holds a zero character)."""
        kept: list[str] = []
        size, zero = 0, False
        for piece in self._pieces():
            zero = zero or "\x00" in piece
            size += len(piece)
            if size <= room:
                kept.append(piece)
            else:
                kept.clear()
        return ("".join(kept) if size <= room else None), zero


def _lines_answer(op: Mapping[str, Any], size: int, count: int, text: str, more: bool,
                  reason: str | None) -> dict[str, Any]:
    return {"ok": True, "unit": "lines", "size_bytes": size, "start_line": op["start_line"],
            "line_count": count, "text": text, "eof": not more, "partial": False, "truncated": more,
            "truncation_reason": reason, "has_more": more,
            "next_cursor": op["start_line"] + count if more else None, "source_complete": True}


def _fitted(op: Mapping[str, Any], size: int, rows: list[str], reason: str | None) -> bytes:
    """The answer with as many whole lines as its byte limit holds; ``reason`` says why more is left."""
    more = reason is not None
    held = [printed_bytes(row) - len('""') for row in rows]
    total = sum(held)
    while True:
        if more and not rows:
            return _fail("line_too_large")
        frame = printed_bytes(_lines_answer(op, size, len(rows), "", more, reason))
        if frame + total + len("\\n") * max(len(rows) - 1, 0) <= LINES_ANSWER_BYTES:
            return _jdump(_lines_answer(op, size, len(rows), "\n".join(rows), more, reason))
        rows.pop()
        total -= held.pop()
        more, reason = True, "response_bytes_limit"


def _read_lines(op: Mapping[str, Any], *, tick: Callable[[], None]) -> bytes:
    target, linked = _target(op)
    if linked:
        return _fail("link_refused", message=LINK_MESSAGE_READ)
    if not os.path.lexists(target):
        return _fail("not_a_file")
    status = os.stat(target)
    if _row(target.name, status)["PSIsContainer"]:
        return _fail("not_a_file")
    if not _inside(str(target), _spell(op["root"])):
        return _fail("link_refused", message=LINK_MESSAGE_READ)
    try:
        with open(target, "rb", buffering=_FILE_BUFFER) as handle:
            return _lines_of(op, status.st_size, _LineReader(handle, tick))
    except (UnicodeDecodeError, OSError):
        # The server's command gives this one answer for bytes that are not UTF-8 and for a file
        # that cannot be opened.
        return _fail("encoding_unsupported")


def _lines_of(op: Mapping[str, Any], size: int, reader: _LineReader) -> bytes:
    number = 1
    while number < op["start_line"] and not reader.at_end():
        reader.skip()
        number += 1
    if number < op["start_line"]:
        return _fail("line_out_of_range")
    rows: list[str] = []
    seen, room, cut = 0, LINES_ANSWER_BYTES, False
    while seen < op["line_count"] and not reader.at_end():
        # Once a line did not fit, no later line can be in the answer; they are only looked through.
        text, zero = reader.line(-1 if cut else room)
        if zero:
            return _fail("binary_text_rejected")
        seen += 1
        if text is None:
            cut = True
        elif not cut:
            if op["start_line"] == 1 and seen == 1 and text.startswith("\ufeff"):
                text = text[1:]
            rows.append(text)
            room -= len(text)
    more = not reader.at_end()
    # A line that did not fit ends the answer before it: the byte limit decided, not the line count.
    return _fitted(op, size, rows,
                   "response_bytes_limit" if cut else "line_count_limit" if more else None)


RUNNERS = {OP_LIST_NAMED: _list_named, OP_LIST_DEEP: _list_deep, OP_READ_LINES: _read_lines}

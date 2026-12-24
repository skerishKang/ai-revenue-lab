"""#9124 files - what a file operation may ask: the helper's copy of the server's wire rules.

A copy of padiem_ai_core.pc_file_op_wire (the EXE cannot import it); a parity test holds the two equal.
A helper that has this module runs level ``FILES_LEVEL`` and says so at every take.
"""
from __future__ import annotations

import base64
import copy
import hashlib
import re
from typing import Any

OP_LIST = "list"
OP_READ_CHUNK = "read_chunk"
OP_LIST_NAMED = "list_named"
OP_LIST_DEEP = "list_deep"
OP_READ_LINES = "read_lines"
OP_WALK = "walk"
OP_SEARCH_PAGE = "search_page"
#: Level 6: the two paged searches looking inside files, and the file panel's own search by name.
OP_WALK_CONTENT, OP_SEARCH_CONTENT = "walk_content", "search_content"
OP_FIND_NAMES = "find_names"
WALK_OPS = (OP_WALK, OP_WALK_CONTENT)
SEARCH_OPS = (OP_SEARCH_PAGE, OP_SEARCH_CONTENT)
OP_WRITE, OP_EDIT, OP_MKDIR = "write", "edit", "mkdir"
WRITE_OPS = (OP_WRITE, OP_EDIT, OP_MKDIR)
#: Level 7: a write whose bytes do not fit the answer that hands a job over. The helper is given the
#: operation alone and asks for the bytes piece by piece; everything else about it is ``write``.
OP_WRITE_LARGE = "write_large"
#: Level 8: the same for a find-and-replace; its two texts are asked for as one run of bytes, old then new.
OP_EDIT_LARGE = "edit_large"
LARGE_FORMS = {OP_WRITE: OP_WRITE_LARGE, OP_EDIT: OP_EDIT_LARGE}
LARGE_OPS = tuple(LARGE_FORMS.values())
OP_MOVE, OP_DELETE = "move", "delete"
OP_ATTACH_CHUNK, OP_ATTACH_COMMIT = "attachment_chunk", "attachment_commit"
MOVE_OPS = (OP_MOVE, OP_DELETE, OP_ATTACH_CHUNK, OP_ATTACH_COMMIT)
CHANGE_OPS = WRITE_OPS + MOVE_OPS + LARGE_OPS
#: One whole file as it is on the disk (level 5). It has no command text and so no header: the queue
#: says it from the staged read's own row.
OP_READ_FILE = "read_file"
#: Level 1 is the first slice (list, read_chunk); level 2 adds the other reads, level 3 the
#: writes, edits and new folders, level 4 the moves, deletes and chat attachments, level 5 a whole
#: file, level 6 the searches inside files and the file panel's search by name, level 7 a large write,
#: level 8 a large edit.
FILES_LEVEL = 8
#: Copies of the server's limits (see the module text); they bound what an operation may ask.
LIST_PAGE_ROWS_MAX = 2000  # tier-limit-keep: 3 받는 쪽 한계 - 서버 목록 명령의 쪽 크기와 같은 값
READ_LENGTH_MAX = 1_000_000  # tier-limit-keep: 3 받는 쪽 한계 - 서버 읽기 명령의 범위 크기와 같은 값
OFFSET_MAX = 1 << 40  # tier-limit-keep: 3 받는 쪽 한계 - 서버 읽기 명령의 위치 상한과 같은 값
PATH_CHARS_MAX = 2048  # tier-limit-keep: 1 security: 서버 경로 검사와 같은 길이 상한
ROOT_CHARS_MAX = 32000  # tier-limit-keep: 1 security: 서버 읽기 명령의 승인 폴더 길이 상한과 같은 값
LINE_COUNT_MAX = 1000  # tier-limit-keep: 3 받는 쪽 한계 - 서버 줄 읽기 명령의 줄 수와 같은 값
DEEP_ROWS_MAX = 2000  # tier-limit-keep: 3 받는 쪽 한계 - 깊은 목록 한 번의 줄 수(목록 쪽 크기와 같은 값)
WALK_PAGE_ROWS_MAX = 50  # tier-limit-keep: 3 받는 쪽 한계 - 서버 검색 한 쪽의 줄 수와 같은 값
WALK_ROOTS_MAX = 64  # tier-limit-keep: 1 security: 머리말 하나가 부를 수 있는 폴더 수(넘으면 옛 길)
QUERY_CHARS_MAX = 200  # tier-limit-keep: 3 받는 쪽 한계 - 서버 검색어 길이와 같은 값
LABEL_CHARS_MAX = 120  # tier-limit-keep: 3 받는 쪽 한계 - 서버 폴더 이름표 길이와 같은 값
COUNT_MAX = 1 << 40  # tier-limit-keep: 3 받는 쪽 한계 - 숫자 칸의 형식 상한(위치 상한과 같은 값)

#: Every change: where it lands, and which day's backup folder keeps the original (level 3).
_WRITE_KEYS = frozenset({"v", "op", "root", "relative", "backup_day", "backup_keep_days"})
_KEYS = {
    OP_LIST: frozenset({"v", "op", "root", "relative", "offset", "page_size"}),
    OP_READ_CHUNK: frozenset({"v", "op", "root", "relative", "offset", "length"}),
    OP_LIST_NAMED: frozenset({"v", "op", "root", "relative", "offset", "page_size", "term"}),
    OP_LIST_DEEP: frozenset({"v", "op", "root", "relative", "depth", "max_rows"}),
    OP_READ_LINES: frozenset({"v", "op", "root", "relative", "start_line", "line_count"}),
    OP_WALK: frozenset({"v", "op", "roots", "mode", "query", "depth", "page_size", "cursor", "cancel",
                        "binding", "slice_ms", "max_results", "total_scan_cap", "session_ms"}),
    OP_SEARCH_PAGE: frozenset({"v", "op", "root", "relative", "query", "page_size", "cursor", "cancel",
                               "binding", "page_scan_cap", "total_scan_cap", "max_results", "page_ms",
                               "session_ms"}),
    OP_READ_FILE: frozenset({"v", "op", "root", "relative", "max_bytes"}),
    OP_WRITE: _WRITE_KEYS | {"append", "create_parents", "bytes", "sha256"},
    OP_EDIT: _WRITE_KEYS | {"replace_all", "preview_bytes", "old_bytes", "old_sha256", "new_bytes", "new_sha256"},
    OP_MKDIR: _WRITE_KEYS,
    OP_MOVE: _WRITE_KEYS | {"destination"},
    OP_DELETE: _WRITE_KEYS,
    # One piece of a chat attachment, and the step that swaps the whole transfer in.
    OP_ATTACH_CHUNK: _WRITE_KEYS | {"token", "offset", "bytes", "sha256"},
    OP_ATTACH_COMMIT: _WRITE_KEYS | {"token", "bytes", "sha256"},
}
_KEYS[OP_WRITE_LARGE] = _KEYS[OP_WRITE]
_KEYS[OP_EDIT_LARGE] = _KEYS[OP_EDIT]
_KEYS[OP_WALK_CONTENT] = _KEYS[OP_WALK] | {"content_max_bytes"}
_KEYS[OP_SEARCH_CONTENT] = _KEYS[OP_SEARCH_PAGE] | {"content_max_bytes"}
_KEYS[OP_FIND_NAMES] = frozenset({"v", "op", "roots", "term", "deep"})
_DRIVE = re.compile(r"[A-Za-z]:")
_SEGMENT_BAD = re.compile(r'[<>:"|?*\x00-\x1f\x7f\\]')
_BINDING = re.compile(r"[0-9a-f]{64}")
_TOKEN = re.compile(r"[0-9a-f]{16}")
_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
#: Names Windows opens as a device whatever folder they are written in.
_DEVICE_NAME = re.compile(r"(?:con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³]) *(?:\..*)?", re.IGNORECASE)
_CURSOR = re.compile(r"(?:walk_)?[0-9a-f]{32}")


def _plain(value: Any, *, limit: int) -> bool:
    return (isinstance(value, str) and len(value) <= limit
            and not any(ord(ch) < 32 or ord(ch) == 127 for ch in value))


def _segment_ok(segment: str) -> bool:
    return (bool(segment) and segment not in (".", "..") and segment == segment.rstrip(". ")
            and _SEGMENT_BAD.search(segment) is None)


def _valid_root(value: Any) -> bool:
    if not _plain(value, limit=ROOT_CHARS_MAX) or _DRIVE.match(value) is None:
        return False
    rest = value[2:].replace("\\", "/")
    return rest == "" or (rest.startswith("/") and all(_segment_ok(p) for p in rest[1:].split("/")))


def _valid_relative(value: Any, *, allow_empty: bool) -> bool:
    if not _plain(value, limit=PATH_CHARS_MAX):
        return False
    return allow_empty if value == "" else all(_segment_ok(part) for part in value.split("/"))


def _int(value: Any, low: int, high: int) -> bool:
    return type(value) is int and low <= value <= high


def _maybe(value: Any) -> bool:
    return value is None or _int(value, 1, COUNT_MAX)


def helper_cursor(cursor: Any, binding: Any) -> bool:
    """Whether this page cursor was given out by a helper for exactly this search.

    A helper's cursor holds its own position (helper_file_walk writes it): the marker sits where an
    id the PowerShell command makes always holds the digit 4, and the last digits are the search's
    binding. The command's own cursors live in files only that command's account can read, so a
    cursor always goes back to the lane it came from.
    """
    if (not isinstance(cursor, str) or _CURSOR.fullmatch(cursor) is None
            or not isinstance(binding, str) or _BINDING.fullmatch(binding) is None):
        return False
    digits = cursor[-32:]
    return digits[12] == "f" and digits.endswith(binding[:5])  # tier-limit-keep: 3 표식의 칸 자리(형식)


def _page_ok(value: dict[str, Any], prefix: str) -> bool:
    """The fields the two paged searches share."""
    cursor, binding, cancel = value["cursor"], value["binding"], value["cancel"]
    if (not isinstance(binding, str) or _BINDING.fullmatch(binding) is None or type(cancel) is not bool
            or not _int(value["page_size"], 1, WALK_PAGE_ROWS_MAX)
            or not all(_maybe(value[key]) for key in ("max_results", "total_scan_cap", "session_ms"))):
        return False
    if cursor is None:
        return not cancel
    return (helper_cursor(cursor, binding) and cursor.startswith("walk_") == bool(prefix))


def _query_ok(value: Any) -> bool:
    return _plain(value, limit=QUERY_CHARS_MAX) and value != "" and value == value.strip()


def _find_ok(value: dict[str, Any]) -> bool:
    """A name to look for in one level of some folders, or everywhere below one."""
    roots = value["roots"]
    return (isinstance(roots, list) and _int(len(roots), 1, WALK_ROOTS_MAX)
            and all(isinstance(entry, dict) and set(entry) == {"root", "relative"} and _valid_root(entry["root"])
                    and _valid_relative(entry["relative"], allow_empty=True) for entry in roots)
            and type(value["deep"]) is bool and _plain(value["term"], limit=PATH_CHARS_MAX) and value["term"] != "")


def _walk_ok(value: dict[str, Any]) -> bool:
    if value["op"] == OP_WALK_CONTENT and not _maybe(value["content_max_bytes"]):
        return False
    roots = value["roots"]
    if not isinstance(roots, list) or not 1 <= len(roots) <= WALK_ROOTS_MAX:  # tier-limit-keep: 1 security: 폴더 수 상한 검사
        return False
    for entry in roots:
        if (not isinstance(entry, dict) or set(entry) != {"label", "root", "relative"}
                or not _plain(entry["label"], limit=LABEL_CHARS_MAX) or not _valid_root(entry["root"])
                or not _valid_relative(entry["relative"], allow_empty=True)):
            return False
    if value["mode"] == "list" and value["op"] == OP_WALK:
        shape = value["query"] == "" and _int(value["depth"], 2, COUNT_MAX) and len(roots) == 1
    else:
        looked_at = "name" if value["op"] == OP_WALK else "content"
        shape = value["mode"] == looked_at and _query_ok(value["query"]) and value["depth"] == 1
    return (shape and type(value["depth"]) is int and _int(value["slice_ms"], 1, COUNT_MAX)
            and _page_ok(value, "walk_"))


def _shape_ok(op: str, value: dict[str, Any]) -> bool:
    """The fields of one operation other than its folder and path."""
    if op == OP_LIST_DEEP:
        return _int(value["depth"], 2, COUNT_MAX) and _int(value["max_rows"], 1, DEEP_ROWS_MAX)
    if op == OP_READ_FILE:
        return _int(value["max_bytes"], 1, OFFSET_MAX)
    if op == OP_READ_LINES:
        return _int(value["start_line"], 1, OFFSET_MAX) and _int(value["line_count"], 1, LINE_COUNT_MAX)
    if op in SEARCH_OPS:
        return (_maybe(value.get("content_max_bytes")) and _query_ok(value["query"])
                and _maybe(value["page_scan_cap"]) and _maybe(value["page_ms"]) and _page_ok(value, ""))
    if not _int(value["offset"], 0, OFFSET_MAX):
        return False
    if op == OP_READ_CHUNK:
        return _int(value["length"], 1, READ_LENGTH_MAX)
    if op == OP_LIST_NAMED and (not _plain(value["term"], limit=PATH_CHARS_MAX) or value["term"] == ""):
        return False
    return _int(value["page_size"], 1, LIST_PAGE_ROWS_MAX)


def _names_no_device(relative: str) -> bool:
    return not any(_DEVICE_NAME.fullmatch(part) for part in relative.split("/"))


def _sized(value: dict[str, Any], name: str, most: int) -> bool:
    digest = value[name + "sha256"]
    return (_int(value[name + "bytes"], 0, most) and isinstance(digest, str)
            and _BINDING.fullmatch(digest) is not None)


def _write_ok(op: str, value: dict[str, Any]) -> bool:
    """The fields of one change other than its folder and path (levels 3 and 4)."""
    if (not isinstance(value["backup_day"], str) or _DAY.fullmatch(value["backup_day"]) is None
            or not _int(value["backup_keep_days"], 1, COUNT_MAX)
            or not _names_no_device(value["relative"])):
        return False
    if op in (OP_MKDIR, OP_DELETE):
        return True
    if op == OP_MOVE:
        destination = value["destination"]
        return _valid_relative(destination, allow_empty=False) and _names_no_device(destination)
    if op in (OP_ATTACH_CHUNK, OP_ATTACH_COMMIT):
        # A piece is bounded like any payload; the whole transfer only like any place in a file.
        whole = op == OP_ATTACH_COMMIT
        return (isinstance(value["token"], str) and _TOKEN.fullmatch(value["token"]) is not None
                and _sized(value, "", OFFSET_MAX if whole else READ_LENGTH_MAX)
                and (whole or _int(value["offset"], 0, OFFSET_MAX)))
    whole = op in (OP_WRITE, OP_WRITE_LARGE)
    if not all(_sized(value, name, OFFSET_MAX if op in LARGE_OPS else READ_LENGTH_MAX)
               for name in (("",) if whole else ("old_", "new_"))):
        return False
    if op in (OP_EDIT, OP_EDIT_LARGE):
        return (type(value["replace_all"]) is bool and _int(value["preview_bytes"], 1, COUNT_MAX)
                and value["old_bytes"] > 0
                and (op == OP_EDIT_LARGE or value["old_bytes"] + value["new_bytes"] <= READ_LENGTH_MAX))
    return type(value["append"]) is bool and type(value["create_parents"]) is bool


_WHOLE, _TEXTS = {"content": ""}, {"old": "old_", "new": "new_"}
#: The bytes each change carries, in the order a large one is asked for them, and its fields' prefix.
_PAYLOADS = {OP_WRITE: _WHOLE, OP_WRITE_LARGE: _WHOLE, OP_ATTACH_CHUNK: _WHOLE, OP_EDIT: _TEXTS, OP_EDIT_LARGE: _TEXTS}


def payload_sizes(op: dict[str, Any]) -> dict[str, int]:
    """How many bytes each payload of this (checked) change has, in the order they are asked for."""
    return {name: op[field + "bytes"] for name, field in _PAYLOADS.get(op["op"], {}).items()}


def checked_file_data(op: dict[str, Any], data: Any) -> dict[str, bytes] | None:
    """The bytes one (checked) change carries, only when they are exactly the ones it names."""
    names = _PAYLOADS.get(op["op"], {})
    if not isinstance(data, dict) or set(data) != set(names):
        return None
    raw: dict[str, bytes] = {}
    for name, field in names.items():
        try:
            raw[name] = base64.b64decode(data[name], validate=True)
        except (TypeError, ValueError):
            return None
        if (len(raw[name]) != op[field + "bytes"]
                or hashlib.sha256(raw[name]).hexdigest() != op[field + "sha256"]):
            return None
    return raw


def checked_op(value: Any) -> dict[str, Any] | None:
    """A copy of one well-formed operation, or None."""
    if not isinstance(value, dict) or type(value.get("v")) is not int or value["v"] != 1:
        return None
    op = value.get("op")
    keys = _KEYS.get(op) if isinstance(op, str) else None
    if keys is None or set(value) != keys:
        return None
    if op == OP_FIND_NAMES:
        return copy.deepcopy(value) if _find_ok(value) else None
    if op in WALK_OPS:
        return copy.deepcopy(value) if _walk_ok(value) else None
    if not _valid_root(value["root"]) or not _valid_relative(
            value["relative"], allow_empty=op not in (OP_READ_CHUNK, OP_READ_LINES, OP_READ_FILE, *CHANGE_OPS)):
        return None
    return dict(value) if (_write_ok if op in CHANGE_OPS else _shape_ok)(op, value) else None

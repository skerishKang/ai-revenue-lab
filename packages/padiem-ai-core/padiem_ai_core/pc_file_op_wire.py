"""The file-operation header a staged PC file command may carry (#9124, file lane, three slices).

The file lane still runs as the PowerShell command the server builds. Behind the switch that
command also carries one block comment at its very start that says, in the helper's own terms,
what the command asks for::

    <#padiem-file-op:v1:BASE64URL(JSON)#>$ErrorActionPreference=...

So one byte string has two readers and the server is the only author of both. The executor runs
the whole text exactly as today (PowerShell reads the header as a comment). The queue reads the
header and, only when a helper that says it runs file reads is there, hands the command to that
helper, which does what the header says in its own user session and runs nothing else. Anything
the queue does not hand over is run by the executor, byte for byte as before.

* Off unless MESH_QUEUE_PC_HELPER_FILES=on. Off, no command text changes by one character.
* Reads only. Level 1: one page of one folder (``list``) and one byte range of one text file
  (``read_chunk``). Level 2: one page of the names in a folder that hold a fragment (``list_named``),
  one bounded deep listing (``list_deep``), a range of whole lines (``read_lines``) and one page of a
  listing or name search below folders (``walk`` and ``search_page``, the two shapes the server's
  own commands have).
* Changes (level 3) have a switch of their own, MESH_QUEUE_PC_HELPER_FILE_WRITES: a whole-file write
  or append (``write``), a find-and-replace (``edit``) and a new folder (``mkdir``). Their header
  names the size and SHA-256 of the bytes, never the bytes: those stay in the command, and whoever
  acts on the header checks them against it (`checked_file_data`). Level 4, under the same switch,
  adds a move, a delete, and the two steps of a chat attachment (one piece, and the final swap).
* A helper says which level it runs. A reader that does not know an operation reads no header at
  all, so an older queue leaves the command to the executor.
* The header is exactly what `file_op_header` builds: the checked values written as compact
  sorted JSON in URL-safe base64. A text that is not that byte for byte is not a header.
* `root` is one approved folder exactly as the account's link stores it (a local drive path);
  `relative` is the path below it, with no empty, dot or dot-dot segment, no drive or stream
  colon, no wildcard and no segment that Windows would trim to another name.
"""
from __future__ import annotations

import base64
import copy
import hashlib
import json
import re
from typing import Any

SWITCH_ENV = "MESH_QUEUE_PC_HELPER_FILES"
WRITE_SWITCH_ENV = "MESH_QUEUE_PC_HELPER_FILE_WRITES"
HEADER_OPEN = "<#padiem-file-op:v1:"
HEADER_CLOSE = "#>"
OP_LIST = "list"
OP_READ_CHUNK = "read_chunk"
OP_LIST_NAMED = "list_named"
OP_LIST_DEEP = "list_deep"
OP_READ_LINES = "read_lines"
OP_WALK = "walk"
OP_SEARCH_PAGE = "search_page"
FILE_OPS = (OP_LIST, OP_READ_CHUNK, OP_LIST_NAMED, OP_LIST_DEEP, OP_READ_LINES, OP_WALK, OP_SEARCH_PAGE)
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
#: One part of a PDF, Excel, Word or HWPX file. Only the server knows this one: the queue asks the helper
#: for the whole file instead (`helper_file_op`), and the server's own parser reads the part from it.
OP_READ_DOCUMENT = "read_document"
DOCUMENT_EXTENSIONS = (".pdf", ".xlsx", ".docx", ".hwpx")
#: How the executor names the bytes of such a file when it hands them to the result route.
DOCUMENT_SOURCE_MEDIA = "application/x-padiem-document-source"
#: What a helper must say it runs before it is given an operation (1 is the first slice).
LEVEL_FIRST, LEVEL_SEARCH, LEVEL_WRITE, LEVEL_MOVE, LEVEL_FILE, LEVEL_CONTENT, LEVEL_LARGE, LEVEL_LARGE_EDIT = 1, 2, 3, 4, 5, 6, 7, 8

#: Copies of the server's own command limits, held equal by a parity test: a listing page is
#: 1..2000 rows (oracle_mesh_pc_read), a range read is 1..1,000,000 bytes from an offset below
#: 1 TiB (claw_pc_read_command). They bound what the header may ask; they grant nothing.
LIST_PAGE_ROWS_MAX = 2000  # tier-limit-keep: 3 받는 쪽 한계 - 서버 목록 명령의 쪽 크기와 같은 값
READ_LENGTH_MAX = 1_000_000  # tier-limit-keep: 3 받는 쪽 한계 - 서버 읽기 명령의 범위 크기와 같은 값
OFFSET_MAX = 1 << 40  # tier-limit-keep: 3 받는 쪽 한계 - 서버 읽기 명령의 위치 상한과 같은 값
PATH_CHARS_MAX = 2048  # tier-limit-keep: 1 security: 서버 경로 검사(oracle_mesh_pc_paths)와 같은 길이 상한
ROOT_CHARS_MAX = 32000  # tier-limit-keep: 1 security: 서버 읽기 명령의 승인 폴더 길이 상한과 같은 값
LINE_COUNT_MAX = 1000  # tier-limit-keep: 3 받는 쪽 한계 - 서버 줄 읽기 명령의 줄 수와 같은 값
DEEP_ROWS_MAX = 2000  # tier-limit-keep: 3 받는 쪽 한계 - 깊은 목록 한 번의 줄 수(목록 쪽 크기와 같은 값)
WALK_PAGE_ROWS_MAX = 50  # tier-limit-keep: 3 받는 쪽 한계 - 서버 검색 한 쪽의 줄 수와 같은 값
WALK_ROOTS_MAX = 64  # tier-limit-keep: 1 security: 머리말 하나가 부를 수 있는 폴더 수(넘으면 옛 길)
QUERY_CHARS_MAX = 200  # tier-limit-keep: 3 받는 쪽 한계 - 서버 검색어 길이와 같은 값
LABEL_CHARS_MAX = 120  # tier-limit-keep: 3 받는 쪽 한계 - 서버 폴더 이름표 길이와 같은 값
COUNT_MAX = 1 << 40  # tier-limit-keep: 3 받는 쪽 한계 - 숫자 칸의 형식 상한(위치 상한과 같은 값)
TOKEN_CHARS_MAX = 100_000  # tier-limit-keep: 1 security: 머리말 한 덩어리의 글자 수 상한(공격 입력 제한)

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
#: Everything a header may say: what a helper runs, and the one the queue turns into a file read.
_HEADER_KEYS = {**_KEYS, OP_READ_DOCUMENT: frozenset({"v", "op", "root", "relative", "max_bytes", "select"})}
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
    # Windows trims trailing dots and spaces, so "..", ".. " and "..." all name something else.
    return (bool(segment) and segment not in (".", "..") and segment == segment.rstrip(". ")
            and _SEGMENT_BAD.search(segment) is None)


def valid_root(value: Any) -> bool:
    """A local drive path (``D:`` or ``D:/a/b``), as stored; never a share, device or relative path."""
    if not _plain(value, limit=ROOT_CHARS_MAX) or _DRIVE.match(value) is None:
        return False
    rest = value[2:].replace("\\", "/")
    if rest == "":
        return True
    return rest.startswith("/") and all(_segment_ok(part) for part in rest[1:].split("/"))


def valid_relative(value: Any, *, allow_empty: bool) -> bool:
    if not _plain(value, limit=PATH_CHARS_MAX):
        return False
    if value == "":
        return allow_empty
    return all(_segment_ok(part) for part in value.split("/"))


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
            and all(isinstance(entry, dict) and set(entry) == {"root", "relative"} and valid_root(entry["root"])
                    and valid_relative(entry["relative"], allow_empty=True) for entry in roots)
            and type(value["deep"]) is bool and _plain(value["term"], limit=PATH_CHARS_MAX) and value["term"] != "")


def _walk_ok(value: dict[str, Any]) -> bool:
    if value["op"] == OP_WALK_CONTENT and not _maybe(value["content_max_bytes"]):
        return False
    roots = value["roots"]
    if not isinstance(roots, list) or not 1 <= len(roots) <= WALK_ROOTS_MAX:  # tier-limit-keep: 1 security: 폴더 수 상한 검사
        return False
    for entry in roots:
        if (not isinstance(entry, dict) or set(entry) != {"label", "root", "relative"}
                or not _plain(entry["label"], limit=LABEL_CHARS_MAX) or not valid_root(entry["root"])
                or not valid_relative(entry["relative"], allow_empty=True)):
            return False
    if value["mode"] == "list" and value["op"] == OP_WALK:
        shape = value["query"] == "" and _int(value["depth"], 2, COUNT_MAX) and len(roots) == 1
    else:
        looked_at = "name" if value["op"] == OP_WALK else "content"
        shape = value["mode"] == looked_at and _query_ok(value["query"]) and value["depth"] == 1
    return (shape and type(value["depth"]) is int and _int(value["slice_ms"], 1, COUNT_MAX)
            and _page_ok(value, "walk_"))


def _document_ok(value: dict[str, Any]) -> bool:
    """Which part of a document is asked for: characters, PDF pages, Excel cells, or the sheet names."""
    select, name = value["select"], value["relative"].lower()
    if not isinstance(select, dict) or not _maybe(value["max_bytes"]) or not name.endswith(DOCUMENT_EXTENSIONS):
        return False
    keys = set(select)
    if select.get("mode") == "extract":
        return (keys == {"mode", "offset", "length"} and _int(select["offset"], 0, OFFSET_MAX)
                and _int(select["length"], 1, READ_LENGTH_MAX))
    if select.get("mode") == "sheets":
        return keys == {"mode"} and name.endswith(".xlsx")
    if select.get("mode") != "select" or select.get("unbounded", True) is not True:
        return False
    keys.discard("unbounded")
    if keys == {"mode", "page", "page_count"}:
        return (name.endswith(".pdf") and _int(select["page"], 1, OFFSET_MAX)
                and _int(select["page_count"], 1, COUNT_MAX))
    return (keys == {"mode", "sheet", "range"} and name.endswith(".xlsx")
            and all(_plain(select[key], limit=PATH_CHARS_MAX) and select[key] != "" for key in ("sheet", "range")))


def _shape_ok(op: str, value: dict[str, Any]) -> bool:
    """The fields of one operation other than its folder and path."""
    if op == OP_READ_DOCUMENT:
        return _document_ok(value)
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
        return valid_relative(destination, allow_empty=False) and _names_no_device(destination)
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


def checked_file_op(value: Any) -> dict[str, Any] | None:
    """A copy of one well-formed file operation, or None."""
    if not isinstance(value, dict) or type(value.get("v")) is not int or value["v"] != 1:
        return None
    op = value.get("op")
    keys = _HEADER_KEYS.get(op) if isinstance(op, str) else None
    if keys is None or set(value) != keys:
        return None
    if op == OP_FIND_NAMES:
        return copy.deepcopy(value) if _find_ok(value) else None
    if op in WALK_OPS:
        return copy.deepcopy(value) if _walk_ok(value) else None
    if not valid_root(value["root"]) or not valid_relative(
            value["relative"], allow_empty=op not in (
                OP_READ_CHUNK, OP_READ_LINES, OP_READ_FILE, OP_READ_DOCUMENT, *CHANGE_OPS)):
        return None
    return copy.deepcopy(value) if (_write_ok if op in CHANGE_OPS else _shape_ok)(op, value) else None


def op_level(op: dict[str, Any]) -> int:
    """What a helper must say it runs before it is given this (checked) operation."""
    if op["op"] == OP_WRITE_LARGE:
        return LEVEL_LARGE
    if op["op"] == OP_EDIT_LARGE:
        return LEVEL_LARGE_EDIT
    if op["op"] in CHANGE_OPS:
        return LEVEL_WRITE if op["op"] in WRITE_OPS else LEVEL_MOVE
    if op["op"] in (OP_READ_FILE, OP_READ_DOCUMENT):
        return LEVEL_FILE
    if op["op"] in (OP_WALK_CONTENT, OP_SEARCH_CONTENT, OP_FIND_NAMES):
        return LEVEL_CONTENT
    return LEVEL_FIRST if op["op"] in (OP_LIST, OP_READ_CHUNK) else LEVEL_SEARCH


def files_level_under(said: int, *, reads: bool, writes: bool) -> int:
    """The level of file work a helper's word counts for under one host's two switches.

    Levels 5 and 6 are reads and levels 7 and 8 are changes, each by its own switch. A level only says what the
    helper can do; which kind of work is handed over at all is asked of the switches again each time.
    """
    if writes and said >= LEVEL_LARGE:
        return min(said, LEVEL_LARGE_EDIT)
    if reads and said >= LEVEL_FILE:
        return min(said, LEVEL_CONTENT)
    if writes and said >= LEVEL_WRITE:
        return min(said, LEVEL_MOVE)
    return min(said, LEVEL_SEARCH) if reads else 0


def helper_file_op(op: dict[str, Any], *, most_bytes: int) -> dict[str, Any]:
    """What the helper itself is asked to do for this (checked) operation.

    ``most_bytes`` is what one helper job may report; it bounds a document nobody else bounds.
    """
    if op["op"] != OP_READ_DOCUMENT:
        return op
    asked = op["max_bytes"]
    return {"v": op["v"], "op": OP_READ_FILE, "root": op["root"], "relative": op["relative"],
            "max_bytes": most_bytes if asked is None else min(asked, most_bytes)}


def is_change(op: dict[str, Any]) -> bool:
    """Whether this (checked) operation changes the PC: such a row is a write, made at most once."""
    return op["op"] in CHANGE_OPS


def op_roots(op: dict[str, Any]) -> list[str]:
    """Every approved folder this (checked) operation works below."""
    return [entry["root"] for entry in op["roots"]] if "roots" in op else [op["root"]]


def op_job(op: dict[str, Any]) -> str:
    """The word the file lane's own job record uses for this (checked) operation."""
    if op["op"] in CHANGE_OPS:
        if op["op"] == OP_EDIT_LARGE:
            return "edit"
        return "write" if op["op"] in (OP_WRITE_LARGE, OP_ATTACH_CHUNK, OP_ATTACH_COMMIT) else op["op"]
    if op["op"] == OP_READ_FILE:
        return "read"
    if op["op"] in (OP_READ_CHUNK, OP_READ_LINES, OP_READ_DOCUMENT):
        return "read_chunk"
    searching = op["op"] in (*SEARCH_OPS, OP_FIND_NAMES) or (op["op"] in WALK_OPS and op["mode"] != "list")
    return "search" if searching else "list"


def _token(op: dict[str, Any]) -> str:
    text = json.dumps(op, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii")


def file_op_header(op: dict[str, Any]) -> str:
    """The header text for one checked operation; ValueError for anything else."""
    checked = checked_file_op(op)
    if checked is None:
        raise ValueError("a file operation header needs a checked operation")
    return HEADER_OPEN + _token(checked) + HEADER_CLOSE


def decode_file_op(command_text: Any) -> dict[str, Any] | None:
    """The operation a command text starts with, only when it is exactly what the server builds."""
    if not isinstance(command_text, str) or not command_text.startswith(HEADER_OPEN):
        return None
    end = command_text.find(HEADER_CLOSE, len(HEADER_OPEN), len(HEADER_OPEN) + TOKEN_CHARS_MAX + 1)
    if end < 0:
        return None
    token = command_text[len(HEADER_OPEN):end]
    try:
        value = json.loads(base64.urlsafe_b64decode(token.encode("ascii")).decode("utf-8"))
    except ValueError:
        return None
    checked = checked_file_op(value)
    return checked if checked is not None and _token(checked) == token else None


_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


def root_key(root: str) -> str:
    """The comparison spelling of an approved folder: slashes forward, no trailing slash, ASCII lower case.

    ASCII only, because the queue compares it with SQLite's own lower(); a name that differs only
    in a non-ASCII case simply fails to match, and a command that does not match is never handed over.
    """
    return root.replace("\\", "/").rstrip("/").translate(_ASCII_LOWER)


__all__ = [
    "DOCUMENT_EXTENSIONS", "DOCUMENT_SOURCE_MEDIA", "FILE_OPS", "OP_READ_DOCUMENT", "files_level_under", "helper_file_op", "HEADER_CLOSE", "HEADER_OPEN", "LEVEL_FIRST", "LEVEL_SEARCH", "LEVEL_WRITE",
    "LIST_PAGE_ROWS_MAX", "OFFSET_MAX", "OP_EDIT", "OP_MKDIR", "OP_WRITE", "WRITE_OPS",
    "WRITE_SWITCH_ENV", "checked_file_data", "CHANGE_OPS", "LEVEL_CONTENT", "LEVEL_FILE", "LEVEL_LARGE", "LEVEL_LARGE_EDIT", "OP_WRITE_LARGE",
    "LARGE_FORMS", "LARGE_OPS", "OP_EDIT_LARGE", "payload_sizes", "LEVEL_MOVE", "OP_FIND_NAMES",
    "OP_SEARCH_CONTENT", "OP_WALK_CONTENT", "OP_READ_FILE", "MOVE_OPS", "OP_ATTACH_CHUNK",
    "OP_ATTACH_COMMIT", "OP_DELETE", "OP_MOVE", "is_change", "OP_LIST", "OP_LIST_DEEP", "OP_LIST_NAMED", "OP_READ_CHUNK", "OP_READ_LINES",
    "OP_SEARCH_PAGE", "OP_WALK", "READ_LENGTH_MAX", "SWITCH_ENV", "checked_file_op", "decode_file_op",
    "file_op_header", "helper_cursor", "op_job", "op_level", "op_roots", "root_key", "valid_relative",
    "valid_root",
]

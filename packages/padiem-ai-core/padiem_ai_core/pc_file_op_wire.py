"""The file-operation header a staged PC read may carry (#9124, file lane, first slice).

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
* Two reads only: one page of one folder (``list``) and one byte range of one text file
  (``read_chunk``). Writes, moves and deletes never carry this header.
* The header is exactly what `file_op_header` builds: the checked values written as compact
  sorted JSON in URL-safe base64. A text that is not that byte for byte is not a header.
* `root` is one approved folder exactly as the account's link stores it (a local drive path);
  `relative` is the path below it, with no empty, dot or dot-dot segment, no drive or stream
  colon, no wildcard and no segment that Windows would trim to another name.
"""
from __future__ import annotations

import base64
import json
import re
from typing import Any

SWITCH_ENV = "MESH_QUEUE_PC_HELPER_FILES"
HEADER_OPEN = "<#padiem-file-op:v1:"
HEADER_CLOSE = "#>"
OP_LIST = "list"
OP_READ_CHUNK = "read_chunk"
FILE_OPS = (OP_LIST, OP_READ_CHUNK)

#: Copies of the server's own command limits, held equal by a parity test: a listing page is
#: 1..2000 rows (oracle_mesh_pc_read), a range read is 1..1,000,000 bytes from an offset below
#: 1 TiB (claw_pc_read_command). They bound what the header may ask; they grant nothing.
LIST_PAGE_ROWS_MAX = 2000  # tier-limit-keep: 3 받는 쪽 한계 - 서버 목록 명령의 쪽 크기와 같은 값
READ_LENGTH_MAX = 1_000_000  # tier-limit-keep: 3 받는 쪽 한계 - 서버 읽기 명령의 범위 크기와 같은 값
OFFSET_MAX = 1 << 40  # tier-limit-keep: 3 받는 쪽 한계 - 서버 읽기 명령의 위치 상한과 같은 값
PATH_CHARS_MAX = 2048  # tier-limit-keep: 1 security: 서버 경로 검사(oracle_mesh_pc_paths)와 같은 길이 상한
ROOT_CHARS_MAX = 32000  # tier-limit-keep: 1 security: 서버 읽기 명령의 승인 폴더 길이 상한과 같은 값
TOKEN_CHARS_MAX = 100_000  # tier-limit-keep: 1 security: 머리말 한 덩어리의 글자 수 상한(공격 입력 제한)

_KEYS = {
    OP_LIST: frozenset({"v", "op", "root", "relative", "offset", "page_size"}),
    OP_READ_CHUNK: frozenset({"v", "op", "root", "relative", "offset", "length"}),
}
_DRIVE = re.compile(r"[A-Za-z]:")
_SEGMENT_BAD = re.compile(r'[<>:"|?*\x00-\x1f\x7f\\]')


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


def checked_file_op(value: Any) -> dict[str, Any] | None:
    """A copy of one well-formed file operation, or None."""
    if not isinstance(value, dict) or type(value.get("v")) is not int or value["v"] != 1:
        return None
    op = value.get("op")
    keys = _KEYS.get(op) if isinstance(op, str) else None
    if keys is None or set(value) != keys:
        return None
    if not valid_root(value["root"]) or not valid_relative(
            value["relative"], allow_empty=op == OP_LIST):
        return None
    if not _int(value["offset"], 0, OFFSET_MAX):
        return None
    size_ok = (_int(value["page_size"], 1, LIST_PAGE_ROWS_MAX) if op == OP_LIST
               else _int(value["length"], 1, READ_LENGTH_MAX))
    return dict(value) if size_ok else None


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
    "FILE_OPS", "HEADER_CLOSE", "HEADER_OPEN", "LIST_PAGE_ROWS_MAX", "OFFSET_MAX", "OP_LIST",
    "OP_READ_CHUNK", "READ_LENGTH_MAX", "SWITCH_ENV", "checked_file_op", "decode_file_op",
    "file_op_header", "root_key", "valid_relative", "valid_root",
]

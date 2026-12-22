"""#9124 files - the helper's own file reads (first slice): one folder page, one text byte range.

A job that carries ``file_op`` is a read the server also built as a PowerShell command. This helper
never runs that command: it does what the operation says with plain file calls, in this user's own
session, and prints the same JSON the command prints, so everything after the print (report, final,
result, the Engine's reading) is the path every other job already takes.

* Only two operations, both reads: ``list`` (one page of one folder) and ``read_chunk`` (one byte
  range of one text file). Anything else, or a job that is not a read-only command, is refused.
* Confined to the approved folder the operation names, checked here again and not trusted from the
  server: a local drive path, a relative path with no empty, dot, dot-dot, colon or wildcard segment,
  no segment Windows would trim to another name, no symbolic link or junction (reparse point) on the
  way from the folder to the target, and a resolved real path that is still inside the folder's own
  real path. The same refusals the PowerShell command answers with, in the same words.
* Never as SYSTEM. This code only reads through the helper's own user token; it also refuses to run
  when the process names the machine account or the system profile.
* Bounded: a read is one range, never the whole file (the file is sought, not slurped), a listing is
  one page. A stop signal or the deadline ends it between steps; nothing is left half written because
  nothing is written.
* The wire rules are a copy of padiem_ai_core.pc_file_op_wire (the EXE cannot import it); a parity
  test holds them equal.
"""
from __future__ import annotations

import base64
import functools
import json
import logging
import os
import re
import stat
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

OP_LIST = "list"
OP_READ_CHUNK = "read_chunk"
#: Copies of the server's limits (see the module text); they bound what an operation may ask.
LIST_PAGE_ROWS_MAX = 2000  # tier-limit-keep: 3 받는 쪽 한계 - 서버 목록 명령의 쪽 크기와 같은 값
READ_LENGTH_MAX = 1_000_000  # tier-limit-keep: 3 받는 쪽 한계 - 서버 읽기 명령의 범위 크기와 같은 값
OFFSET_MAX = 1 << 40  # tier-limit-keep: 3 받는 쪽 한계 - 서버 읽기 명령의 위치 상한과 같은 값
PATH_CHARS_MAX = 2048  # tier-limit-keep: 1 security: 서버 경로 검사와 같은 길이 상한
ROOT_CHARS_MAX = 32000  # tier-limit-keep: 1 security: 서버 읽기 명령의 승인 폴더 길이 상한과 같은 값
FILE_OP_DEADLINE_SECONDS = 60  # tier-limit-keep: 3 받는 쪽 한계 - 도우미 파일 읽기 한 건이 쓸 수 있는 시간
_CHECK_EVERY = 256  # tier-limit-keep: 3 받는 쪽 한계 - 목록 중 중지·시간 확인 간격(항목 수)
_UTF8_BOM = b"\xef\xbb\xbf"
_UTF16_LE_BOM = b"\xff\xfe"
_UTF16_BE_BOM = b"\xfe\xff"
_NORM_IGNORECASE = 1  # Windows string-compare flag: ignore case
_CSTR_EQUAL = 2  # Windows string-compare answer: the two are equal (1 less, 3 greater)
_UTF8_TAIL = 3  # tier-limit-keep: 4 UTF-8 한 글자에서 첫 바이트 뒤에 이어지는 바이트의 최대 수(부호 폭, 옛 명령과 같은 값)

_KEYS = {
    OP_LIST: frozenset({"v", "op", "root", "relative", "offset", "page_size"}),
    OP_READ_CHUNK: frozenset({"v", "op", "root", "relative", "offset", "length"}),
}
_DRIVE = re.compile(r"[A-Za-z]:")
_SEGMENT_BAD = re.compile(r'[<>:"|?*\x00-\x1f\x7f\\]')
LINK_MESSAGE_LIST = "이 위치는 바로가기 폴더를 거쳐서 볼 수 없습니다."
LINK_MESSAGE_READ = "이 위치는 바로가기 폴더를 거쳐서 읽을 수 없습니다."
UTF16_MESSAGE = "UTF-16 파일은 짝수 바이트 위치에서만 나눠 읽습니다."


class FileOpRefused(Exception):
    """A read this helper will not or cannot do. ``code`` is a short word; never a path or content."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


# -- the operation (copy of the server's wire rules) ---------------------------------------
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


def checked_op(value: Any) -> dict[str, Any] | None:
    """A copy of one well-formed operation, or None."""
    if not isinstance(value, dict) or type(value.get("v")) is not int or value["v"] != 1:
        return None
    op = value.get("op")
    keys = _KEYS.get(op) if isinstance(op, str) else None
    if keys is None or set(value) != keys:
        return None
    if not _valid_root(value["root"]) or not _valid_relative(
            value["relative"], allow_empty=op == OP_LIST):
        return None
    if not _int(value["offset"], 0, OFFSET_MAX):
        return None
    ok = (_int(value["page_size"], 1, LIST_PAGE_ROWS_MAX) if op == OP_LIST
          else _int(value["length"], 1, READ_LENGTH_MAX))
    return dict(value) if ok else None


def file_request(job: Any) -> dict[str, Any] | None:
    """The checked operation of a taken job that is a read-only command, else None."""
    if not isinstance(job, dict) or job.get("kind") != "command" or job.get("read_only") is not True:
        return None
    return checked_op(job.get("file_op"))


# -- who is running ---------------------------------------------------------------------------
def running_as_system(env: Mapping[str, str] | None = None) -> bool:
    """True when this process looks like the machine account or the system profile."""
    values = os.environ if env is None else env
    user = str(values.get("USERNAME", "") or "").strip()
    profile = str(values.get("USERPROFILE", "") or "").replace("/", "\\").lower()
    return (user.upper() == "SYSTEM" or user.endswith("$")
            or "\\windows\\system32\\config\\systemprofile" in profile)


# -- paths ----------------------------------------------------------------------------------
def _is_link(path: Path) -> bool:
    status = os.lstat(path)
    return stat.S_ISLNK(status.st_mode) or bool(
        getattr(status, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _spell(root: str) -> str:
    text = root.replace("\\", "/").rstrip("/")
    return text + "/" if len(text) == 2 else text


def _inside(candidate: str, base: str) -> bool:
    a, b = os.path.normcase(os.path.realpath(candidate)), os.path.normcase(os.path.realpath(base))
    return a == b or a.startswith(b.rstrip("\\/") + os.sep)


def _target(op: Mapping[str, Any]) -> tuple[Path, bool]:
    """(target path, whether a link lies between the folder and it). A missing part ends the walk."""
    base = Path(_spell(op["root"]))
    current = base
    for segment in op["relative"].split("/") if op["relative"] else ():
        current = current / segment
        try:
            if _is_link(current):
                return current, True
        except FileNotFoundError:
            break
    return (base / op["relative"]) if op["relative"] else base, False


def _jdump(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _ticks(status: os.stat_result) -> str:
    moment = datetime.fromtimestamp(status.st_mtime_ns // 1_000_000_000, tz=timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%S") + ".%07dZ" % (
        (status.st_mtime_ns % 1_000_000_000) // 100)


# -- list ----------------------------------------------------------------------------------
def _culture_compare() -> Callable[[str, str], int] | None:
    """The user's own string order (case ignored), as Windows PowerShell's Sort-Object has it.

    The server's command sorts with the current culture, which puts symbols before digits and
    ignores a hyphen when it ranks a name; plain code-point order does not, and a page boundary
    must fall in the same place whichever of the two answers a page.
    """
    if sys.platform != "win32":
        return None
    import ctypes

    compare = ctypes.windll.kernel32.CompareStringEx
    compare.argtypes = [ctypes.c_wchar_p, ctypes.c_ulong, ctypes.c_wchar_p, ctypes.c_int,
                        ctypes.c_wchar_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
    compare.restype = ctypes.c_int

    def order(first: str, second: str) -> int:
        answer = compare(None, _NORM_IGNORECASE, first, -1, second, -1, None, None, 0)
        if answer == 0:
            raise OSError("the system could not compare two names")
        return answer - _CSTR_EQUAL

    return order


_CULTURE_ORDER = _culture_compare()
_CULTURE_KEY = functools.cmp_to_key(_CULTURE_ORDER) if _CULTURE_ORDER is not None else None


def _name_key(entry: Mapping[str, Any]) -> tuple[bool, Any, str]:
    # Folders first, then the name in the user's own order, like the server's own command.
    name = entry["Name"]
    return (not entry["PSIsContainer"], _CULTURE_KEY(name) if _CULTURE_KEY else name.casefold(), name)


def _row(name: str, status: os.stat_result) -> dict[str, Any]:
    attributes = getattr(status, "st_file_attributes", None)
    container = (bool(attributes & stat.FILE_ATTRIBUTE_DIRECTORY) if attributes is not None
                 else stat.S_ISDIR(status.st_mode))
    return {"Name": name, "Length": None if container else status.st_size,
            "Modified": _ticks(status), "PSIsContainer": container}


def _entry(found: os.DirEntry) -> dict[str, Any]:
    # The folder's own listing record, as Get-ChildItem reads it: no entry is opened or followed,
    # so a folder this user may not open, a broken junction or a file in use is listed like the
    # server's command lists it (on Windows this record is the enumeration's, never a new call).
    return _row(found.name, found.stat(follow_symlinks=False))


def _list(op: Mapping[str, Any], *, tick: Callable[[], None]) -> bytes:
    target, linked = _target(op)
    if linked:
        return _jdump({"error": LINK_MESSAGE_LIST})
    if not os.path.lexists(target):
        return _jdump({"error": "path_not_found"})
    if not _inside(str(target), _spell(op["root"])):
        return _jdump({"error": LINK_MESSAGE_LIST})
    # Judged from the folder's own record, like Get-Item: a folder this user may not open is still a
    # folder (and its listing below is then refused as access_denied), never read as a file.
    itself = _row(target.name, os.stat(target))
    target_is_file = not itself["PSIsContainer"]
    entries: list[dict[str, Any]] = []
    if target_is_file:
        entries.append(itself)
    else:
        with os.scandir(target) as scan:
            for count, found in enumerate(scan):
                if count % _CHECK_EVERY == 0:
                    tick()
                try:
                    entries.append(_entry(found))
                except FileNotFoundError:  # gone between the listing and its record (not on Windows)
                    continue
    entries.sort(key=_name_key)
    offset, size = op["offset"], op["page_size"]
    page = entries[offset:offset + size]
    return _jdump({"offset": offset, "total": len(entries),
                   "has_more": len(page) + offset < len(entries),
                   "target_is_file": target_is_file, "items": page})


# -- read_chunk ------------------------------------------------------------------------------
def _fail(error: str, **more: Any) -> bytes:
    return _jdump({"ok": False, "error": error, **more})


def _ok(size: int, offset: int, length: int, next_offset: int, eof: bool, text: str,
        encoding: str | None = None) -> bytes:
    body: dict[str, Any] = {"ok": True, "unit": "bytes"}
    if encoding is not None:
        body["encoding"] = encoding
    body.update(size_bytes=size, offset=offset, length_bytes=length, next_offset=next_offset,
                eof=eof, text=text)
    return _jdump(body)


def _utf16(handle, size: int, offset: int, length: int, big: bool) -> bytes:
    if offset % 2:
        return _fail("utf16_offset_unaligned", message=UTF16_MESSAGE)
    start = max(offset, 2)
    want = min(length, size - start)
    want -= want % 2
    if want <= 0:
        return _fail("no_complete_character", size_bytes=size)
    handle.seek(start)
    buf = handle.read(want)
    want = len(buf) - len(buf) % 2
    if want <= 0:
        return _fail("no_complete_character", size_bytes=size)
    last = int.from_bytes(buf[want - 2:want], "big" if big else "little")
    if 0xD800 <= last <= 0xDBFF:  # a high surrogate would be cut from its pair
        want -= 2
    if want == 0:
        return _fail("no_complete_character", size_bytes=size)
    try:
        text = buf[:want].decode("utf-16-be" if big else "utf-16-le", errors="strict")
    except UnicodeDecodeError:
        return _fail("encoding_unsupported")
    if "\x00" in text:
        return _fail("binary_text_rejected", size_bytes=size)
    nxt = start + want
    return _ok(size, offset, want, nxt, nxt >= size, text, "utf-16-be" if big else "utf-16-le")


def _utf8(handle, size: int, offset: int, length: int, bom3: bool) -> bytes:
    want = min(length + _UTF8_TAIL, size - offset)
    handle.seek(offset)
    buf = handle.read(want)
    want = len(buf)
    start = 0
    while start < want and (buf[start] & 0xC0) == 0x80 and start < _UTF8_TAIL:
        start += 1
    count, index = want - start, 0
    while index < count and (start + index) < length:
        lead = buf[start + index]
        need = 2 if (lead & 0xE0) == 0xC0 else 3 if (lead & 0xF0) == 0xE0 else 4 if (lead & 0xF8) == 0xF0 else 1
        if index + need > count:
            break
        index += need
    if index <= 0:
        return _fail("no_complete_character", size_bytes=size)
    text = buf[start:start + index].decode("utf-8", errors="replace")
    if offset == 0 and bom3 and text.startswith("\ufeff"):
        text = text[1:]
    if "\x00" in text:
        return _fail("binary_text_rejected", size_bytes=size)
    nxt = offset + start + index
    return _ok(size, offset, start + index, nxt, nxt >= size, text)


def _read(op: Mapping[str, Any], *, tick: Callable[[], None]) -> bytes:
    target, linked = _target(op)
    if linked:
        return _fail("link_refused", message=LINK_MESSAGE_READ)
    if not os.path.lexists(target) or _row(target.name, os.stat(target))["PSIsContainer"]:
        return _fail("not_a_file")
    if not _inside(str(target), _spell(op["root"])):
        return _fail("link_refused", message=LINK_MESSAGE_READ)
    offset, length = op["offset"], op["length"]
    tick()
    with open(target, "rb") as handle:
        size = os.fstat(handle.fileno()).st_size
        if offset > size:
            return _fail("offset_out_of_range", size_bytes=size)
        head = handle.read(len(_UTF8_BOM))
        bom3 = head.startswith(_UTF8_BOM)
        utf16 = "le" if head.startswith(_UTF16_LE_BOM) else "be" if head.startswith(_UTF16_BE_BOM) else None
        bom_size = len(_UTF8_BOM) if bom3 else len(_UTF16_LE_BOM) if utf16 else 0
        if offset == size or (offset == 0 and size == bom_size):
            return _ok(size, offset, size - offset, size, True, "")
        if utf16:
            return _utf16(handle, size, offset, length, big=utf16 == "be")
        return _utf8(handle, size, offset, length, bom3)


# -- entry points ----------------------------------------------------------------------------
def run_file_op(op: Mapping[str, Any], *, stop: Any = None,
                clock: Callable[[], float] = time.monotonic,
                env: Mapping[str, str] | None = None) -> bytes:
    """The JSON the server's PowerShell command prints for this operation, as UTF-8 bytes."""
    checked = checked_op(dict(op))
    if checked is None:
        raise FileOpRefused("file_op_invalid")
    if sys.platform == "win32" and running_as_system(env):
        raise FileOpRefused("file_op_not_user_session")
    deadline = clock() + FILE_OP_DEADLINE_SECONDS

    def tick() -> None:
        if stop is not None and stop.is_set():
            raise FileOpRefused("file_op_stopped")
        if clock() > deadline:
            raise FileOpRefused("file_op_timed_out")

    try:
        return (_list if checked["op"] == OP_LIST else _read)(checked, tick=tick)
    except PermissionError:
        raise FileOpRefused("access_denied") from None
    except OSError:
        raise FileOpRefused("file_op_failed") from None


def serve_file_op(request: Mapping[str, Any], sink: Any) -> None:
    """Run one operation through the direct helper's frame sink (``JobRun.send``)."""
    sink.send({"status": "started"})
    try:
        output = run_file_op(request, stop=getattr(sink, "stop", None))
    except FileOpRefused as refused:
        if refused.code == "file_op_stopped":
            sink.send({"status": "cancelled"})
            return
        sink.send({"status": "error", "exit_code": None,
                   "stderr_b64": base64.b64encode(refused.code.encode("utf-8")).decode("ascii")})
        return
    except Exception as exc:  # a fault in this module must end the job, loudly in the log
        log_swallowed_failure(_LOG, event="helper_file_ops", stage="serve", exc=exc)
        sink.send({"status": "error", "exit_code": None,
                   "stderr_b64": base64.b64encode(b"file_op_failed").decode("ascii")})
        return
    sink.send({"status": "stdout", "data_b64": base64.b64encode(output).decode("ascii")})
    sink.send({"status": "ok", "exit_code": 0})

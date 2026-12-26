"""#9124 files levels 3 and 4 - the helper's own file changes: write, append, edit, new folder.

The moves, deletes and chat attachments of level 4 are in helper_file_move; the guard, the backup, the
swap and the account they use are the ones here.

A job that carries a change is one the server also built as a PowerShell command. The helper never
sees or runs that text: it is given the operation and the bytes, does the change with plain file
calls in the member's own Windows session, and prints the same one account line the command prints
(``PADIEM_PC_ACCOUNT=``), so everything after the print is the path every other change takes.

* The bytes must be exactly the ones the operation names (size and SHA-256), or nothing starts.
* The path is judged here again and not trusted from the server: the wire rules (helper_file_wire),
  no symbolic link or junction from the approved folder down to the target, a real path still inside
  the folder. Both are looked at once more right before the swap.
* An original is copied to this user's own backup folder on the drive (helper_backup_store) before
  anything changes; a copy that fails stops the step. The new bytes are written whole to a file beside the target and then swapped in
  with one rename, so a cut at any moment leaves the old file or the new one, never half of either.
* Run once. The caller starts a change only after the confirmed stop read and never twice
  (helper_direct_jobs); a stop is honoured up to the swap.
* Never as SYSTEM, and never again with other rights: a place this user may not write answers
  ``access_denied``, which the server says in plain words.
* Known differences from the command, all on refusals: a target that is a folder is refused before a
  file is dropped into it, a failed step leaves no temporary file behind, and ``access_denied`` has a
  word of its own where the command says ``path_invalid``.
"""
from __future__ import annotations

import base64
import errno
import hashlib
import logging
import os
import re
import secrets
import stat
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Mapping

from . import helper_backup_store
from .helper_file_ops import (
    FILE_OP_DEADLINE_SECONDS, FileOpRefused, _inside, _is_link, _jdump, _row, _spell, _target,
    running_as_system,
)
from .helper_file_wire import (
    CHANGE_OPS, MOVE_OPS, OP_ATTACH_CHUNK, OP_ATTACH_COMMIT, OP_DELETE, OP_EDIT, OP_MKDIR, OP_MOVE, OP_WRITE,
    LARGE_FORMS, LARGE_OPS, checked_file_data, checked_op,
)
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

ACCOUNT_PREFIX = "PADIEM_PC_ACCOUNT="
LINK_MESSAGE = "이 위치는 바로가기 폴더를 거쳐서 바꿀 수 없습니다."
_ACCESS_DENIED = 5  # the Windows error word for "this user may not"


class _Stop(Exception):
    """The change ends here with one closed reason word."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def write_request(job: Any) -> dict[str, Any] | None:
    """The checked change of a taken job (its operation and its bytes), else None.

    A large write comes without its bytes: ``data`` is None until they are asked for (helper_change_data).
    """
    if (not isinstance(job, dict) or job.get("kind") != "command" or job.get("read_only") is not False
            or job.get("command_text") is not None):
        return None
    op = checked_op(job.get("file_op"))
    if op is None or op["op"] not in CHANGE_OPS:
        return None
    if op["op"] in LARGE_OPS:
        return {"op": op, "data": None} if job.get("file_data") == {} else None
    data = checked_file_data(op, job.get("file_data"))
    return None if data is None else {"op": op, "data": data}


def _denied(exc: OSError) -> bool:
    code = getattr(exc, "winerror", None)
    return code == _ACCESS_DENIED if code is not None else exc.errno in (errno.EACCES, errno.EPERM)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _look(path: str) -> tuple[bool, bool, int | None]:
    """(is there, is a file, its size) from the entry's own record, like Test-Path and Get-Item."""
    try:
        row = _row("", os.lstat(path))
    except (FileNotFoundError, NotADirectoryError):
        return False, False, None
    return True, not row["PSIsContainer"], row["Length"]


def _is_file(path: str) -> bool:
    return _look(path)[1]


class _Change:
    """One change and the account it fills in as it goes."""

    def __init__(self, op: Mapping[str, Any], data: Mapping[str, bytes], tick: Callable[[], None]) -> None:
        self.op, self.data, self.tick = op, data, tick
        self.target = op["root"].rstrip("/") + "/" + op["relative"]
        #: Where the result is looked at: a move is looked at in both places.
        self.source = self.target
        self.goal = self.target if op["op"] != OP_MOVE else op["root"].rstrip("/") + "/" + op["destination"]
        self.kind: str | None = None
        self.recycled = False
        self.stamp = datetime.now().strftime("%Y%m%d%H%M%S") + "-" + secrets.token_hex(4)
        self.backup: str | None = None
        self.bytes = 0
        self.reason: str | None = "failed"
        self.prune: dict[str, Any] = {"status": "skipped", "removed": 0, "failed": 0}
        self.created: list[str] = []
        self.rolled_back = False
        self.appended: int | None = None
        self.edit: dict[str, Any] | None = None
        self.edit_verified = False

    # -- before anything changes ---------------------------------------------------------------
    def guard(self) -> None:
        for name in ("relative", "destination"):
            if name in self.op:
                path, linked = _target({**self.op, "relative": self.op[name]})
                if linked or not _inside(str(path), _spell(self.op["root"])):
                    raise _Stop(LINK_MESSAGE)

    def keep_original(self, original: str | None = None) -> None:
        try:
            self.backup, self.prune = helper_backup_store.keep_original(
                original or self.target, place=helper_backup_store.backup_place(self.op["root"]), day=self.op["backup_day"],
                name=self.stamp + "-" + re.sub(r"[^\w.-]", "_", self.op["relative"]),
                keep_days=self.op["backup_keep_days"])
        except OSError as exc:
            log_swallowed_failure(_LOG, event="helper_file_write", stage="backup", exc=exc)
            raise _Stop("backup_failed") from None

    def make_parents(self) -> None:
        """An administrator's write makes the missing folders, each looked at as it is passed."""
        *parents, _ = self.op["relative"].split("/")
        walk = Path(_spell(self.op["root"]))
        if not parents or not walk.is_dir():
            raise _Stop("path_invalid")
        passed: list[str] = []
        for name in parents:
            walk = walk / name
            passed.append(name)
            try:
                status = os.lstat(walk)
            except FileNotFoundError:
                os.mkdir(walk)
                self.created.append("/".join(passed))
                status = os.lstat(walk)
            if _is_link(walk) or not stat.S_ISDIR(status.st_mode):
                raise _Stop("path_invalid")

    def undo_parents(self) -> None:
        self.rolled_back = bool(self.created)
        for relative in reversed(self.created):
            try:
                os.rmdir(Path(_spell(self.op["root"])) / relative)
            except OSError as exc:
                log_swallowed_failure(_LOG, event="helper_file_write", stage="undo_parents", exc=exc)

    # -- the swap --------------------------------------------------------------------------------
    def _replace(self, temp: str) -> None:
        """One rename onto the goal; a file already there is replaced, read-only or not."""
        try:
            os.replace(temp, self.goal)
            return
        except PermissionError as refused:
            if getattr(refused, "winerror", _ACCESS_DENIED) != _ACCESS_DENIED or not _is_file(self.goal):
                raise
        mode = os.stat(self.goal).st_mode
        if not mode & stat.S_IWRITE:
            # The server's own command replaces a read-only file; so does this one.
            os.chmod(self.goal, mode | stat.S_IWRITE)
            try:
                os.replace(temp, self.goal)
                return
            except OSError:
                os.chmod(self.goal, mode)
                raise
        with open(self.goal, "r+b"):
            pass
        raise _Stop("path_invalid")  # this user may write it, so another program holds it open

    def swap_in(self, payload: bytes, *, still: Callable[[], None] | None = None) -> None:
        temp = self.target + ".padiem-write-" + self.stamp
        try:
            with open(temp, "xb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            self.guard()
            if still is not None:
                still()
            self.tick()
            self._replace(temp)
        except BaseException:
            self.drop(temp)
            raise

    def drop(self, temp: str) -> None:
        """Take the unfinished file beside the target away; the target itself was never touched."""
        try:
            os.remove(temp)
        except FileNotFoundError:
            pass  # swallow-ok: it was never made
        except OSError as exc:
            log_swallowed_failure(_LOG, event="helper_file_write", stage="temp", exc=exc)

    # -- the changes -----------------------------------------------------------------------------
    def write(self) -> None:
        payload = self.data["content"]
        there, is_file, _ = _look(self.target)
        if there and not is_file:
            raise _Stop("path_invalid")
        if is_file:
            self.appended = len(payload) if self.op["append"] else None
            self.keep_original()
            if self.op["append"]:
                before = Path(self.target).read_bytes()
                try:
                    before.decode("utf-8")
                except UnicodeDecodeError:
                    raise _Stop("edit_encoding_unsupported") from None
                payload = before + payload
        else:
            if not os.path.lexists(os.path.dirname(self.target) or self.target):
                if not self.op["create_parents"]:
                    raise _Stop("parent_missing")
                self.make_parents()
            self.appended = len(payload) if self.op["append"] else None
        self.swap_in(payload)
        self.bytes = len(payload)

    def mkdir(self) -> None:
        there, is_file, _ = _look(self.target)
        if is_file:
            raise _Stop("target_exists")
        if not there:
            self.tick()
            os.makedirs(self.target, exist_ok=True)

    def replace_text(self) -> None:
        if not _is_file(self.target):
            raise _Stop("path_invalid")
        before = Path(self.target).read_bytes()
        try:
            text, old, new = (raw.decode("utf-8") for raw in (before, self.data["old"], self.data["new"]))
        except UnicodeDecodeError:
            raise _Stop("edit_encoding_unsupported") from None
        payload, details = _edited(text, old, new, self.op["replace_all"], self.op["preview_bytes"])

        def unchanged() -> None:
            if Path(self.target).read_bytes() != before:
                raise _Stop("edit_conflict")

        unchanged()
        self.keep_original()
        self.swap_in(payload, still=unchanged)
        if Path(self.target).read_bytes() != payload:
            raise _Stop("edit_verification_failed")
        self.edit_verified, self.edit, self.bytes = True, details, len(payload)

    def run(self) -> None:
        try:
            self.tick()
            self.guard()
            if self.op["op"] in MOVE_OPS:
                from .helper_file_move import RUNNERS

                RUNNERS[self.op["op"]](self)
            else:
                {OP_WRITE: self.write, OP_EDIT: self.replace_text, OP_MKDIR: self.mkdir}[self.op["op"]]()
            self.reason = None
        except _Stop as stopped:
            self.reason = stopped.reason
        except OSError as exc:
            self.reason = "access_denied" if _denied(exc) else "path_invalid"
        finally:
            if self.reason is not None:
                self.undo_parents()

    # -- the account -----------------------------------------------------------------------------
    def _observed(self) -> dict[str, Any]:
        op = self.op["op"]
        there, is_file, size = _look(self.goal)
        seen: dict[str, Any] = {
            "version": 1, "status": "observed", "source_exists": _look(self.source)[0], "target_exists": there,
            "target_is_file": is_file, "target_bytes": size if is_file else None, "target_sha256": None,
            "backup_exists": None, "backup_is_file": None}
        if is_file and op in (OP_WRITE, OP_EDIT, OP_ATTACH_COMMIT):
            digest = hashlib.sha256()
            with open(self.goal, "rb") as handle:
                for block in iter(lambda: handle.read(1 << 20), b""):
                    digest.update(block)
                seen["target_sha256"] = digest.hexdigest()
                if self.appended is not None:
                    end = handle.seek(0, os.SEEK_END)
                    handle.seek(max(0, end - self.appended))
                    tail = handle.read(self.appended)
                    seen.update(append_bytes=len(tail), append_sha256=_sha(tail))
        if self.backup is not None:
            seen["backup_exists"], seen["backup_is_file"], _ = _look(self.backup)
        if op == OP_EDIT:
            seen["edit_verified"] = self.edit_verified
        if op == OP_DELETE:
            seen.update(backup_is_dir=None, recycled=self.recycled)
        return seen

    def account(self) -> bytes:
        if self.op["op"] == OP_ATTACH_CHUNK:
            return _line({"ok": self.reason is None, "op": "attachment_chunk", "reason": self.reason,
                          "offset": self.op["offset"], "bytes": self.bytes})
        try:
            seen = self._observed()
        except OSError:
            seen = {"version": 1, "status": "unavailable"}
        told = {"ok": self.reason is None, "op": "write" if self.op["op"] == OP_ATTACH_COMMIT else self.op["op"], "reason": self.reason, "target": self.target,
                "backup": self.backup, "bytes": self.bytes, "verification": seen, "backup_prune": self.prune}
        if self.op.get("create_parents"):
            told.update(created_dirs=self.created, rolled_back=self.rolled_back)
        if self.op["op"] == OP_DELETE:
            told["kind"] = self.kind
        if self.reason is None and self.edit is not None:
            told.update(self.edit)
        return _line(told)


def _line(told: dict[str, Any]) -> bytes:
    return ACCOUNT_PREFIX.encode("ascii") + base64.b64encode(_jdump(told)) + b"\r\n"


# -- the find-and-replace, as the server's command computes it --------------------------------------
def _clip(text: str, room: int) -> tuple[str, bool]:
    """At most ``room`` UTF-8 bytes from the start, and whether something was left out."""
    kept = []
    for char in text:
        size = len(char.encode("utf-8"))
        if size > room:
            # The command cuts between UTF-16 units: half of a pair that still fits comes out as
            # the replacement character.
            half = "\ufffd"
            if ord(char) > 0xFFFF and len(half.encode("utf-8")) == room:
                kept.append(half)
            return "".join(kept), True
        kept.append(char)
        room -= size
    return text, False


def _newline_at(text: str, position: int) -> str:
    """The line ending around one place of a file that mixes both."""
    near = text.rfind("\n", 0, position)
    if near < 0:
        near = text.find("\n", position)
    return "\r\n" if near > 0 and text[near - 1] == "\r" else "\n"


def _edited(text: str, old: str, new: str, replace_all: bool, preview_bytes: int) -> tuple[bytes, dict[str, Any]]:
    places: list[int] = []
    hits, end, at = 0, 0, text.find(old)
    while at >= 0:
        hits += 1
        if at >= end:
            places.append(at)
            end = at + len(old)
        at = text.find(old, at + 1)
    if hits == 0:
        raise _Stop("edit_not_found")
    if hits > 1 and not replace_all:
        raise _Stop("edit_not_unique")
    crlf = text.count("\r\n")
    mixed = crlf > 0 and text.count("\n") > crlf
    plain = new.replace("\r\n", "\n").replace("\r", "\n")
    pieces, cursor, first, converted = [], 0, None, False
    for place in places:
        ending = _newline_at(text, place) if mixed else "\r\n" if crlf else "\n"
        inserted = plain.replace("\n", ending)
        converted = converted or inserted != new
        first = inserted if first is None else first
        pieces += [text[cursor:place], inserted]
        cursor = place + len(old)
    after = "".join(pieces) + text[cursor:]
    payload = after.encode("utf-8")
    start = 1 + text.count("\n", 0, places[0])
    old_end, new_end = start + old.count("\n"), start + first.count("\n")
    contexts, cut = [], places[0] != places[-1]
    for whole, last in ((text, old_end), (after, new_end)):
        # The changed lines with two lines on each side, numbered from 1.
        near = [line for number, line in enumerate(re.split(r"\r\n|\n|\r", whole), 1)
                if start - 2 <= number <= last + 2]
        context, clipped = _clip("\n".join(near), preview_bytes)
        contexts.append(context)
        cut = cut or clipped
    return payload, {
        "line_start": start, "line_end": new_end, "before_context": contexts[0], "after_context": contexts[1],
        "replacement_count": len(places), "truncated": cut, "newline_converted": converted,
        "edit_expected_sha256": _sha(payload)}


# -- entry points ----------------------------------------------------------------------------------
def run_file_write(op: Mapping[str, Any], data: Mapping[str, bytes], *, stop: Any = None,
                   clock: Callable[[], float] = time.monotonic,
                   env: Mapping[str, str] | None = None) -> bytes:
    """Make one change; the account line the server's command prints, as bytes."""
    checked = checked_op(dict(op))
    if checked is None or checked["op"] not in CHANGE_OPS or checked_file_data(
            checked, {name: base64.b64encode(raw).decode("ascii") for name, raw in data.items()}) is None:
        raise FileOpRefused("file_op_invalid")
    if sys.platform == "win32" and running_as_system(env):
        raise FileOpRefused("file_op_not_user_session")
    checked = _plain(checked)                     # its bytes are here: from now on it is a change like any other
    deadline = clock() + FILE_OP_DEADLINE_SECONDS

    def tick() -> None:
        if stop is not None and stop.is_set():
            raise FileOpRefused("file_op_stopped")
        if clock() > deadline:
            raise FileOpRefused("file_op_timed_out")

    change = _Change(checked, data, tick)
    change.run()
    return change.account()


def _plain(op: Mapping[str, Any]) -> dict[str, Any]:
    """A large change under the name of the change it is."""
    return {**op, "op": {large: plain for plain, large in LARGE_FORMS.items()}.get(op["op"], op["op"])}


def not_made(op: Mapping[str, Any]) -> bytes:
    """The account of a large change whose bytes never came whole: nothing on this PC was touched."""
    return _Change(_plain(op), {}, lambda: None).account()


def _gathered(request: Mapping[str, Any], stop: Any) -> dict[str, bytes] | None:
    """The bytes a large write names, or None when they could not be had (a stop goes on to the caller)."""
    try:
        return request["gather"](stop)
    except FileOpRefused as refused:
        if refused.code == "file_op_stopped":
            raise
        _LOG.warning("helper_file_write stage=gather code=%s", refused.code)
        return None


def serve_file_write(request: Mapping[str, Any], sink: Any) -> None:
    """Make one change through the direct helper's frame sink (``JobRun.send``)."""
    sink.send({"status": "started"})
    try:
        stop = getattr(sink, "stop", None)
        data = request["data"]
        if data is None:
            data = _gathered(request, stop)
        output = not_made(request["op"]) if data is None else run_file_write(request["op"], data, stop=stop)
    except FileOpRefused as refused:
        # Raised only before the swap: nothing on the PC changed.
        if refused.code == "file_op_stopped":
            sink.send({"status": "cancelled"})
            return
        code = refused.code
    except Exception as exc:  # a fault in this module must end the job, loudly in the log
        log_swallowed_failure(_LOG, event="helper_file_write", stage="serve", exc=exc)
        code = "file_op_failed"
    else:
        sink.send({"status": "stdout", "data_b64": base64.b64encode(output).decode("ascii")})
        sink.send({"status": "ok", "exit_code": 0})
        return
    sink.send({"status": "error", "exit_code": None,
               "stderr_b64": base64.b64encode(code.encode("utf-8")).decode("ascii")})

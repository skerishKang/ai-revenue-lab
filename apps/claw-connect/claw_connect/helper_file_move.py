"""#9124 files level 4 - the helper's moves, deletes and chat attachments.

Each function is one operation on a ``_Change`` of helper_file_write, which has already judged the
path (folder, links, real place) and turns what happens here into the one account line.

* A move is one rename inside the approved folder. A file already at the destination is copied to the
  backup store first and replaced, as the server's command does it.
* A delete is not the server's command: that one copies the entry to the backup folder and removes a
  file for good. Here a file or a folder goes into the signed-in user's own Recycle Bin
  (helper_recycle_bin), and when the bin cannot hold it nothing is deleted and ``recycle_unavailable``
  says so. No backup copy is made: the bin is the way back.
* An attachment comes in pieces. Each is added to a file beside the target only when that file has
  exactly the length the piece starts at, so a piece that comes twice or out of order changes
  nothing. The last step swaps the whole in only when its length and SHA-256 are the approved ones.
"""
from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path
from typing import Any, Callable

from .helper_file_ops import _is_link
from .helper_file_wire import OP_ATTACH_CHUNK, OP_ATTACH_COMMIT, OP_DELETE, OP_MOVE
from .helper_recycle_bin import RecycleUnavailable, recycle
from .swallowed_failure_log import log_and_return

TEMP_PREFIX = ".padiem-write-"  # the server's own name for a transfer's file, so either lane can go on with it


def _stop(reason: str) -> Exception:
    from .helper_file_write import _Stop

    return _Stop(reason)


def _look(path: str) -> tuple[bool, bool, int | None]:
    from .helper_file_write import _look as look

    return look(path)


def move(change: Any) -> None:
    if not _look(change.target)[1]:
        raise _stop("path_invalid")
    there, is_file, _ = _look(change.goal)
    if there and not is_file:
        raise _stop("path_invalid")
    if there:
        change.keep_original(change.goal)
    change.guard()
    change.tick()
    change._replace(change.target)
    change.target = change.goal


def _refuse_links(folder: str) -> None:
    """A link anywhere inside stops the delete: what it points to is not this folder's to lose."""
    from .helper_file_write import LINK_MESSAGE

    with os.scandir(folder) as entries:
        for entry in entries:
            if _is_link(Path(entry.path)):
                raise _stop(LINK_MESSAGE)
            if entry.is_dir(follow_symlinks=False):
                _refuse_links(entry.path)


def delete(change: Any) -> None:
    there, is_file, _ = _look(change.target)
    if not there:
        raise _stop("path_invalid")
    if not is_file:
        _refuse_links(change.target)
    change.kind = "file" if is_file else "folder"
    change.guard()
    change.tick()
    try:
        recycle(change.target)
    except RecycleUnavailable:
        raise _stop("recycle_unavailable") from None
    change.recycled = True


def _transfer(change: Any) -> str:
    """The transfer's own file, once the target and its folder are what an attachment needs."""
    there, is_file, _ = _look(change.target)
    if there and not is_file:
        raise _stop("target_is_directory")
    parent = os.path.dirname(change.target)
    if not stat.S_ISDIR(_mode(parent)):
        raise _stop("parent_missing")
    temp = change.target + TEMP_PREFIX + change.op["token"]
    if os.path.lexists(temp) and (_is_link(Path(temp)) or not _look(temp)[1]):
        raise _stop("path_invalid")
    return temp


def _mode(path: str) -> int:
    try:
        return os.stat(path).st_mode
    except (FileNotFoundError, NotADirectoryError) as exc:
        return log_and_return(exc, "helper_file_move", "parent", 0)


def add_piece(change: Any) -> None:
    temp, piece, offset = _transfer(change), change.data["content"], change.op["offset"]
    if (_look(temp)[2] or 0) != offset:
        raise _stop("attachment_offset")
    change.tick()
    with open(temp, "ab") as handle:
        try:
            handle.write(piece)
            handle.flush()
            os.fsync(handle.fileno())
        except OSError:
            handle.truncate(offset)  # a piece is in the file whole or not at all
            raise
    change.bytes = len(piece)


def finish_transfer(change: Any) -> None:
    temp = _transfer(change)
    if not _look(temp)[1]:
        raise _stop("attachment_missing")
    try:
        with open(temp, "rb") as handle:
            size = os.fstat(handle.fileno()).st_size
            digest = hashlib.file_digest(handle, "sha256").hexdigest()
        if size != change.op["bytes"] or digest != change.op["sha256"]:
            raise _stop("attachment_verify_failed")
        if _look(change.target)[1]:
            change.keep_original()
        change.guard()
        change.tick()
        change._replace(temp)
    except BaseException:
        change.drop(temp)
        raise
    change.bytes = size


RUNNERS: dict[str, Callable[[Any], None]] = {
    OP_MOVE: move, OP_DELETE: delete, OP_ATTACH_CHUNK: add_piece, OP_ATTACH_COMMIT: finish_transfer}

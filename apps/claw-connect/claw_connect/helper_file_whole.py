"""#9124 files level 5 - one whole file, byte for byte as it is on this disk.

The same folder, link and real-place checks as every other read of this helper (helper_file_ops), and
this user's own rights. The bytes are reported as they are, piece by piece with the digest of the
whole at the end; whether they are text or a picture is judged where the server always judged it.

* A file above the bound the server named is refused before a byte is read.
* The file must be the same one, with the same size and time, before and after the read. When it was
  saved meanwhile nothing of it is sent and ``changed_during_read`` says so.
* A file this user may not read is ``access_denied``. One another program holds closed, a folder or a
  broken disk is ``read_failed``, the server's own word for a file the PC could not hand over.
"""
from __future__ import annotations

import io
import os
import stat
import sys
from typing import Any, Callable, Mapping

from .helper_file_ops import FileOpRefused, _inside, _spell, _target, open_handle

_ACCESS_DENIED = 5  # the Windows error word for "this user may not"
_GENERIC_READ = 0x80000000  # the Windows access word for reading a file


def _open(path: str) -> int:
    """A descriptor that lets others go on reading, saving and deleting, as the server's own read does."""
    if sys.platform != "win32":
        return os.open(path, os.O_RDONLY)
    import msvcrt

    return msvcrt.open_osfhandle(open_handle(path, _GENERIC_READ), os.O_RDONLY | os.O_BINARY)


def _face(status: os.stat_result) -> tuple[int, ...]:
    return status.st_size, status.st_mtime_ns


def read_file(op: Mapping[str, Any], *, tick: Callable[[], None]) -> bytes:
    target, linked = _target(op)
    if linked:
        raise FileOpRefused("link_refused")
    if not os.path.lexists(target):
        raise FileOpRefused("not_found")
    if not _inside(str(target), _spell(op["root"])):
        raise FileOpRefused("link_refused")
    try:
        with open(_open(str(target)), "rb") as handle:
            before = os.fstat(handle.fileno())
            if not stat.S_ISREG(before.st_mode):
                raise FileOpRefused("read_failed")
            if before.st_size > op["max_bytes"]:
                raise FileOpRefused("too_large")
            pieces, size = [], 0
            while size <= before.st_size and (piece := handle.read(io.DEFAULT_BUFFER_SIZE)):
                tick()
                pieces.append(piece)
                size += len(piece)
            same = (_face(before) == _face(os.fstat(handle.fileno())) == _face(os.stat(target))
                    and size == before.st_size)
    except FileNotFoundError:
        raise FileOpRefused("not_found") from None
    except OSError as exc:
        denied = getattr(exc, "winerror", None) == _ACCESS_DENIED and not os.path.isdir(target)
        raise FileOpRefused("access_denied" if denied else "read_failed") from None
    if not same:
        raise FileOpRefused("changed_during_read")
    return b"".join(pieces)

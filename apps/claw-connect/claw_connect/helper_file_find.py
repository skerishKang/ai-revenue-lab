"""#9124 files level 6 - the file panel's search by name.

The panel looks at the approved folders themselves first (``deep`` false: the entries whose name holds
the text, and every folder, which are the places to look next), and then asks for one folder after
another (``deep`` true: every entry below it whose name holds the text). The rows are the server
command's own, hidden and system entries included, and a folder this user may not open adds none.

A link is shown when it matches and is never entered; a folder named through one gives no rows.
"""
from __future__ import annotations

import os
import stat
from typing import Any, Callable, Iterator, Mapping

from .helper_file_more import attributes_of, holds
from .helper_file_ops import _CHECK_EVERY, _inside, _jdump, _spell, _target
from .helper_file_wire import OP_FIND_NAMES

_LINK = 0x400
_MILLISECOND = 1_000_000  # nanoseconds


def _entries(folder: str) -> list[os.DirEntry]:
    try:
        with os.scandir(folder) as scan:
            return list(scan)
    except OSError:
        return []


def _seen(folder: str, deep: bool) -> Iterator[tuple[os.DirEntry, os.stat_result, bool]]:
    waiting = [folder]
    while waiting:
        below = []
        for entry in _entries(waiting.pop()):
            try:
                status = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            attributes = attributes_of(status)
            container = bool(attributes & stat.FILE_ATTRIBUTE_DIRECTORY)
            yield entry, status, container
            if deep and container and not attributes & _LINK:
                below.append(entry.path)
        waiting.extend(reversed(below))


def _find(op: Mapping[str, Any], *, tick: Callable[[], None]) -> bytes:
    rows = []
    for asked in op["roots"]:
        target, linked = _target(asked)
        if linked or not os.path.isdir(target) or not _inside(str(target), _spell(asked["root"])):
            continue
        for count, (entry, status, container) in enumerate(_seen(os.path.normpath(target), op["deep"])):
            if count % _CHECK_EVERY == 0:
                tick()
            if holds(entry.name, op["term"]) or (container and not op["deep"]):
                rows.append({"FullName": entry.path, "Name": entry.name,
                             "Length": None if container else status.st_size,
                             "LastWriteTimeUtc": "/Date(%d)/" % (status.st_mtime_ns // _MILLISECOND),
                             "PSIsContainer": container})
    return _jdump(rows)


RUNNERS = {OP_FIND_NAMES: _find}

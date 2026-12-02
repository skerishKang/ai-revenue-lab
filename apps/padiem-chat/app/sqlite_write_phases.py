"""Where one slow write's time went, for the slow-statement journal line.

A write on this host can wait in three places, and the line that reports a slow
statement used to give only their sum:

* for the database write lock, while another process's write holds it
  (``lock_ms``);
* in the statement itself, which reads the pages it is about to change
  (``statement_ms``);
* in COMMIT (``commit_ms``). With ``synchronous=NORMAL`` a commit only appends
  to the WAL, except for two things SQLite does inside that same call: the
  commit that starts a new WAL file syncs its header while it still holds the
  write lock, and the commit that fills the WAL to the autocheckpoint size runs
  the checkpoint, which syncs the WAL and then the database file.

SQLite does not say which of those a COMMIT did, and Python's sqlite3 module
has no hook for it. The WAL index does: the small shared file every connection
maps holds how many frames the WAL has, how many of them a checkpoint has
already copied into the database, and which WAL generation this is. Read just
before and just after a COMMIT, it tells the three cases apart.

That read is a diagnostic and nothing depends on it. A file that is missing,
short, in the middle of an update, or in a layout this module does not know
answers ``None``, and the line then leaves the WAL fields out.
"""
from __future__ import annotations

import struct
from typing import NamedTuple

__all__ = ["WalState", "WritePhases", "wal_index_path", "wal_state"]

# The WAL-index header: the same 48 bytes twice (a reader that finds the two
# copies different is looking at an update in progress), then the count of
# frames already copied into the database. Layout as in SQLite's file-format
# description; native byte order; the version below is the only one there is.
_COPIES = struct.Struct("=48s48s")
_FIELDS = struct.Struct("=I4x4xBx2xI4x8x8s8x48xI")
_KNOWN_VERSION = 3007000


class WalState(NamedTuple):
    frames: int        # frames in the WAL
    copied: int        # frames a checkpoint has already copied into the database
    generation: bytes  # changes each time the WAL starts again from its first frame


def wal_index_path(connection) -> str | None:
    """The WAL-index file of the connection's main database, if it is a file."""

    for row in connection.execute("PRAGMA database_list"):
        if row[1] == "main":
            return row[2] + "-shm" if row[2] else None
    return None


def wal_state(path: str | None) -> WalState | None:
    """What the WAL index says right now; ``None`` when it cannot be read as known."""

    if not path:
        return None
    try:
        with open(path, "rb", buffering=0) as stream:
            raw = stream.read(_FIELDS.size)
    except OSError:
        return None
    if len(raw) != _FIELDS.size:
        return None
    first, second = _COPIES.unpack_from(raw)
    version, initialized, frames, generation, copied = _FIELDS.unpack(raw)
    if first != second or version != _KNOWN_VERSION or not initialized:
        return None
    return WalState(frames, copied, generation)


class WritePhases:
    """One transaction's waits in order, and the WAL index around its COMMIT.

    The transaction marks each step as it passes it, so one that fails part way
    (a write lock it never got, a statement that raised) still says how far it
    came and how long that took.
    """

    __slots__ = ("label", "statements", "first", "asked", "began", "ran", "committing",
                 "ended", "before", "after")

    def __init__(self, asked: float, *, label: str | None = None,
                 statements: int | None = None, first: str | None = None):
        self.label = label
        self.statements = statements
        self.first = first
        self.asked = asked      # about to ask for the write lock
        self.began = None       # holds the write lock
        self.ran = None         # statements done
        self.committing = None  # about to COMMIT
        self.ended = None       # committed, or gave up
        self.before = None      # WAL index just before COMMIT
        self.after = None       # ... and just after

    def detail(self) -> str:
        """Counts and durations only: no statement text, value, name or path."""

        ended = self.ended
        if ended is None:
            return ""
        parts = []
        if self.statements is not None:
            parts.append("statements=%d" % self.statements)
        if self.first:
            parts.append("first=%s" % self.first)
        locked = self.began if self.began is not None else ended
        parts.append("lock_ms=%d" % round((locked - self.asked) * 1000))
        if self.began is not None:
            ran = self.ran if self.ran is not None else ended
            parts.append("statement_ms=%d" % round((ran - self.began) * 1000))
        if self.committing is not None:
            parts.append("commit_ms=%d" % round((ended - self.committing) * 1000))
        before, after = self.before, self.after
        if before is not None and after is not None:
            restarted = after.generation != before.generation
            # A new WAL counts its copied frames from zero again.
            copied = after.copied - (0 if restarted else before.copied)
            parts.append("wal_frames=%d" % after.frames)
            parts.append("wal_pending=%d" % max(0, after.frames - after.copied))
            if copied > 0:
                parts.append("checkpoint_frames=%d" % copied)
            if restarted:
                parts.append("wal_restart=1")
        return "".join(" " + part for part in parts)

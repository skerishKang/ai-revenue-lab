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

SQLite does not say whether a COMMIT ran a checkpoint, and Python's sqlite3
module has no hook for it. The database file does: in WAL mode nothing but a
checkpoint writes to it, so a database file whose size or write time changed
across a COMMIT was checkpointed during that COMMIT.

Only the directory entry is asked (``os.stat``). Nothing here may open a
database, WAL or WAL-index file: on POSIX, closing any descriptor of a file
drops every lock the process holds on that file, SQLite's own included, and a
write lock dropped in the middle of a transaction lets another process write
over it.
"""
from __future__ import annotations

import os

__all__ = ["WritePhases", "file_stamp", "wal_database_path"]


def wal_database_path(connection) -> str | None:
    """The connection's main database file when it is a file in WAL mode."""

    if str(connection.execute("PRAGMA journal_mode").fetchone()[0]).lower() != "wal":
        return None
    for row in connection.execute("PRAGMA database_list"):
        if row[1] == "main":
            return row[2] or None
    return None


def file_stamp(path: str | None) -> tuple[int, int] | None:
    """When the file was last written and how big it is; ``None`` when unknown."""

    if not path:
        return None
    try:
        status = os.stat(path)
    except OSError:
        return None
    return status.st_mtime_ns, status.st_size


class WritePhases:
    """One transaction's waits in order, and the database file around its COMMIT.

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
        self.before = None      # database file just before COMMIT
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
        if self.before is not None and self.after is not None and self.after != self.before:
            parts.append("checkpoint=1")
        return "".join(" " + part for part in parts)

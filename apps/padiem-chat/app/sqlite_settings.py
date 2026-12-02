"""This deployment's one decision about how SQLite connections behave.

The COM2 database files sit on an ext4 volume whose fsync measured 200-600 ms
on 2026-11-03 (WSL ext4.vhdx on a SATA HDD). With ``synchronous=FULL`` every
commit paid at least one such fsync, which is what made a 1-second status read
and 3-second orchestration write appear as slow SQL rather than slow storage
(``sqlite_wait`` stayed under 1 ms the whole time).

So the file-sync stance is fixed once, here, instead of at each call site:

* WAL stays on — readers never block the writer.
* ``synchronous=NORMAL`` makes a commit write the WAL without an fsync per
  commit. A power loss can lose the most recent commits; the database itself
  stays consistent (no torn pages, no corruption). That trade was decided by
  the CTO on 2026-11-03.
* ``wal_autocheckpoint`` is lowered so a checkpoint copies about a megabyte at
  a time instead of the whole 4 MiB WAL.
* ``busy_timeout`` stays, so a writer waits instead of failing.

Nothing here changes what a statement does.
"""

from __future__ import annotations

__all__ = [
    "BUSY_TIMEOUT_MS",
    "CACHE_KIB",
    "AUTOCHECKPOINT_PAGES",
    "READER_IDLE_SECONDS",
    "IDLE_QUIET_SECONDS",
    "IDLE_CHECKPOINT_SECONDS",
    "BACKSTOP_AUTOCHECKPOINT_PAGES",
    "BACKGROUND_CHECK_PERIOD",
    "configure_writer",
    "configure_reader",
    "configure_checkpointer",
]

#: How long a writer waits for another writer before reporting "busy".
BUSY_TIMEOUT_MS = 5000

#: Page cache per connection, in KiB (negative means KiB, not pages).
CACHE_KIB = -20_000

#: Checkpoint after this many WAL frames (~1 MiB at a 4 KiB page size).
AUTOCHECKPOINT_PAGES = 256

#: A pooled read connection closes itself after this long unused.
READER_IDLE_SECONDS = 60

#: Only checkpoint when no statement has run for this long...
IDLE_QUIET_SECONDS = 60

#: ...and at most this often.
IDLE_CHECKPOINT_SECONDS = 300

#: The Chat host checkpoints beside its requests (app/sqlite_background_checkpoint.py).
#: Its request connections keep SQLite's own checkpoint only at this size (~8 MiB),
#: so the WAL stays bounded even when no background checkpoint runs.
BACKSTOP_AUTOCHECKPOINT_PAGES = 8 * AUTOCHECKPOINT_PAGES  # tier-limit-keep: 4 WAL 파일 크기를 묶는 저장 엔진 값

#: How often, in seconds, the background checkpointer looks at the WAL size.
BACKGROUND_CHECK_PERIOD = 1.0


def configure_writer(connection, *, autocheckpoint_pages: int = AUTOCHECKPOINT_PAGES) -> None:
    """Apply the write-side policy to a connection this process owns.

    Only the Chat host passes another automatic checkpoint size: the backstop,
    next to its background checkpointer. Every other writer, the queue's
    included, keeps AUTOCHECKPOINT_PAGES.
    """

    connection.execute("PRAGMA journal_mode = WAL")
    connection.execute("PRAGMA synchronous = NORMAL")
    connection.execute("PRAGMA busy_timeout = %d" % BUSY_TIMEOUT_MS)
    connection.execute("PRAGMA cache_size = %d" % CACHE_KIB)
    connection.execute("PRAGMA wal_autocheckpoint = %d" % autocheckpoint_pages)


def configure_reader(connection) -> None:
    """Apply the read-side policy.

    A reader keeps the same wait and cache stance as the writer but can never
    write, and it holds no transaction between statements, so it never pins a
    WAL snapshot the way an open read transaction would.
    """

    connection.execute("PRAGMA query_only=ON")
    connection.execute("PRAGMA busy_timeout = %d" % BUSY_TIMEOUT_MS)
    connection.execute("PRAGMA cache_size = %d" % CACHE_KIB)


def configure_checkpointer(connection) -> None:
    """Apply the background checkpointer's policy (app/sqlite_background_checkpoint.py).

    Same durability as the writers (synchronous=NORMAL). It never waits for a
    lock, never checkpoints by itself on its own commit, and trims the WAL file
    to what it wrote whenever its write starts a new WAL.
    """

    connection.execute("PRAGMA synchronous = NORMAL")
    connection.execute("PRAGMA busy_timeout = 0")
    connection.execute("PRAGMA wal_autocheckpoint = 0")
    connection.execute("PRAGMA journal_size_limit = 0")

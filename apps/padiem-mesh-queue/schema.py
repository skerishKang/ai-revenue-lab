"""#5881 follow-on — the schema of the 컴2 PC queue database.

Only the migrations that own the tables the queue is responsible for are applied here:
`oracle_mesh_dispatch` (047·048·049·063·074), `mesh_device_presence` (067·070·091) and the
pairing directory `pc_pairing_codes` + `pc_device_links` (072·073), and the latest
drive inventory `mesh_device_drives` (086), and the per-account install token
`pc_install_tokens` (093), and the latest user-session helper readiness
`mesh_device_helper_ready` (127). Conversation rows —
runs, messages, tool calls, the preferred-PC selection — stay in Cloudflare D1, which is
the split the design was approved on.

The files are applied in name order, exactly as the D1 migration ledger applies them, so a
column that a guard depends on cannot be missing on one side only. They are also applied at
most ONCE per database, for the same reason D1 has a ledger: these files are not
idempotent. 048 ends with `ALTER TABLE ... ADD COLUMN kind`, which fails on a table that
already has `kind`, and 063·070 rebuild their table by `DROP` + `RENAME`. Before this file
kept a ledger, the queue re-ran all nine files at every open, which meant the service could
only ever start on a database it had just created itself — the first restart of the 컴2
queue after its state copy, on 2026-10-30, crash-looped on `duplicate column name: kind`
and served nobody until the database was rebuilt.

`queue_schema_applied` is that ledger. Three cases matter:

- a database created by this code: each file runs once and is recorded;
- a database built before the ledger existed (its tables are there, the ledger is empty):
  the files have already run, so the ledger is backfilled and nothing is replayed;
- a file that is not in the ledger yet: it runs, and a statement whose effect the database
  already reports (`duplicate column name`, `already exists`) is tolerated so a run
  interrupted halfway can never wedge startup — the shape check at the end is what proves
  the database is really complete, so tolerance cannot hide a missing column.

A recorded file whose text later changed is skipped, not replayed — that is what D1 does
with an applied migration — and the file is named on stderr, because silently disagreeing
with D1 about a schema is the failure this whole file exists to prevent.
"""
from __future__ import annotations

import datetime
import hashlib
import os
import pathlib
import sqlite3
import sys
from typing import Any

from app.d1_sqlite import SqliteD1, connect


def migration_dir(base: pathlib.Path | None = None) -> pathlib.Path:
    """Where the Chat migrations are, in whichever layout this file is running.

    The repository layout puts this file at apps/padiem-mesh-queue/schema.py, one level
    below the Chat app. On 컴2 the same file is installed at $ROOT/schema.py, where that
    relative path would be /opt/padiem/padiem-chat — so the installed `app` link is
    used instead: $ROOT/app resolves to <chat>/app, and its parent holds migrations.
    An explicit MESH_QUEUE_MIGRATIONS_DIR wins over both.
    """

    override = os.environ.get("MESH_QUEUE_MIGRATIONS_DIR", "").strip()
    if override:
        return pathlib.Path(override)
    here = pathlib.Path(base) if base is not None else pathlib.Path(__file__).resolve().parent
    # Resolve the app link and take its parent: "../" after a symlink is lexical on
    # Windows and physical on Linux, and this file runs on both.
    through_app = here / "app"
    if through_app.is_dir():
        candidate = through_app.resolve().parent / "migrations"
        if candidate.is_dir():
            return candidate
    return here.parent / "padiem-chat" / "migrations"


MIGRATION_DIR = migration_dir()

QUEUE_MIGRATIONS = (
    "047_oracle_mesh_dispatch.sql",
    "048_oracle_mesh_command.sql",
    "049_oracle_mesh_command_result_meta.sql",
    "063_oracle_mesh_dispatch_tool_call_scope.sql",
    "067_mesh_device_presence.sql",
    "070_mesh_device_presence_source.sql",
    "072_pc_device_pairing.sql",
    "073_pc_device_link_pause.sql",
    "074_oracle_mesh_dispatch_claim_lease.sql",
    "086_mesh_device_drives.sql",
    # #6694: the supersede columns the pairing store writes when a fresh claim
    # replaces an older row of the same computer, and the last-connected stamp
    # the presence store keeps for the owner's offline rows. Both additive;
    # the stores SELECT them, so a queue database without them cannot serve.
    "089_pc_device_link_supersede.sql",
    "090_mesh_device_presence_last_connected.sql",
    # #6695 PR-2: the presence receipt's owner-account list. The store's load()
    # reads the column, so a queue database without it cannot serve either.
    "091_mesh_device_presence_accounts.sql",
    # #6695 PR-4: the per-account install token a pairing code is minted with.
    # issue_code writes the row and the claim path reads it, so a queue
    # database without the table cannot serve either.
    "093_pc_install_tokens.sql",
    "102_oracle_mesh_dispatch_user_mode.sql",
    # #7602: the server-stamped read/write word the shared claim rule reads.
    "112_oracle_mesh_dispatch_read_only.sql",
    # #7987: the helper readiness the drive store keeps beside the snapshot.
    # Additive (CREATE TABLE IF NOT EXISTS) and independent of every other
    # file, so its place in this tuple carries no meaning; the store reads the
    # table, so a queue database without it cannot answer the readiness calls.
    "127_mesh_device_helper_ready.sql",
    "133_pc_helper_versions.sql",
    "134_pc_helper_update_preferences.sql",
    "135_pc_helper_rollout.sql",
    "136_pc_helper_registration.sql",
    # #7147/#7153 follow-up: the managed (contract) mark the pairing store
    # reads and writes through the queue path.
    "103_pc_managed_links.sql",
    "144_oracle_mesh_result_attempts.sql",
    # #9124 item 11 part 2: the PC's held reply to one page request (additive table).
    "149_oracle_mesh_page_result.sql",
    # #106: the search a PC search cursor belongs to (additive table).
    "150_pc_search_cursor.sql",
    "157_pc_device_keys.sql",
    # #9758: the link kind column the pairing store writes on every claim and
    # register reads back. Additive with a 'pc' default, so existing rows and
    # older databases keep serving PCs until the ledger applies it.
    "167_pc_device_link_kind.sql",
    "170_oracle_mesh_content_is_image.sql",
)

QUEUE_TABLES = (
    "oracle_mesh_dispatch",
    "mesh_device_presence",
    "pc_pairing_codes",
    "pc_device_links",
    "mesh_device_drives",
    "pc_install_tokens",
    "mesh_device_helper_ready",
    "pc_helper_rollout",
    "pc_helper_rollout_outcomes",
    "pc_helper_registration",
    "oracle_mesh_result_attempts",
    "oracle_mesh_page_result",
    "pc_search_cursor",
    "pc_device_keys",
    "pc_device_key_nonces",
    "pc_device_key_failures",
)

#: The ledger itself, plus the columns the queue's own SQL reads. A database that lacks any
#: of these is not a database the stores can serve, whatever the ledger says.
LEDGER_TABLE = "queue_schema_applied"

REQUIRED_COLUMNS = {
    "oracle_mesh_dispatch": (
        "kind",
        "command_text",
        "termination",
        "exit_code",
        "tool_call_ref",
        "claimed_until", "content_is_image",
    ),
    "oracle_mesh_result_attempts": (
        "dispatch_id", "nonce_sha256", "receipt_kind", "user_id", "node_ref", "device_id",
        "fingerprint", "receipt_ref", "disposition", "original_message_id", "finished_at", "content_is_image",
    ),
    "mesh_device_presence": (
        "device_id", "connected", "received_at", "source", "last_connected_at",
        "account_refs_json",
    ),
    "pc_pairing_codes": ("code_id", "state", "mesh_node_id", "expires_at",
                         "device_key_observed_link_id", "device_key_issued_at"),
    "pc_device_links": (
        "link_id", "state", "roots_json", "paused_at", "superseded_at", "superseded_by",
        "auto_helper_update", "helper_update_dismissed_version", "device_keys_disabled",
    ),
    "mesh_device_drives": ("device_id", "drives_json", "received_at"),
    "pc_helper_rollout": ("singleton", "revision", "plan_json", "updated_at"),
    "pc_helper_rollout_outcomes": ("device_id", "release_sha256", "outcome", "received_at"),
    "pc_helper_registration": ("device_id", "source_sha256", "actor_user_id", "attempt_id", "dispatch_id", "reason", "requested_at"),
    "mesh_device_helper_ready": ("device_id", "state_json", "received_at",
                                 "helper_sha256", "helper_version", "mesh_agent_version", "last_healthy_at"),
    "pc_install_tokens": ("token_id", "token_sha256", "code_id", "user_id", "expires_at", "revoked_at"),
    "oracle_mesh_page_result": ("dispatch_id", "frame_base64", "stored_at"),
    "pc_search_cursor": ("user_id", "tool_call_ref", "search_query", "search_path", "search_mode", "cursor", "stored_at"),
    "pc_device_keys": ("link_id", "current_sha256", "previous_sha256", "previous_until", "paired_at"),
    "pc_device_key_nonces": ("nonce_sha256", "link_id", "expires_at"),
    "pc_device_key_failures": ("window_start", "source_sha256", "surface", "failure_count"),
}

__all__ = [
    "LEDGER_TABLE",
    "MIGRATION_DIR",
    "QUEUE_MIGRATIONS",
    "QUEUE_TABLES",
    "REQUIRED_COLUMNS",
    "QueueSchemaIncomplete",
    "apply",
    "open_queue",
]


class QueueSchemaIncomplete(RuntimeError):
    """The database does not have the shape the queue's stores depend on.

    Raised instead of letting a service start that would fail on its first real call.
    """


def _statements(sql: str) -> list[str]:
    """The file's statements, whole.

    ``executescript`` runs a file as one opaque blob, which is exactly why a repeat run
    could not be reasoned about per statement. ``sqlite3.complete_statement`` is SQLite's
    own "is this terminated" answer, so a semicolon inside a string literal or a trigger
    body cannot split a statement in half.
    """

    parts: list[str] = []
    buffer = ""
    for line in sql.splitlines(keepends=True):
        buffer += line
        if sqlite3.complete_statement(buffer):
            parts.append(buffer)
            buffer = ""
    if buffer.strip():
        parts.append(buffer)
    return parts


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _already_satisfied(message: str) -> bool:
    """Whether a rejected statement describes something the database already has."""

    return message.startswith("duplicate column name:") or "already exists" in message


def _not_this_database(message: str) -> bool:
    """Whether a rejected ALTER names a table another database owns.

    The queue replays the Chat migration files onto its own database, so one
    file may carry statements for both databases (#7128: the managed-mark
    columns for ``pc_device_links`` here, the ``command_bytes`` audit column
    for the Chat database there). A statement whose table lives elsewhere is
    skipped, not failed: the queue database never held that table.
    """

    lowered = message.lower()
    return "no such table" in lowered


def _table_names(connection: Any) -> set[str]:
    return {
        str(row[0])
        for row in connection.execute("select name from sqlite_master where type = 'table'")
    }


def _ensure_ledger(connection: Any) -> None:
    connection.execute(
        "CREATE TABLE IF NOT EXISTS %s ("
        " name TEXT PRIMARY KEY,"
        " sha256 TEXT NOT NULL,"
        " applied_at TEXT NOT NULL)" % LEDGER_TABLE
    )


def _ledger(connection: Any) -> dict[str, str]:
    return {
        str(row[0]): str(row[1])
        for row in connection.execute("select name, sha256 from %s" % LEDGER_TABLE)
    }


def _record(connection: Any, name: str, digest: str) -> None:
    stamp = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    connection.execute(
        "INSERT OR REPLACE INTO %s (name, sha256, applied_at) VALUES (?, ?, ?)" % LEDGER_TABLE,
        (name, digest, stamp),
    )


def _settle(connection: Any) -> None:
    """Finish one migration file as one unit.

    The service's own connection is autocommit, where this is a no-op. A caller that opens
    the database with Python's default isolation is not: without it the ledger row and the
    DDL that follows it would sit in one implicit transaction and vanish on close, which is
    how a test helper building a database would end up with no tables at all.
    """

    commit = getattr(connection, "commit", None)
    if callable(commit):
        commit()


def _discard(connection: Any) -> None:
    rollback = getattr(connection, "rollback", None)
    if callable(rollback):
        rollback()


def _require_shape(connection: Any) -> None:
    missing: list[str] = []
    present = _table_names(connection)
    for table in QUEUE_TABLES:
        if table not in present:
            missing.append(table)
            continue
        columns = {str(row[1]) for row in connection.execute("pragma table_info(%s)" % table)}
        missing.extend(
            "%s.%s" % (table, column)
            for column in REQUIRED_COLUMNS[table]
            if column not in columns
        )
    if missing:
        raise QueueSchemaIncomplete(
            "queue database is missing: %s" % ", ".join(sorted(missing))
        )


def _ensure_background_metadata(connection) -> None:
    # Queue-only execution mode. D1 state-copy imports only pairing/presence;
    # VACUUM INTO backups include this table with the dispatch it references.
    # Keep it out of QUEUE_TABLES: that tuple detects legacy pre-ledger tables,
    # and adding a new table there would prevent safe ledger backfill.
    table = "queue_background_dispatch"
    if table not in _table_names(connection):
        connection.execute(
            "CREATE TABLE queue_background_dispatch ("
            "dispatch_id TEXT PRIMARY KEY NOT NULL "
            "REFERENCES oracle_mesh_dispatch(dispatch_id) ON DELETE CASCADE, "
            "background INTEGER NOT NULL CHECK(background IN (0,1)), "
            "job_operation_json TEXT CHECK(job_operation_json IS NULL OR "
            "(json_valid(job_operation_json) AND json_type(job_operation_json)='object')))"
        )
        _settle(connection)
    columns = {str(row[1]) for row in connection.execute(
        "PRAGMA table_info(queue_background_dispatch)"
    )}
    if not {"dispatch_id", "background"} <= columns:
        raise QueueSchemaIncomplete("queue background metadata is incomplete")
    if "job_operation_json" not in columns:
        connection.execute(
            "ALTER TABLE queue_background_dispatch ADD COLUMN job_operation_json TEXT "
            "CHECK(job_operation_json IS NULL OR "
            "(json_valid(job_operation_json) AND json_type(job_operation_json)='object'))"
        )
        _settle(connection)
    if "console_released" not in columns:
        connection.execute(
            "ALTER TABLE queue_background_dispatch ADD COLUMN console_released "
            "INTEGER NOT NULL DEFAULT 0 CHECK(console_released IN (0,1))"
        )
        _settle(connection)
    if "turn_ends_at" not in columns:
        # When the Chat turn behind this dispatch ends; NULL for work with no turn behind it.
        connection.execute("ALTER TABLE queue_background_dispatch ADD COLUMN turn_ends_at TEXT")
        _settle(connection)
    if "claimed_at" not in columns:
        # The first claim's instant, for the line view; NULL for rows claimed before it existed.
        connection.execute("ALTER TABLE queue_background_dispatch ADD COLUMN claimed_at TEXT")
        _settle(connection)
    if "finished_at" not in columns:
        # When the PC's answer was accepted: with claimed_at it tells how long earlier jobs ran.
        connection.execute("ALTER TABLE queue_background_dispatch ADD COLUMN finished_at TEXT")
        _settle(connection)
    if "console_released_at" not in columns:
        # When a detached job handed the console on; the wait estimate counts the console time only.
        connection.execute("ALTER TABLE queue_background_dispatch ADD COLUMN console_released_at TEXT")
        _settle(connection)
    if "conversation_run" not in columns:
        # 1 for a Chat conversation run's own dispatch; 0 for server-created work with no run behind it.
        connection.execute(
            "ALTER TABLE queue_background_dispatch ADD COLUMN conversation_run "
            "INTEGER NOT NULL DEFAULT 1 CHECK(conversation_run IN (0,1))"
        )
        _settle(connection)


def _ensure_ended_runs(connection) -> None:
    # Queue-only: the conversation runs whose PC work must never be sent now.
    # Kept out of QUEUE_TABLES for the reason given for the background table.
    if "queue_ended_runs" not in _table_names(connection):
        connection.execute(
            "CREATE TABLE queue_ended_runs ("
            "user_id TEXT NOT NULL, run_id TEXT NOT NULL, ended_at TEXT NOT NULL, "
            "PRIMARY KEY(user_id, run_id))"
        )
        _settle(connection)


def _ensure_helper_report_inbox(connection) -> None:
    # #9124, queue-only: what one PC job's helper has reported so far. One row per job;
    # the output bytes are files beside the database. Kept out of QUEUE_TABLES for the
    # reason given above for the background table.
    if "queue_helper_report_inbox" not in _table_names(connection):
        connection.execute(
            "CREATE TABLE queue_helper_report_inbox ("
            "dispatch_id TEXT PRIMARY KEY NOT NULL "
            "REFERENCES oracle_mesh_dispatch(dispatch_id) ON DELETE CASCADE, "
            "next_seq INTEGER NOT NULL CHECK(next_seq >= 1), "
            "stdout_bytes INTEGER NOT NULL CHECK(stdout_bytes >= 0), "
            "stderr_bytes INTEGER NOT NULL CHECK(stderr_bytes >= 0), "
            "last_kind TEXT NOT NULL, last_sha256 TEXT NOT NULL, "
            "final_json TEXT CHECK(final_json IS NULL OR json_valid(final_json)), "
            "refused TEXT, first_at TEXT NOT NULL, last_at TEXT NOT NULL, "
            "attempt INTEGER)"
        )
        _settle(connection)
        return
    # #9124-11: which helper attempt's pieces the row and files belong to, so a
    # later attempt of the same job starts its stream over instead of splicing
    # onto the old attempt's prefix.
    columns = {str(row[1]) for row in connection.execute(
        "PRAGMA table_info(queue_helper_report_inbox)"
    )}
    if "attempt" not in columns:
        connection.execute(
            "ALTER TABLE queue_helper_report_inbox ADD COLUMN attempt INTEGER")
        _settle(connection)


def _ensure_helper_install_tickets(connection) -> None:
    """Queue-only handoff, deleted with the account's original pairing code."""
    if "queue_helper_install_tickets" in _table_names(connection):
        return
    connection.execute("""
        CREATE TABLE queue_helper_install_tickets (
            code_id TEXT PRIMARY KEY NOT NULL REFERENCES pc_pairing_codes(code_id) ON DELETE CASCADE,
            handle_sha256 TEXT NOT NULL UNIQUE CHECK(length(handle_sha256)=64),
            sealed BLOB, failed_at TEXT, connected_at TEXT
        )
    """)
    _settle(connection)


def _ensure_helper_direct_tickets(connection) -> None:
    """Queue-only one-use ticket: an existing link's key without a fresh pairing code."""
    if "queue_helper_direct_tickets" in _table_names(connection):
        return
    connection.execute("""
        CREATE TABLE queue_helper_direct_tickets (
            ticket_id TEXT PRIMARY KEY NOT NULL,
            link_id TEXT NOT NULL REFERENCES pc_device_links(link_id) ON DELETE CASCADE,
            device_tag_sha256 TEXT NOT NULL CHECK(length(device_tag_sha256)=64),
            handle_sha256 TEXT NOT NULL UNIQUE CHECK(length(handle_sha256)=64),
            sealed BLOB, created_at TEXT NOT NULL, expires_at TEXT NOT NULL,
            used_at TEXT, failed_at TEXT, registered_at TEXT
        )
    """)
    _settle(connection)


def _ensure_helper_direct_handoffs(connection) -> None:
    """#9124 A2: one two-round direct-migration attempt per link at a time."""
    if "queue_helper_direct_handoffs" in _table_names(connection):
        return
    connection.execute("""
        CREATE TABLE queue_helper_direct_handoffs (
            handoff_id TEXT PRIMARY KEY NOT NULL,
            link_id TEXT NOT NULL REFERENCES pc_device_links(link_id) ON DELETE CASCADE,
            user_id TEXT NOT NULL,
            device_tag_sha256 TEXT NOT NULL CHECK(length(device_tag_sha256)=64),
            mesh_node_id TEXT NOT NULL,
            stage TEXT NOT NULL,
            first_dispatch_id TEXT NOT NULL UNIQUE,
            second_dispatch_id TEXT UNIQUE,
            pc_public TEXT,
            created_at TEXT NOT NULL, expires_at TEXT NOT NULL, updated_at TEXT NOT NULL,
            failed_at TEXT
        )
    """)
    connection.execute(
        "CREATE UNIQUE INDEX queue_helper_direct_handoffs_in_progress "
        "ON queue_helper_direct_handoffs(link_id) WHERE stage IN ('key','sealed')")
    _settle(connection)


def _ensure_helper_jobs(connection) -> None:
    # #9124 step five, queue-only: the jobs one PC helper may take. One row per job; the
    # claim itself (lease, attempt identity) stays in oracle_mesh_dispatch, so a job has a
    # single claim authority. Kept out of QUEUE_TABLES like the inbox above.
    if "queue_helper_jobs" in _table_names(connection):
        return
    connection.execute(
        "CREATE TABLE queue_helper_jobs ("
        "dispatch_id TEXT PRIMARY KEY NOT NULL "
        "REFERENCES oracle_mesh_dispatch(dispatch_id) ON DELETE CASCADE, "
        "link_id TEXT NOT NULL REFERENCES pc_device_links(link_id) ON DELETE CASCADE, "
        "mesh_node_id TEXT NOT NULL, "
        "state TEXT NOT NULL CHECK(state IN ('assigned', 'leased', 'ended')), "
        "attempt INTEGER NOT NULL DEFAULT 0 CHECK(attempt >= 0), "
        "nonce_sha256 TEXT CHECK(nonce_sha256 IS NULL OR length(nonce_sha256) = 64), "
        "lease_until TEXT, assigned_at TEXT NOT NULL, taken_at TEXT, "
        "CHECK((state = 'leased') = (nonce_sha256 IS NOT NULL AND lease_until IS NOT NULL)"
        " OR state = 'ended'))"
    )
    connection.execute(
        "CREATE INDEX queue_helper_jobs_link ON queue_helper_jobs(link_id, state)"
    )
    _settle(connection)


def _ensure_command_admission_order(connection) -> None:
    # An AUTOINCREMENT key is never reused after an account or dispatch is
    # deleted. Older jobs keep the order the legacy recent list used.
    table = "queue_command_admission"
    connection.execute("SAVEPOINT queue_command_admission_schema")
    try:
        if table not in _table_names(connection):
            connection.execute(
                "CREATE TABLE queue_command_admission ("
                "admission_id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "dispatch_id TEXT NOT NULL UNIQUE "
                "REFERENCES oracle_mesh_dispatch(dispatch_id) ON DELETE CASCADE)"
            )
            connection.execute(
                "INSERT INTO queue_command_admission(dispatch_id) "
                "SELECT dispatch_id FROM oracle_mesh_dispatch WHERE kind='command' "
                "ORDER BY created_at ASC, dispatch_id ASC"
            )
        connection.execute(
            "CREATE TRIGGER IF NOT EXISTS queue_record_command_admission "
            "AFTER INSERT ON oracle_mesh_dispatch WHEN NEW.kind='command' BEGIN "
            "INSERT INTO queue_command_admission(dispatch_id) VALUES (NEW.dispatch_id); END"
        )
    except BaseException:
        connection.execute("ROLLBACK TO SAVEPOINT queue_command_admission_schema")
        connection.execute("RELEASE SAVEPOINT queue_command_admission_schema")
        raise
    connection.execute("RELEASE SAVEPOINT queue_command_admission_schema")


def apply(connection, *, migrations: tuple[str, ...] = QUEUE_MIGRATIONS) -> None:
    texts: dict[str, str] = {}
    for name in migrations:
        path = MIGRATION_DIR / name
        if not path.is_file():
            raise FileNotFoundError("queue migration missing: %s" % path)
        texts[name] = path.read_text(encoding="utf-8")

    _ensure_ledger(connection)
    recorded = _ledger(connection)
    # The pre-ledger deployment owned the first nine migrations. An additive
    # table introduced later (086) must not make those destructive table rebuilds
    # replay on an old database whose ledger has not been backfilled yet.
    legacy_tables = ("oracle_mesh_dispatch", "mesh_device_presence",
                     "pc_pairing_codes", "pc_device_links")
    if not recorded and all(table in _table_names(connection) for table in legacy_tables):
        # Built by the version of this file that had no ledger: the statements have
        # already run here, so replaying them would fail on the first ALTER.
        for name in migrations:
            if name not in QUEUE_MIGRATIONS[:9]:
                continue
            _record(connection, name, _digest(texts[name]))
        recorded = _ledger(connection)
        _settle(connection)

    for name in migrations:
        digest = _digest(texts[name])
        if name in recorded:
            if recorded[name] != digest:
                print(
                    "queue schema drift: %s changed after it was applied; this database"
                    " keeps the version the ledger recorded" % name,
                    file=sys.stderr,
                )
            continue
        try:
            for statement in _statements(texts[name]):
                try:
                    connection.execute(statement)
                except sqlite3.OperationalError as exc:
                    message = str(exc)
                    if _already_satisfied(message):
                        continue
                    if _not_this_database(message):
                        # #7128: one migration file may carry statements for
                        # both databases — the queue skips the statement whose
                        # table the Chat database owns (e.g. padiem_mcp_audit)
                        # instead of failing the whole file.
                        continue
                    raise
            _record(connection, name, digest)
        except Exception:
            # Nothing of this file is left behind, so the next open replays it from the
            # start rather than from its middle.
            _discard(connection)
            raise
        _settle(connection)

    _ensure_background_metadata(connection)
    _ensure_helper_report_inbox(connection)
    _ensure_helper_install_tickets(connection)
    _ensure_helper_direct_tickets(connection)
    _ensure_helper_direct_handoffs(connection)
    _ensure_helper_jobs(connection)
    _ensure_ended_runs(connection)
    _require_shape(connection)
    _ensure_command_admission_order(connection)


def open_queue(path: str):
    """Open (creating if needed) the queue database and its D1-shaped surface."""

    connection = connect(path)
    apply(connection)
    return connection, SqliteD1(connection)

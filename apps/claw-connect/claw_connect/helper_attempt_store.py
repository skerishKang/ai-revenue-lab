"""Durable admission before a PC helper starts a child.

The caller supplies a private local directory and an already authorized
dispatch. An accepted row can resume. Once the start fence commits, the
dispatch can only be observed or settled, even if the child never replied.
"""
from __future__ import annotations

from contextlib import closing, contextmanager
import hashlib
import re
import sqlite3
import time


_DISPATCH_ID = re.compile(r"dsp_[0-9a-f]{32}")
_NONCE = re.compile(r"[0-9a-f]{16,128}")
_RECEIPT_FIELDS = "job_id, request_id, state, accepted_at, started_at, finished_at, exit_code"


def is_helper_attempt_id(value):
    return isinstance(value, str) and _DISPATCH_ID.fullmatch(value) is not None


def _digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class HelperAttemptStore:
    """One row and one irreversible start fence per server dispatch ID."""

    def __init__(self, directory):
        self.path = directory / "helper-attempts.sqlite3"

    @contextmanager
    def _database(self):
        if self.path.is_symlink():
            raise ValueError("private helper attempt database required")
        with closing(sqlite3.connect(self.path, isolation_level="IMMEDIATE")) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA synchronous=FULL")
            db.execute("""
                CREATE TABLE IF NOT EXISTS helper_attempts (
                    job_id TEXT PRIMARY KEY,
                    owner_digest TEXT NOT NULL,
                    nonce_digest TEXT NOT NULL,
                    request_id TEXT NOT NULL,
                    request_fingerprint TEXT NOT NULL,
                    state TEXT NOT NULL,
                    accepted_at REAL NOT NULL,
                    started_at REAL,
                    finished_at REAL,
                    exit_code INTEGER
                )
            """)
            yield db

    def admit(self, dispatch_id, *, nonce, owner, request_id, request_fingerprint, cwd):
        if not is_helper_attempt_id(dispatch_id):
            raise ValueError("invalid helper dispatch ID")
        if not isinstance(nonce, str) or _NONCE.fullmatch(nonce) is None:
            raise ValueError("invalid helper claim nonce")
        identity = (_digest(owner), _digest(nonce), _digest(request_fingerprint + "\0" + cwd))
        with self._database() as db:
            db.execute("""
                INSERT INTO helper_attempts
                    (job_id, owner_digest, nonce_digest, request_fingerprint,
                     request_id, state, accepted_at)
                VALUES (?, ?, ?, ?, ?, 'accepted', ?)
                ON CONFLICT(job_id) DO NOTHING
            """, (dispatch_id, *identity, request_id, time.time()))
            row = db.execute(f"""
                SELECT {_RECEIPT_FIELDS}, owner_digest, nonce_digest, request_fingerprint
                FROM helper_attempts WHERE job_id=?
            """, (dispatch_id,)).fetchone()
            if tuple(row[key] for key in ("owner_digest", "nonce_digest", "request_fingerprint")) != identity:
                raise ValueError("helper attempt identity mismatch")
            receipt = dict(row)
            for field in ("owner_digest", "nonce_digest", "request_fingerprint"):
                del receipt[field]
            return receipt

    def fence_start(self, job_id):
        """Commit before calling the process launcher, across helper processes."""
        with self._database() as db:
            return db.execute("""
                UPDATE helper_attempts SET state='starting'
                WHERE job_id=? AND state='accepted'
            """, (job_id,)).rowcount == 1

    def record_started(self, job_id):
        with self._database() as db:
            if db.execute("""
                UPDATE helper_attempts SET state='running', started_at=?
                WHERE job_id=? AND state='starting'
            """, (time.time(), job_id)).rowcount != 1:
                raise RuntimeError("helper start fence is missing")

    def finish(self, job_id, *, state, exit_code):
        with self._database() as db:
            db.execute("""
                UPDATE helper_attempts SET state=?, exit_code=?, finished_at=?
                WHERE job_id=? AND state='running'
            """, (state, exit_code, time.time(), job_id))

    def get(self, job_id):
        if self.path.exists():
            with self._database() as db:
                row = db.execute(f"SELECT {_RECEIPT_FIELDS} FROM helper_attempts WHERE job_id=?",
                                 (job_id,)).fetchone()
                if row is not None:
                    return dict(row)
        raise KeyError("unknown job")

    def for_owner(self, owner):
        if not isinstance(owner, str) or not self.path.exists():
            return []
        with self._database() as db:
            return [dict(row) for row in db.execute(
                f"SELECT {_RECEIPT_FIELDS} FROM helper_attempts WHERE owner_digest=?",
                (_digest(owner),))]

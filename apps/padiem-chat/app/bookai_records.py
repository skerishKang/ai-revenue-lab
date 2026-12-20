"""COM2 BookAI records API: signed subject, SQLite persistence, protocol v1.

Trash tombstones stay as deleted=1 rows with their original payload so offline
devices can receive the deletion. A permanent purge marker (`purged: true`)
contains no original content and is only a sync signal; expired tombstones and
markers are hard-deleted by the daily purge pass.
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
from datetime import datetime, timezone
from typing import Any, Mapping
from urllib.parse import parse_qs

from starlette.responses import JSONResponse
from starlette.routing import Route

from .auth_validation_cache import account_deletion_allowed_sql
from .com2_hmac import signature_matches, signature_time_error

RECORDS_PATH = "/api/bookai/records"
MAX_BODY_BYTES = 5 * 1024 * 1024
MAX_SAFE_INTEGER = 9007199254740991
_SUBJECT = re.compile(r"sub_[A-Za-z0-9_-]+")
_KINDS = frozenset({"progress", "note", "highlight", "ai_chat"})
_FIELDS = frozenset({"record_id", "book_id", "locator", "kind", "payload", "updated_at", "deleted"})
_COLUMNS = "record_id, book_id, locator, kind, payload, updated_at, deleted"


def _reply(body, status=200):
    return JSONResponse(body, status_code=status, headers={"cache-control": "private, no-store"})


def _error(code, status):
    return _reply({"error": code}, status)


def _integer(value, *, minimum=0):
    return type(value) is int and minimum <= value <= MAX_SAFE_INTEGER


def _reject_constant(value):
    raise ValueError("invalid_json")


def _records(body):
    data = json.loads(body.decode("utf-8"), parse_constant=_reject_constant)
    if not isinstance(data, dict) or set(data) != {"records"} or not isinstance(data["records"], list):
        raise ValueError("invalid_records")
    seen = set()
    for row in data["records"]:
        if not isinstance(row, dict) or set(row) != _FIELDS:
            raise ValueError("invalid_record")
        if any(not isinstance(row[key], str) or not row[key] for key in ("record_id", "book_id", "locator")):
            raise ValueError("invalid_record")
        if not isinstance(row["kind"], str) or row["kind"] not in _KINDS:
            raise ValueError("invalid_record")
        if not isinstance(row["payload"], dict) or not _integer(row["updated_at"]) or type(row["deleted"]) is not bool:
            raise ValueError("invalid_record")
        if row["record_id"] in seen:
            raise ValueError("duplicate_record_id")
        seen.add(row["record_id"])
        if row["payload"].get("purged") is True:
            meta = row["payload"].get("_bookai")
            if not isinstance(meta, dict) or any(
                    not isinstance(meta.get(key), str) or not meta.get(key)
                    for key in ("key", "mode", "slot")):
                raise ValueError("invalid_record")
        # Reject non-UTF-8 lone surrogates before an atomic DB batch starts.
        json.dumps(row, ensure_ascii=False, allow_nan=False).encode("utf-8")
    return data["records"]


def _query(raw):
    query = parse_qs(raw, keep_blank_values=True)
    if set(query) - {"since", "limit"} or any(len(values) != 1 for values in query.values()):
        raise ValueError("invalid_query")
    result = []
    for key, default, minimum in (("since", 0, 0), ("limit", 500, 1)):
        value = query.get(key, [str(default)])[0] or str(default)
        if not re.fullmatch(r"[0-9]{1,16}", value) or not _integer(int(value), minimum=minimum):
            raise ValueError("invalid_query")
        result.append(int(value))
    return tuple(result)


def _purged_payload(payload):
    """Keep only the sync-addressing metadata; never store original content."""
    meta = payload.get("_bookai") if isinstance(payload, dict) else None
    clean = {key: meta[key] for key in ("key", "mode", "slot")
             if isinstance(meta, dict) and isinstance(meta.get(key), str)}
    return {"_bookai": clean, "purged": True}


class BookAIAccountDeleted(RuntimeError):
    """The verified subject was deleted; never retain it in exception text."""


class BookAIRecordsStore:
    """Reuse Chat's D1 facade over its existing COM2 SQLite connection."""

    def __init__(self, db_binding):
        self._db = db_binding

    @staticmethod
    def _require_allowed(results):
        if results[0]["results"][0]["allowed"] != 1:
            raise BookAIAccountDeleted('account_deleted')

    async def list(self, subject, *, since, limit, now=None):
        allowed, values = account_deletion_allowed_sql(subject, now=now)
        # One snapshot prevents the permission read and records read from
        # straddling a committed deletion. No setting can bypass this guard.
        results = await self._db.batch([
            self._db.prepare(f"SELECT {allowed} AS allowed").bind(*values),
            self._db.prepare(
                f"SELECT {_COLUMNS} FROM bookai_records "
                f"WHERE subject=? AND updated_at>? AND {allowed} "
                "ORDER BY updated_at, record_id LIMIT ?"
            ).bind(subject, -1 if since == 0 else since, *values, limit + 1),
        ])
        self._require_allowed(results)
        rows = results[1]["results"]
        more = len(rows) > limit
        selected = rows[:limit]
        records = [
            {**row, "payload": json.loads(row["payload"]), "deleted": bool(row["deleted"])}
            for row in selected
        ]
        return {"records": records, "next_since": records[-1]["updated_at"] if records else since, "more": more}

    async def merge(self, subject, records, *, now=None):
        allowed, values = account_deletion_allowed_sql(subject, now=now)
        statements = [self._db.prepare(f"SELECT {allowed} AS allowed").bind(*values)]
        for row in records:
            # A permanent purge marker replaces the original content with the
            # minimal sync metadata and always stays deleted; the original bytes
            # never enter the database. Ordinary trash tombstones keep payload.
            purged = row["payload"].get("purged") is True
            stored_payload = _purged_payload(row["payload"]) if purged else row["payload"]
            stored_deleted = 1 if purged else int(row["deleted"])
            # The conditional UPSERT is the LWW decision, inside one transaction.
            # Equal timestamps are idempotent: preserve the current row.
            statements.append(self._db.prepare(
                "INSERT INTO bookai_records "
                "(subject, record_id, book_id, locator, kind, payload, updated_at, deleted) "
                f"SELECT ?,?,?,?,?,?,?,? WHERE {allowed} "
                "ON CONFLICT(subject, record_id) DO UPDATE SET "
                "book_id=excluded.book_id, locator=excluded.locator, kind=excluded.kind, "
                "payload=excluded.payload, updated_at=excluded.updated_at, deleted=excluded.deleted "
                "WHERE excluded.updated_at > bookai_records.updated_at"
            ).bind(subject, row["record_id"], row["book_id"], row["locator"], row["kind"],
                   json.dumps(stored_payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")),
                   row["updated_at"], stored_deleted, *values))
            # Read the winner in the SAME transaction, never a pre-read/write race.
            statements.append(self._db.prepare(
                "SELECT updated_at FROM bookai_records WHERE subject=? AND record_id=? "
                f"AND {allowed}"
            ).bind(subject, row["record_id"], *values))
        results = await self._db.batch(statements)
        self._require_allowed(results)
        kept = [
            row["record_id"] for i, row in enumerate(records)
            if results[i * 2 + 2]["results"][0]["updated_at"] > row["updated_at"]
        ]
        return {"accepted": len(records) - len(kept), "kept_newer": kept}


async def _bookai_records_table_exists(binding: Any) -> bool:
    try:
        row = await binding.prepare(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'bookai_records'"
        ).first()
    except Exception:
        return False
    return row is not None


def _changes(outcome: Any) -> int:
    meta = outcome.get("meta") if isinstance(outcome, dict) else getattr(outcome, "meta", None)
    if isinstance(meta, dict):
        try:
            return int(meta.get("changes") or 0)
        except (TypeError, ValueError):
            return 0
    return 0


async def purge_expired_bookai_records(
    binding: Any,
    *,
    retention_days: int = 30,
    batch_size: int = 1000,
    dry_run: bool = False,
    now: datetime | None = None,
) -> dict[str, int]:
    """Hard-delete one bounded batch of BookAI tombstones older than retention.

    The tombstone timestamp is the record's ``updated_at`` (Unix milliseconds):
    when a live record is removed, the client writes the tombstone with the
    deletion time; restoring makes it live again and re-deleting stamps a fresh
    time. No schema change is needed.
    """
    if retention_days < 0:
        raise ValueError("retention_days must not be negative")
    if batch_size < 1:
        raise ValueError("batch_size must be positive")
    if not await _bookai_records_table_exists(binding):
        return {"records": 0}
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    cutoff_ms = int(current.astimezone(timezone.utc).timestamp() * 1000) - retention_days * 86_400_000  # tier-limit-keep: 1 휴지통 30일 보관 기준 시각(밀리초), 등급 한도 아님
    if dry_run:
        row = await binding.prepare(
            "SELECT COUNT(*) AS n FROM bookai_records WHERE deleted = 1 AND updated_at < ?"
        ).bind(cutoff_ms).first()
        count = int(row["n"]) if row is not None and row.get("n") is not None else 0
        return {"records": count}
    outcome = await binding.prepare(
        "DELETE FROM bookai_records WHERE rowid IN ("
        "SELECT rowid FROM bookai_records WHERE deleted = 1 AND updated_at < ? LIMIT ?)"
    ).bind(cutoff_ms, batch_size).run()
    return {"records": _changes(outcome)}


class BookAIRecordsService:
    def __init__(self, *, env: Mapping[str, Any], db_binding, clock=time.time):
        self._secret = env.get("BOOKAI_COM2_SYNC_SECRET", "")
        self._clock = clock
        self.store = BookAIRecordsStore(db_binding)

    async def handle(self, request):
        if request.method not in {"GET", "POST"}:
            return _error("method_not_allowed", 405)
        if not isinstance(self._secret, str) or not self._secret:
            return _error("sync_unavailable", 503)
        subject = request.headers.get("x-bookai-subject", "")
        timestamp = request.headers.get("x-bookai-timestamp", "")
        signature = request.headers.get("x-bookai-signature", "")
        if not _SUBJECT.fullmatch(subject):
            return _error("invalid_app_signature", 401)
        error = signature_time_error(timestamp, signature, now=self._clock())
        if error:
            return _error(error, 401)
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > MAX_BODY_BYTES:
                return _error("request_too_large", 413)
        try:
            query_string = request.scope.get("query_string", b"").decode("ascii")
        except UnicodeDecodeError:
            return _error("invalid_query", 400)
        signed_path = RECORDS_PATH + ("?" + query_string if query_string else "")
        if not signature_matches(secret=self._secret, method=request.method, path=signed_path,
                                 timestamp=timestamp, subject=subject, body=body, signature=signature):
            return _error("invalid_app_signature", 401)
        # Streaming a signed body must not extend its lifetime beyond the
        # deletion marker's access-token plus forwarded-request window.
        error = signature_time_error(timestamp, signature, now=self._clock())
        if error:
            return _error(error, 401)
        try:
            if request.method == "GET":
                if body:
                    return _error("invalid_request", 400)
                since, limit = _query(query_string)
                return _reply(await self.store.list(subject, since=since, limit=limit,
                                                    now=self._clock()))
            if query_string:
                return _error("invalid_query", 400)
            content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if content_type != "application/json":
                return _error("unsupported_media_type", 415)
            records = _records(body)
            return _reply(await self.store.merge(subject, records, now=self._clock()))
        except BookAIAccountDeleted:
            return _error("account_deleted", 401)
        except (ValueError, UnicodeError, RecursionError):
            return _error("invalid_records" if request.method == "POST" else "invalid_query", 400)
        except sqlite3.Error:
            # Preserve the client's durable retry queue without exposing record/SQL values.
            return _error("sync_unavailable", 503)


def install_bookai_records_routes(app, *, env, db_binding, clock=time.time):
    service = BookAIRecordsService(env=env, db_binding=db_binding, clock=clock)
    app.state.bookai_records_service = service
    app.router.routes.insert(0, Route(RECORDS_PATH, service.handle, methods=["GET", "POST"]))
    return service

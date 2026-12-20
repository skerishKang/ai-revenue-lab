"""북AI 30일 휴지통: purged 표식은 원문을 지우고, 하루 정기 비우기는 만료 묘비를 실제로 지운다."""
import asyncio
import hashlib
import hmac
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from app.bookai_records import (
    RECORDS_PATH,
    install_bookai_records_routes,
    purge_expired_bookai_records,
)
from app.d1_sqlite import SqliteD1

NOW = 1793534400
SECRET = "synthetic-bookai-records-trash-key"
META = {"key": "storymemory.userMemories.v1", "mode": "array", "slot": "mem-1"}


def record(updated_at=100, *, deleted=False, payload=None, record_id="bookai-trash-test"):
    return {
        "record_id": record_id,
        "book_id": "bible-web",
        "locator": "bible:web:1CO:3:1",
        "kind": "note",
        "payload": payload if payload is not None else {"_bookai": META, "value": {"id": "mem-1", "body": "original secret"}},
        "updated_at": updated_at,
        "deleted": deleted,
    }


def wire(records):
    return json.dumps({"records": records}, ensure_ascii=False, separators=(",", ":")).encode()


def signed(method, path, body=b"", *, subject="sub_bookai_trash", timestamp=NOW):
    stamp = str(timestamp)
    message = "\n".join((method, path, stamp, subject, hashlib.sha256(body).hexdigest()))
    return {
        "content-type": "application/json",
        "x-bookai-subject": subject,
        "x-bookai-timestamp": stamp,
        "x-bookai-signature": hmac.new(SECRET.encode(), message.encode(), hashlib.sha256).hexdigest(),
    }


@pytest.fixture
def connection(tmp_path):
    conn = sqlite3.connect(tmp_path / "chat.sqlite3", isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    migrations = Path(__file__).resolve().parents[1] / "migrations"
    for name in ("082_bookai_records.sql", "087_auth_validation_cache.sql"):
        conn.executescript((migrations / name).read_text(encoding="utf-8"))
    yield conn
    conn.close()


@pytest.fixture
def api(connection):
    app = Starlette()
    install_bookai_records_routes(
        app, env={"BOOKAI_COM2_SYNC_SECRET": SECRET}, db_binding=SqliteD1(connection), clock=lambda: NOW
    )
    with TestClient(app) as client:
        yield client, connection


def post(client, records, **kwargs):
    body = wire(records)
    return client.post(RECORDS_PATH, content=body, headers=signed("POST", RECORDS_PATH, body, **kwargs))


def get(client, path=RECORDS_PATH, **kwargs):
    return client.get(path, headers=signed("GET", path, **kwargs))


def test_purge_marker_strips_original_content_and_beats_stale_writer(api):
    client, conn = api
    assert post(client, [record(updated_at=100)]).status_code == 200
    purged_payload = {"_bookai": META, "value": {"body": "leaked-if-kept"}, "purged": True}
    assert post(client, [record(updated_at=200, deleted=True, payload=purged_payload)]).json() == {
        "accepted": 1, "kept_newer": []
    }
    row = conn.execute(
        "SELECT payload, deleted FROM bookai_records WHERE record_id=?", ("bookai-trash-test",)
    ).fetchone()
    stored = json.loads(row["payload"])
    assert row["deleted"] == 1
    assert stored == {"_bookai": META, "purged": True}
    assert "leaked-if-kept" not in row["payload"]
    # 늦게 올라온 옛 활성 기록은 purged 표식보다 오래되어 되살아나지 못한다.
    stale = record(updated_at=150, deleted=False)
    assert post(client, [stale]).json() == {"accepted": 0, "kept_newer": ["bookai-trash-test"]}
    fetched = get(client).json()["records"][0]
    assert fetched["deleted"] is True
    assert fetched["payload"] == {"_bookai": META, "purged": True}


def test_purge_marker_requires_bookai_addressing_metadata(api):
    client, _ = api
    bad = record(updated_at=200, deleted=True, payload={"purged": True, "value": {"body": "x"}})
    response = post(client, [bad])
    assert response.status_code == 400


def _seed_row(conn, record_id, updated_at, deleted, payload=None, subject="sub_bookai_trash"):
    conn.execute(
        "INSERT INTO bookai_records (subject, record_id, book_id, locator, kind, payload, updated_at, deleted) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (subject, record_id, "bible-web", "bible:web:1CO:3:1", "note",
         json.dumps(payload if payload is not None else {"_bookai": META, "value": {"id": record_id}}, ensure_ascii=False),
         updated_at, deleted),
    )


def test_expired_trash_purge_hard_deletes_only_old_tombstones_with_clock(connection):
    d1 = SqliteD1(connection)
    now = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
    cutoff_ms = int(now.timestamp() * 1000) - 30 * 86_400_000
    _seed_row(connection, "live-old", 1, 0)
    _seed_row(connection, "trash-old", cutoff_ms - 1, 1)
    _seed_row(connection, "trash-boundary", cutoff_ms, 1)
    _seed_row(connection, "trash-recent", cutoff_ms + 1, 1)
    _seed_row(connection, "purged-old", cutoff_ms - 10, 1, {"_bookai": META, "purged": True})
    _seed_row(connection, "trash-other-subject", cutoff_ms - 1, 1, subject="sub_other")

    dry = asyncio.run(purge_expired_bookai_records(d1, retention_days=30, dry_run=True, now=now))
    assert dry == {"records": 3}
    assert connection.execute("SELECT count(*) FROM bookai_records").fetchone()[0] == 6

    result = asyncio.run(
        purge_expired_bookai_records(d1, retention_days=30, batch_size=2, now=now)
    )
    assert result == {"records": 2}
    left = {r["record_id"] for r in connection.execute("SELECT record_id FROM bookai_records")}
    assert left == {"live-old", "trash-boundary", "trash-recent", "trash-other-subject"}

    rest = asyncio.run(
        purge_expired_bookai_records(d1, retention_days=30, batch_size=10, now=now)
    )
    assert rest == {"records": 1}
    left = {r["record_id"] for r in connection.execute("SELECT record_id FROM bookai_records")}
    assert left == {"live-old", "trash-boundary", "trash-recent"}


def test_expired_trash_purge_without_table_is_a_noop(tmp_path):
    conn = sqlite3.connect(tmp_path / "empty.sqlite3", isolation_level=None)
    try:
        result = asyncio.run(
            purge_expired_bookai_records(SqliteD1(conn), retention_days=30, now=datetime.now(timezone.utc))
        )
        assert result == {"records": 0}
    finally:
        conn.close()

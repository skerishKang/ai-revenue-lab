import asyncio
from contextlib import closing
from pathlib import Path
import sqlite3

import pytest
from starlette.testclient import TestClient

from app.factory import create_app
from app.pilot.call_ledger_admin import LIST_PATH
from app.pilot.call_ledger_store import CallLedgerStore, MAX_PAGE_LIMIT
from padiem_ai_core.tier_limits import MEMBER_LIMITS

LEDGER_ROUTE = "/api/pilot" + LIST_PATH


class LedgerStatement:
    def __init__(self, connection, sql):
        self.connection, self.sql = connection, sql
        self.values = ()

    def bind(self, *values):
        self.values = values
        return self

    def all(self):
        rows = self.connection.execute(self.sql, self.values).fetchall()
        return {"results": [dict(row) for row in rows]}

    def first(self):
        row = self.connection.execute(self.sql, self.values).fetchone()
        return dict(row) if row is not None else None


class LedgerDatabase:
    def __init__(self, connection):
        self.connection = connection

    def prepare(self, sql):
        return LedgerStatement(self.connection, sql)


def test_proven_ledger_client_reads_past_a_page_and_keeps_tied_and_legacy_rows(monkeypatch):
    ids = [f"b14call_fixture{i:04}" for i in range(MAX_PAGE_LIMIT * 2 + 7)]
    migrations = Path(__file__).resolve().parents[1] / "migrations"
    stamp = "2026-11-01T12:00:00Z"
    with closing(sqlite3.connect(":memory:", check_same_thread=False)) as db:
        db.row_factory = sqlite3.Row
        for path in sorted(migrations.glob("*.sql")):
            db.executescript(path.read_text(encoding="utf-8"))
        db.executemany(
            "INSERT INTO b14_model_call(log_id, request_id, product, origin_source, protocol, "
            "outcome, started_at, latency_source, token_source, cost_basis) "
            "VALUES (?, 'fixture', 'chat', 'unknown', 'unknown', 'success', ?, 'unknown', 'missing', 'unknown')",
            ((id_, stamp if index >= MAX_PAGE_LIMIT else None) for index, id_ in enumerate(ids)),
        )
        app = create_app()
        store = CallLedgerStore(LedgerDatabase(db))
        app.state.call_ledger_store = store
        with TestClient(app) as client:
            query = {"limit": MAX_PAGE_LIMIT, "product": "chat"}
            seen = []
            for size in (MAX_PAGE_LIMIT, MAX_PAGE_LIMIT, 7):
                page = client.get(LEDGER_ROUTE, params=query)
                assert page.status_code == 200
                body = page.json()
                assert body["total"] == len(ids)
                assert len(body["calls"]) == size
                seen.extend(row["log_id"] for row in body["calls"])
                query["before"] = body["next_cursor"]
            assert query["before"] is None
            unbounded = client.get(LEDGER_ROUTE, params={"limit": MAX_PAGE_LIMIT + 1})
            assert unbounded.status_code == 200
            assert len(unbounded.json()["calls"]) == MAX_PAGE_LIMIT + 1
            assert client.get(LEDGER_ROUTE, params={"limit": 0}).status_code == 422
            assert client.get(LEDGER_ROUTE, params={"before": "malformed"}).status_code == 422
            monkeypatch.setattr(
                "app.pilot.call_ledger_admin.limits_for_admin",
                lambda _value: MEMBER_LIMITS,
            )
            assert client.get(
                LEDGER_ROUTE, params={"limit": MAX_PAGE_LIMIT + 1}
            ).status_code == 422
        assert len(asyncio.run(store.list_calls(limit=MAX_PAGE_LIMIT + 1))) == MAX_PAGE_LIMIT
    assert seen == ids[::-1]


@pytest.mark.no_b14_service_proof
def test_an_unproven_caller_keeps_the_existing_denial_before_an_uncapped_read():
    app = create_app()
    with TestClient(app) as client:
        response = client.get(LEDGER_ROUTE, params={"limit": MAX_PAGE_LIMIT + 1})
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "b14_service_proof_required"

"""Unfinished PC dispatches are the three active states, not 'everything but two'.

#261226: the state filter used ``NOT IN ('done','failed')``, so SQLite walked every
row of the owner through the user index. The filter now names the three active
states the store itself writes, and the plan uses the state index.
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

import pytest

import app.history_mesh_in_flight as in_flight
from _support.connector_retention_rig import OWNER, open_host

NONCE = hashlib.sha256(b"nonce").hexdigest()
STAMP = "2026-01-01T00:00:00.000Z"
FUTURE = "2099-01-01T00:00:00.000Z"
CHAT_APP = Path(__file__).resolve().parents[1] / "app"


@pytest.fixture
def host(tmp_path):
    opened = open_host(tmp_path)
    try:
        yield opened
    finally:
        opened.connection.close()


def _row(host, number: int, state: str, *, created_at: str, user_id: str = OWNER,
         nonce: str | None = None, claimed_until: str | None = None) -> str:
    dispatch_id = "dsp_" + format(number, "032x")
    host.connection.execute(
        "INSERT INTO oracle_mesh_dispatch (dispatch_id, user_id, run_id, command_id, "
        "tool_request_ref, request_id, revision_ref, request_fingerprint, account_ref, "
        "workspace_ref, device_id, node_ref, root_ref, path_relative, file_path, state, "
        "expires_at, created_at, kind, command_text, nonce_sha256, claimed_until, read_only) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'command','echo',?,?,0)",
        (dispatch_id, user_id, "run-" + format(number, "032x"), "cmd-%d" % number,
         "tool-%d" % number, "req-%d" % number, "rev-%d" % number, "f" * 64, "account-1",
         "ws-1", "device-1", "node-1", "root", "relative", "path", state,
         FUTURE, created_at, nonce, claimed_until))
    return dispatch_id


def test_five_states_in_one_table_keep_the_same_rows_and_order(host):
    unfinished = [
        _row(host, 1, "pending", created_at="2026-01-01T00:00:01.000Z"),
        _row(host, 2, "received", created_at="2026-01-01T00:00:02.000Z", nonce=NONCE),
        _row(host, 3, "store_failed", created_at="2026-01-01T00:00:03.000Z", nonce=NONCE,
             claimed_until=FUTURE),
    ]
    _row(host, 4, "done", created_at="2026-01-01T00:00:04.000Z", nonce=NONCE)
    _row(host, 5, "failed", created_at="2026-01-01T00:00:05.000Z", nonce=NONCE)

    answer = _answer(host)

    assert answer["complete"] is True
    assert [row["dispatch_id"] for row in answer["dispatches"]] == unfinished


def test_a_long_unfinished_list_pages_in_the_same_order(host):
    ids = []
    for number in range(1, 507):
        state = "pending" if number % 3 == 0 else ("received" if number % 3 == 1 else "store_failed")
        created = "2026-01-01T00:%02d:%02d.000Z" % (number // 60, number % 60)
        ids.append(_row(host, number, state, created_at=created,
                        nonce=NONCE if state != "pending" else None))
    _row(host, 900, "done", created_at="2026-01-01T00:00:01.000Z", nonce=NONCE)

    answer = _answer(host)

    assert answer["complete"] is True
    assert [row["dispatch_id"] for row in answer["dispatches"]] == ids


def _answer(host):
    import asyncio
    return asyncio.run(asyncio.wait_for(
        host.store.oracle_mesh_owner_in_flight(user_id=OWNER), 15))


def _states_in_where() -> set[str]:
    return set(re.findall(r"'([a-z_]+)'", in_flight._IN_FLIGHT_WHERE.split("state IN", 1)[1]
                          .split(")", 1)[0]))


def _all_dispatch_states() -> set[str]:
    """The state names the engine accepts for a dispatch row, read from its gauge."""
    text = (CHAT_APP / "oracle_mesh_engine_files.py").read_text(encoding="utf-8")
    match = re.search(r"state not in \{([^}]*)\}", text)
    assert match, "the dispatch state list moved; revisit this test"
    return set(re.findall(r'"([a-z_]+)"', match.group(1)))


def test_the_unfinished_filter_is_the_state_table_minus_the_two_final_states():
    full = _all_dispatch_states()
    assert full == {"pending", "received", "store_failed", "done", "failed"}
    assert _states_in_where() == full - {"done", "failed"}


def _plan(host, sql, values):
    plan = host.connection.execute("EXPLAIN QUERY PLAN " + sql, values).fetchall()
    return " | ".join(str(row[3]) for row in plan)


def test_both_in_flight_pages_search_by_the_state_index(host):
    now = "2026-01-01T00:00:00.000Z"
    first = _plan(host, in_flight._IN_FLIGHT_FIRST_SQL,
                  (OWNER, now, now, in_flight.IN_FLIGHT_PAGE_ROWS))
    nxt = _plan(host, in_flight._IN_FLIGHT_NEXT_SQL,
                (OWNER, now, now, now, now, "dsp_" + "0" * 32, in_flight.IN_FLIGHT_PAGE_ROWS))
    assert "idx_oracle_mesh_dispatch_state_expiry" in first
    assert "idx_oracle_mesh_dispatch_state_expiry" in nxt

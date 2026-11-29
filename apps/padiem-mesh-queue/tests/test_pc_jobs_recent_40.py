"""#40 — the queue answers "this owner's newest command rows on one PC" for pc_jobs_recent.

Read-only over the dispatch table: it selects no output, command text or nonce, and it
never reaches another owner or another PC.
"""
from __future__ import annotations

import asyncio
import datetime
import pathlib
import sys

import pytest

QUEUE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(QUEUE.parents[1] / "apps" / "padiem-chat"))
sys.path.insert(0, str(QUEUE))

import schema  # noqa: E402
from app.d1_sqlite import SqliteD1, connect  # noqa: E402
from app.history import HistoryError  # noqa: E402
from background_history import QueueHistoryStore  # noqa: E402
from service import _forwarded_run_ownership  # noqa: E402

USER = "usr_" + "b" * 32
OTHER_USER = "usr_" + "c" * 32
DEVICE = "dev_" + "d" * 24
OTHER_DEVICE = "dev_" + "e" * 24


def _expires(minutes=15):
    moment = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=minutes)
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _arguments(*, user_id=USER, device_id=DEVICE, kind="command", n=1):
    return {
        "user_id": user_id,
        "run_id": "run_" + f"{n:032x}",
        "command_id": "cmd_" + f"{n:032x}",
        "tool_request_ref": "treq_" + "d" * 32,
        "request_id": "oreq_" + f"{n:032x}",
        "revision_ref": "rev_" + "f" * 32,
        "evidence_ref": None,
        "request_fingerprint": "f" * 64,
        "account_ref": "acct_1",
        "workspace_ref": "ws_" + "1" * 32,
        "device_id": device_id,
        "binding_ref": "bind_1",
        "node_ref": "node_ABC",
        "root_ref": "C:",
        "path_relative": "Windows/win.ini",
        "file_path": "C:/Windows/win.ini",
        "expires_at": _expires(),
        "kind": kind,
        "command_text": "echo sample" if kind == "command" else None,
    }


@pytest.fixture
def database(tmp_path):
    connection = connect(str(tmp_path / "queue.sqlite3"))
    schema.apply(connection)
    yield connection
    connection.close()


def _store(connection):
    return QueueHistoryStore(SqliteD1(connection), run_ownership=_forwarded_run_ownership)


def _list(store, **kwargs):
    kwargs.setdefault("user_id", USER)
    kwargs.setdefault("device_id", DEVICE)
    kwargs.setdefault("limit", 10)
    return asyncio.run(store.list_recent_pc_command_dispatches(**kwargs))


def test_lists_only_this_owners_command_rows_on_this_pc(database):
    store = _store(database)

    async def seed():
        mine = await store.create_oracle_mesh_dispatch(**_arguments(n=1))
        await store.create_oracle_mesh_dispatch(**_arguments(n=2, kind="read"))
        await store.create_oracle_mesh_dispatch(**_arguments(n=3, device_id=OTHER_DEVICE))
        await store.create_oracle_mesh_dispatch(**_arguments(n=4, user_id=OTHER_USER))
        return mine["dispatch_id"]

    mine = asyncio.run(seed())
    rows = _list(store)
    assert [row["dispatch_id"] for row in rows] == [mine]
    assert rows[0]["device_id"] == DEVICE


def test_rows_expose_state_and_size_but_no_output_command_text_or_nonce(database):
    store = _store(database)

    async def seed():
        created = await store.create_oracle_mesh_dispatch(**_arguments(n=1))
        await store.claim_oracle_mesh_dispatch(dispatch_id=created["dispatch_id"],
                                               nonce_sha256="n" * 64)
        return created["dispatch_id"]

    dispatch_id = asyncio.run(seed())
    (row,) = _list(store)
    assert set(row) == {"dispatch_id", "device_id", "state", "termination", "exit_code",
                        "has_output", "result_bytes", "claimed", "expired",
                        "created_at", "expires_at"}
    assert row["dispatch_id"] == dispatch_id
    assert row["claimed"] is True and row["expired"] is False
    assert row["has_output"] is False and row["result_bytes"] is None


def test_unclaimed_pending_does_not_expire_before_first_claim(database):
    store = _store(database)

    async def seed():
        created = await store.create_oracle_mesh_dispatch(**_arguments(n=1))
        database.execute("UPDATE oracle_mesh_dispatch SET expires_at=? WHERE dispatch_id=?",
                         ("2000-01-01T00:00:00.000Z", created["dispatch_id"]))

    asyncio.run(seed())
    (row,) = _list(store)
    assert row["expired"] is False and row["claimed"] is False


def test_limit_keeps_the_newest_rows_first(database):
    store = _store(database)

    async def seed():
        ids = []
        for n in range(1, 6):
            created = await store.create_oracle_mesh_dispatch(**_arguments(n=n))
            database.execute("UPDATE oracle_mesh_dispatch SET created_at=? WHERE dispatch_id=?",
                             (f"2026-11-0{n}T00:00:00.000Z", created["dispatch_id"]))
            ids.append(created["dispatch_id"])
        return ids

    ids = asyncio.run(seed())
    rows = _list(store, limit=2)
    assert [row["dispatch_id"] for row in rows] == [ids[4], ids[3]]


def test_empty_when_nothing_matches(database):
    assert _list(_store(database)) == []


def test_accepts_the_technical_bound_of_two_hundred(database):
    """관리자 목록 요청이 넘기는 200은 받는다 — 제품 상한이 아니라 읽기 보호."""
    store = _store(database)
    asyncio.run(store.create_oracle_mesh_dispatch(**_arguments(n=1)))
    assert len(_list(store, limit=200)) == 1


@pytest.mark.parametrize("kwargs", [
    {"user_id": ""}, {"device_id": None}, {"limit": 0}, {"limit": 201}, {"limit": True},
    {"limit": "3"},
])
def test_rejects_bad_arguments_before_querying(database, kwargs):
    with pytest.raises(HistoryError):
        _list(_store(database), **kwargs)

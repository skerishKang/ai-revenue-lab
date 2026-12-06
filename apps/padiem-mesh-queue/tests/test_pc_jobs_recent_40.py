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


def test_legacy_commands_get_admission_order_once(database):
    # Model a queue file written by the previous release before applying the
    # new schema. Only this test database contains these tables.
    database.execute("DROP TRIGGER queue_record_command_admission")
    database.execute("DROP TABLE queue_command_admission")
    store = _store(database)

    async def seed():
        first = await store.create_oracle_mesh_dispatch(**_arguments(n=1))
        second = await store.create_oracle_mesh_dispatch(**_arguments(n=2))
        await store.create_oracle_mesh_dispatch(**_arguments(n=3, kind="read"))
        database.execute("UPDATE oracle_mesh_dispatch SET created_at=? WHERE dispatch_id=?",
                         ("2026-11-02T00:00:00.000Z", first["dispatch_id"]))
        database.execute("UPDATE oracle_mesh_dispatch SET created_at=? WHERE dispatch_id=?",
                         ("2026-11-01T00:00:00.000Z", second["dispatch_id"]))
        return first["dispatch_id"], second["dispatch_id"]

    ids = asyncio.run(seed())
    schema.apply(database)
    schema.apply(database)
    result = asyncio.run(store.page_recent_pc_command_dispatches(
        user_id=USER, device_id=DEVICE, limit=10,
    ))
    assert [row["dispatch_id"] for row in result["rows"]] == list(ids)
    assert result["has_more"] is False
    assert database.execute("SELECT count(*) FROM queue_command_admission").fetchone()[0] == 2


def test_admin_follows_cursor_past_200_while_same_time_jobs_arrive(database, tmp_path, monkeypatch):
    from types import SimpleNamespace

    import httpx

    from app.mcp_gateway_shell import execute_pc_jobs_recent, normalize_pc_jobs_recent_arguments
    from app.queue_store_proxy import QueueForwardingHistoryStore, QueueStoreClient
    from service import create_app

    async def admin(*, user_id):
        return user_id == USER

    monkeypatch.setattr("app.platform_admin_authority.platform_authority_for",
                        lambda request: SimpleNamespace(is_global_model_admin=admin))

    queue = create_app(
        connection=database, channel_secret="fixture-mesh-channel-proof",
        service_secret="fixture-queue-service-proof", legacy_map_lane=False,
        output_directory=str(tmp_path / "outputs"),
    )
    client = QueueStoreClient(
        origin="https://queue.invalid", service_secret="fixture-queue-service-proof",
        client_factory=lambda **kwargs: httpx.AsyncClient(transport=httpx.ASGITransport(app=queue), **kwargs),
    )
    store = queue.state.history_store
    history = QueueForwardingHistoryStore(store, client)
    identity = {"user_id": USER, "device_id": DEVICE, "token_id": "fixture-token"}
    owned = set()

    async def owns(*, identity: dict, job_id: str):
        assert identity["token_id"] == "fixture-token"
        assert identity["user_id"] == USER and identity["device_id"] == DEVICE
        return job_id in owned

    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        history_store=history, mcp_gateway_store=SimpleNamespace(owns_job_receipt=owns),
        settings=SimpleNamespace(session_secret="fixture-session-secret-for-recent-cursor"),
    )))

    async def job(n, **scope):
        created = await store.create_oracle_mesh_dispatch(**_arguments(n=n, **scope))
        job_id = created["dispatch_id"]
        database.execute("UPDATE oracle_mesh_dispatch SET created_at=? WHERE dispatch_id=?",
                         ("2026-11-01T00:00:00.000Z", job_id))
        return job_id

    async def run():
        async with asyncio.timeout(35):
            originals = [await job(n) for n in range(1, 431)]
            hidden = set(originals[::19])
            owned.update(set(originals) - hidden)
            # The receipt set cannot override the queue's scope predicate.
            owned.add(await job(431, user_id=OTHER_USER))
            owned.add(await job(432, device_id=OTHER_DEVICE))

            async def page(cursor=None):
                arguments = {"limit": 500}
                if cursor is not None:
                    arguments["cursor"] = cursor
                return await execute_pc_jobs_recent(
                    request, identity=identity, arguments=normalize_pc_jobs_recent_arguments(arguments),
                )

            first = await page()
            assert first["status"] == "completed" and first["eof"] is False
            assert 0 < len(first["jobs"]) <= 200
            received = [row["job_id"] for row in first["jobs"]]
            newer = await job(433)
            owned.add(newer)
            cursor = first["next_cursor"]
            for _ in range(4):
                next_page = await page(cursor)
                assert next_page["status"] == "completed"
                received.extend(row["job_id"] for row in next_page["jobs"])
                if next_page["eof"]:
                    assert next_page["next_cursor"] is None
                    assert next_page["total"] == len(received)
                    break
                assert next_page["next_cursor"] != cursor
                cursor = next_page["next_cursor"]
            else:
                pytest.fail("recent job pagination never reached EOF")

            assert len(received) > 200 and len(received) == len(set(received))
            assert received == [job_id for job_id in reversed(originals) if job_id not in hidden]
            assert (await page())["jobs"][0]["job_id"] == newer

    asyncio.run(run())


def test_new_admissions_do_not_reuse_deleted_order(database):
    store = _store(database)

    async def run():
        oldest = await store.create_oracle_mesh_dispatch(**_arguments(n=1))
        newest = await store.create_oracle_mesh_dispatch(**_arguments(n=2))
        first = await store.page_recent_pc_command_dispatches(user_id=USER, device_id=DEVICE, limit=1)
        assert first["has_more"] and first["rows"][0]["dispatch_id"] == newest["dispatch_id"]
        before = first["rows"][0]["admission_id"]
        database.execute("DELETE FROM oracle_mesh_dispatch WHERE dispatch_id=?", (newest["dispatch_id"],))
        newer = await store.create_oracle_mesh_dispatch(**_arguments(n=3))
        fresh = await store.page_recent_pc_command_dispatches(user_id=USER, device_id=DEVICE, limit=1)
        assert fresh["rows"][0]["dispatch_id"] == newer["dispatch_id"]
        assert fresh["rows"][0]["admission_id"] > before
        rest = await store.page_recent_pc_command_dispatches(
            user_id=USER, device_id=DEVICE, limit=1, before=before,
        )
        assert rest["rows"][0]["dispatch_id"] == oldest["dispatch_id"] and rest["has_more"] is False

    asyncio.run(run())

def test_same_time_legacy_rows_keep_the_dispatch_id_order(database):
    """같은 시각이면 작업 ID로 — 이관된 순서가 기존 첫 페이지와 같다."""
    database.execute("DROP TRIGGER queue_record_command_admission")
    database.execute("DROP TABLE queue_command_admission")
    store = _store(database)

    async def seed():
        first = await store.create_oracle_mesh_dispatch(**_arguments(n=1))
        second = await store.create_oracle_mesh_dispatch(**_arguments(n=2))
        stamp = "2026-11-01T00:00:00.000Z"
        database.execute(
            "UPDATE oracle_mesh_dispatch SET created_at=? WHERE dispatch_id IN (?,?)",
            (stamp, first["dispatch_id"], second["dispatch_id"]),
        )
        return first["dispatch_id"], second["dispatch_id"]

    first, second = asyncio.run(seed())
    schema.apply(database)
    page = asyncio.run(store.page_recent_pc_command_dispatches(
        user_id=USER, device_id=DEVICE, limit=1,
    ))
    expected = sorted([first, second], reverse=True)
    assert page["rows"][0]["dispatch_id"] == expected[0]
    assert page["has_more"] is True
    rest = asyncio.run(store.page_recent_pc_command_dispatches(
        user_id=USER, device_id=DEVICE, limit=1,
        before=page["rows"][0]["admission_id"],
    ))
    assert [row["dispatch_id"] for row in rest["rows"]] == [expected[1]]
    assert rest["has_more"] is False

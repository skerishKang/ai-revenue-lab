"""PC 기록이 Chat DB 로 새는 나머지 길: 전달 목록, 계정 해석기, 스위치 없는 운영 호스트."""
from __future__ import annotations

import asyncio
import inspect
import logging
import os
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _support.pc_table_reach import dispatch_names, pc_table_methods, reachable  # noqa: E402
from app import pc_store_guard as guard  # noqa: E402
from app import queue_store_proxy as proxy  # noqa: E402
from app.account_ref_resolver import AccountRefResolver  # noqa: E402
from app.d1_sqlite import SqliteD1  # noqa: E402
from app.history import D1HistoryStore  # noqa: E402
from app.pc_device_pairing_store import D1PcPairingStore, PcPairingError  # noqa: E402
from app.pc_queue_host_switch import UnconfiguredQueueClient, refuse_unswitched_host  # noqa: E402

run = asyncio.run
SETTLE = "settle_unredeliverable_oracle_mesh_claims"


# --- 1. 전달 목록 -----------------------------------------------------------------

def _answered_by_the_queue():
    own = {name for name in vars(proxy.QueueForwardingHistoryStore) if not name.startswith("_")}
    return proxy.QUEUE_DISPATCH_METHODS | proxy.QUEUE_INTERNAL_DISPATCH_METHODS | own


def _leaks(store):
    return {name: sorted(tables) for name, tables in pc_table_methods(store).items()
            if name not in _answered_by_the_queue()}


def test_every_store_method_on_a_pc_table_is_forwarded():
    assert _leaks(D1HistoryStore) == {}, (
        "이 메서드는 큐 전용 표를 쓰는데 전달 목록에 없어 Chat DB 로 간다: "
        "queue_store_proxy.QUEUE_DISPATCH_METHODS 와 큐 internal_store 에 함께 넣는다")


def test_the_extraction_sees_the_known_pc_methods():
    """추출이 빈 답으로 통과하지 않는다: 이미 전달하는 저장소 메서드를 스스로 찾아낸다."""
    found = pc_table_methods(D1HistoryStore)
    on_store = {name for name in proxy.QUEUE_DISPATCH_METHODS if hasattr(D1HistoryStore, name)}
    assert len(on_store) >= 15
    assert on_store - set(found) == set()
    assert SETTLE in found
    assert found["consume_oracle_mesh_dispatch"] >= {"oracle_mesh_dispatch", "oracle_mesh_result_attempts"}


def test_names_asked_of_the_queue_are_really_forwarded():
    functions = set()
    for name in dir(D1HistoryStore):
        functions |= reachable(D1HistoryStore, name)[0]
    asked = set().union(*(dispatch_names(function) for function in functions))
    assert asked
    assert asked <= _answered_by_the_queue()


def test_stream_methods_hand_the_queue_lookup_to_their_helpers():
    for name in ("store_oracle_mesh_stream_bytes", "read_oracle_mesh_stream_bytes"):
        source = inspect.getsource(getattr(D1HistoryStore, name))
        assert "mesh_stream(self._dispatch, " in source


_LEAK_SQL = "SELECT 1 FROM pc_search_cursor WHERE owner=?"


async def _leaking_helper(store):
    return await store._first("SELECT 1 FROM oracle_mesh_result_attempts")


class _Leaky(D1HistoryStore):
    async def leaks_in_place(self):
        return await self._first(f"SELECT state FROM oracle_mesh_dispatch WHERE run_id={'?'}", "r")

    async def leaks_by_constant(self):
        return await self._first(_LEAK_SQL, "o")

    async def leaks_by_helper(self):
        return await _leaking_helper(self)

    async def leaks_by_another_method(self):
        return await self.get_oracle_mesh_run_open_state(user_id="u", run_id="r")

    async def leaks_by_name(self):
        return await getattr(self, "oracle_mesh_lane_status")()

    async def asks_the_queue(self):
        return await self._dispatch("oracle_mesh_lane_status")


def test_a_new_method_missing_from_the_list_is_caught_however_it_reaches_the_table():
    assert set(_leaks(_Leaky)) == {
        "leaks_in_place", "leaks_by_constant", "leaks_by_helper",
        "leaks_by_another_method", "leaks_by_name"}


@pytest.mark.parametrize("name", ["get_oracle_mesh_dispatch_pin", "oracle_mesh_owner_in_flight", SETTLE])
def test_dropping_a_name_from_the_lists_fails_the_check(monkeypatch, name):
    for listed in ("QUEUE_DISPATCH_METHODS", "QUEUE_INTERNAL_DISPATCH_METHODS"):
        monkeypatch.setattr(proxy, listed, getattr(proxy, listed) - {name})
    assert name in _leaks(D1HistoryStore)


class _Inner:
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        if name.startswith("_") or name == "set_dispatch_authority":
            raise AttributeError(name)

        async def answer(**arguments):
            self.calls.append((name, arguments))
            return name
        return answer


def test_a_queue_internal_method_never_reaches_the_chat_store(caplog):
    inner = _Inner()
    store = proxy.QueueForwardingHistoryStore(inner, UnconfiguredQueueClient())
    with caplog.at_level(logging.WARNING, logger=guard.__name__), pytest.raises(guard.PcStoreMisrouted):
        run(getattr(store, SETTLE)())
    assert inner.calls == []
    assert f"operation={SETTLE}" in caplog.text


def test_conversation_methods_still_go_to_the_chat_store():
    inner = _Inner()
    store = proxy.QueueForwardingHistoryStore(inner, UnconfiguredQueueClient())
    assert run(store.get_conversation(user_id="u")) == "get_conversation"
    assert inner.calls == [("get_conversation", {"user_id": "u"})]


# --- 2. 계정 id 해석기 --------------------------------------------------------------

def _accounts():
    connection = sqlite3.connect(":memory:", check_same_thread=False)
    connection.execute("CREATE TABLE users (id TEXT, email TEXT)")
    connection.execute("INSERT INTO users VALUES ('user_1', 'Person@Example.invalid')")
    return D1PcPairingStore(SqliteD1(connection))


def _answer(resolver, target):
    try:
        return "ok", run(resolver.resolve_account_ref(target=target))
    except Exception as exc:
        return type(exc), str(exc)


@pytest.mark.parametrize("target", [
    "user_1", " user_1 ", "person@example.invalid", "nobody@example.invalid", "", "   ", None, 7, "x" * 321])
def test_the_narrow_resolver_answers_exactly_like_the_store(target):
    store = _accounts()
    assert _answer(AccountRefResolver(store), target) == _answer(store, target)


def test_unknown_is_none_and_a_broken_lookup_is_not_swallowed():
    resolver = AccountRefResolver(_accounts())
    assert run(resolver.resolve_account_ref(target="nobody")) is None
    with pytest.raises(PcPairingError):
        run(resolver.resolve_account_ref(target=""))
    with pytest.raises(sqlite3.OperationalError):
        run(AccountRefResolver(D1PcPairingStore(SqliteD1(sqlite3.connect(":memory:"))))
            .resolve_account_ref(target="user_1"))


def test_the_resolver_opens_no_pc_method():
    resolver = AccountRefResolver(_accounts())
    assert [name for name in dir(resolver) if not name.startswith("_")] == ["resolve_account_ref"]
    for name in proxy.QUEUE_PAIRING_METHODS - {"resolve_account_ref"}:
        assert not hasattr(resolver, name), name
    assert not hasattr(resolver, "__dict__")


# --- 3. 스위치 없는 운영 호스트 --------------------------------------------------------

@pytest.fixture
def host(tmp_path, monkeypatch):
    for name in tuple(os.environ):
        if name.startswith(("PADIEM_", "PC_", "MESH_", "B14_")):
            monkeypatch.delenv(name)
    for name, value in {
        "PADIEM_CHAT_CPYTHON_HOST": "1", "PADIEM_CHAT_RUNTIME_MODE": "mock",
        "PADIEM_CHAT_AUTH_MODE": "off", "PADIEM_CHAT_WEB_PROVIDER": "off",
        "PADIEM_CHAT_PUBLIC_BASE_URL": "https://chat.example.invalid",
        "PADIEM_CHAT_SESSION_SECRET": "test-local-secret-0123456789abcdef",
        "PADIEM_CHAT_LOOP_STALL_WATCHDOG": "off",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("PADIEM_CHAT_LOCAL_DATA_DIR", str(tmp_path))
    return monkeypatch


def _set(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("PC_QUEUE_BACKEND", raising=False)
    else:
        monkeypatch.setenv("PC_QUEUE_BACKEND", value)


@pytest.mark.parametrize("value,reason", [
    (None, "missing"), ("", "missing"), ("com-2-typo", "unknown"), ("d1", "d1")])
def test_an_unswitched_production_host_starts_with_pc_in_check_failure(host, caplog, value, reason):
    from app.local_cpython import build_app
    _set(host, value)
    with caplog.at_level(logging.INFO):
        app = build_app()
    assert f"pc_queue_switch_refused reason={reason} pc=check_failed" in caplog.text
    if reason == "unknown":
        assert value not in caplog.text
    state = app.state
    assert isinstance(state.pc_device_pairing_store, proxy.QueueBackedPairingStore)
    assert isinstance(state.mesh_device_presence_store, proxy.QueueBackedPresenceStore)
    assert isinstance(state.mesh_device_drive_store, proxy.QueueBackedDriveStore)
    assert isinstance(state.history_store, proxy.QueueForwardingHistoryStore)
    caplog.clear()
    for call in (state.pc_device_pairing_store.list_links(user_id="u"),
                 state.mesh_device_presence_store.load(device_id="d"),
                 state.history_store.oracle_mesh_lane_status()):
        with pytest.raises(proxy.QueueUnavailable):
            run(call)
    # Chat DB 의 표까지 내려가서 막힌 것이 아니라 그 앞에서 멈췄다.
    assert "pc_store_misrouted" not in caplog.text


def test_conversation_and_login_pages_still_answer_on_that_host(host):
    from starlette.testclient import TestClient
    from app.local_cpython import build_app
    _set(host, None)
    app = build_app()
    conversations = run(app.state.history_store.list_conversations("user_1", product_scope="chat"))
    assert conversations == []
    client = TestClient(app)
    assert client.get("/").status_code == 200
    assert client.get("/api/auth/session").status_code < 500


def test_local_config_keeps_its_own_stores(host):
    from app.local_cpython import build_app
    host.setenv("PADIEM_LOCAL_DEV", "1")
    host.delenv("PADIEM_CHAT_CPYTHON_HOST")
    app = build_app()
    assert isinstance(app.state.pc_device_pairing_store, D1PcPairingStore)
    assert isinstance(app.state.history_store, D1HistoryStore)
    assert app.state.queue_client is None


def test_the_host_gives_out_only_the_narrow_resolver(host):
    from app.local_cpython import build_app
    assert isinstance(build_app().state.account_ref_resolver, AccountRefResolver)


def test_refusal_is_for_production_only():
    assert refuse_unswitched_host(None, {}) is False
    assert refuse_unswitched_host(None, {"PADIEM_CHAT_CPYTHON_HOST": "1", "PADIEM_LOCAL_DEV": "1"}) is False


# --- 4. 별도 프로세스: 커넥터 보관 정리 ---------------------------------------------------

@pytest.mark.parametrize("value", [None, "typo", "d1"])
def test_daily_retention_does_not_read_the_empty_chat_table_as_nothing_running(host, value):
    from app import connector_retention
    _set(host, value)
    assert connector_retention._host_in_flight_reader(object()) == (None, None)


def test_daily_retention_reads_its_own_table_in_local_config(host):
    from app import connector_retention
    host.setenv("PADIEM_LOCAL_DEV", "1")
    reader, client = connector_retention._host_in_flight_reader(object())
    assert callable(reader) and client is None

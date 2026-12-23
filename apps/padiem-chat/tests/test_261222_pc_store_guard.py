"""2단계 첫 조각: 운영 호스트에서 Chat DB 의 PC 연결 표를 읽거나 쓰면 0건이 아니라 확인 실패.

PC 연결 기록의 원본은 큐 DB 하나다(대표 결정 12-21). 큐는 Chat 마이그레이션을 그대로 쓰므로
Chat DB 에도 같은 이름 표가 빈 채로 있다. 운영 구성에서는 그 표에 닿는 SQL 이 준비되는 순간
기록 + PcStoreMisrouted(QueueUnavailable 의 한 종류)로 끝나고, 로컬·시험 구성은 그대로다.
"""
from __future__ import annotations

import ast
import asyncio
import json
import logging
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import pc_store_guard as guard
from app.d1_sqlite import SqliteD1
from app.pc_store_guard import PC_QUEUE_TABLES, PcStoreMisrouted, install_pc_store_guard
from app.queue_store_proxy import QueueBackedPairingStore, QueueForwardingHistoryStore, QueueUnavailable

ROOT = Path(__file__).resolve().parents[3]
APP = ROOT / "apps" / "padiem-chat" / "app"
PROD = {"PADIEM_CHAT_CPYTHON_HOST": "1"}
USER = "usr_" + "a" * 32
NODE = "node/padiem/" + "N" * 64
NOW_TEXT = "2026-12-22T00:00:00Z"
LINK = "pclink_" + "0" * 32


def run(coro):
    return asyncio.run(coro)


def _db(environ=PROD):
    connection = sqlite3.connect(":memory:", isolation_level=None)
    connection.row_factory = sqlite3.Row
    db = SqliteD1(connection)
    install_pc_store_guard(db, environ)
    return db


def _queue_tables():
    tree = ast.parse((ROOT / "apps" / "padiem-mesh-queue" / "schema.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "QUEUE_TABLES" for t in node.targets):
            return tuple(ast.literal_eval(node.value))
    raise AssertionError("QUEUE_TABLES not found")


# --- 운영 구성 판정 -----------------------------------------------------------

def test_table_list_is_the_queue_table_list():
    assert PC_QUEUE_TABLES == _queue_tables()


@pytest.mark.parametrize("environ, expected", [
    ({"PADIEM_CHAT_CPYTHON_HOST": "1"}, True),
    ({"PADIEM_CHAT_CPYTHON_HOST": " TRUE "}, True),
    ({"PADIEM_CHAT_CPYTHON_HOST": "1", "PADIEM_LOCAL_DEV": "0"}, True),
    ({"PADIEM_CHAT_CPYTHON_HOST": "1", "PADIEM_LOCAL_DEV": "1"}, False),
    ({"PADIEM_CHAT_CPYTHON_HOST": "1", "PADIEM_LOCAL_DEV": "true"}, False),
    ({"PADIEM_LOCAL_DEV": "1"}, False),
    ({}, False),
    ({"PADIEM_CHAT_CPYTHON_HOST": "yes"}, False),
])
def test_production_host_is_host_flag_without_local_dev(environ, expected):
    assert guard.production_host(environ) is expected


@pytest.mark.parametrize("environ", [{}, {"PADIEM_LOCAL_DEV": "1"},
                                     {"PADIEM_CHAT_CPYTHON_HOST": "1", "PADIEM_LOCAL_DEV": "1"}])
def test_local_and_test_configs_get_no_guard(environ):
    db = _db(environ)
    assert db.statement_guard is None
    # 로컬은 지금 그대로: Chat DB 의 PC 표를 읽고 쓴다.
    db.connection.execute("CREATE TABLE pc_device_links (user_id TEXT, state TEXT)")
    run(db.prepare("INSERT INTO pc_device_links VALUES (?, 'active')").bind(USER).run())
    row = run(db.prepare("SELECT COUNT(*) AS n FROM pc_device_links WHERE user_id=?").bind(USER).first())
    assert row["n"] == 1


def test_install_reports_whether_it_guarded():
    connection = sqlite3.connect(":memory:")
    assert install_pc_store_guard(SqliteD1(connection), {}) is False
    assert install_pc_store_guard(SqliteD1(connection), PROD) is True
    assert install_pc_store_guard(None, PROD) is False


def test_build_app_installs_the_guard_right_after_the_database_opens():
    source = (APP / "local_cpython.py").read_text(encoding="utf-8")
    opened = source.index("settings, db, r2, connection, host_flag = _compose_local_settings_and_bindings()")
    installed = source.index("install_pc_store_guard(db, os.environ)")
    assert opened < installed < source.index("_install_local_host_state(", opened)


# --- SQL 한 줄마다: 16개 표 × 읽기·쓰기 --------------------------------------

STATEMENTS = {
    "select": "SELECT * FROM {t} WHERE user_id=?",
    "insert": "INSERT INTO {t} (a) VALUES (?)",
    "update": "UPDATE {t} SET a=? WHERE b=1",
    "delete": "DELETE FROM {t} WHERE a=?",
    "replace": "REPLACE INTO {t} (a) VALUES (?)",
    "with": "WITH x AS (SELECT 1) SELECT * FROM x JOIN main.{t} d ON 1",
}


@pytest.mark.parametrize("table", PC_QUEUE_TABLES)
@pytest.mark.parametrize("operation", sorted(STATEMENTS))
def test_every_pc_table_read_and_write_is_refused_in_production(table, operation, caplog):
    db = _db()
    sql = STATEMENTS[operation].format(t=table)
    with caplog.at_level(logging.WARNING, logger=guard.__name__):
        with pytest.raises(PcStoreMisrouted) as raised:
            db.prepare(sql)
    assert raised.value.table == table and raised.value.operation == operation
    assert isinstance(raised.value, QueueUnavailable)
    lines = [r.getMessage() for r in caplog.records if r.name == guard.__name__]
    assert lines == [f"pc_store_misrouted table={table} operation={operation}"]
    # 기록에는 표 이름과 동작만: SQL 본문은 남기지 않는다.
    assert "WHERE" not in lines[0] and "VALUES" not in lines[0]


@pytest.mark.parametrize("sql", [
    "SELECT * FROM users WHERE id=?",
    "SELECT * FROM claw_pc_device_selection WHERE owner_id=?",
    "SELECT * FROM pc_helper_auto_attempts WHERE source_sha256=?",
    "SELECT * FROM pc_helper_maintenance_jobs",
    "SELECT * FROM chat_pc_work_turns",
    "SELECT device_keys_disabled_x FROM other",
    "SELECT 1 FROM queue_db.pc_device_links l",
    "SELECT 1 FROM queue_db.oracle_mesh_dispatch",
])
def test_chat_owned_tables_and_other_schemas_pass(sql):
    statement = _db().prepare(sql)
    assert statement._sql == sql


@pytest.mark.parametrize("sql", [
    'SELECT * FROM "pc_device_links"',
    "SELECT * FROM [mesh_device_presence]",
    "select * from MAIN . PC_DEVICE_KEYS",
    "SELECT d.x FROM conversations c LEFT JOIN oracle_mesh_dispatch AS d ON 1",
    "\n  UPDATE pc_helper_rollout SET plan_json=?",
])
def test_quoted_mixed_case_and_joined_names_are_refused(sql):
    with pytest.raises(PcStoreMisrouted):
        _db().prepare(sql)


def test_a_refused_statement_never_reaches_sqlite():
    db = _db()
    db.connection.execute("CREATE TABLE pc_device_links (user_id TEXT)")
    with pytest.raises(PcStoreMisrouted):
        run(db.prepare("INSERT INTO pc_device_links VALUES (?)").bind(USER).run())
    assert db.connection.execute("SELECT COUNT(*) FROM pc_device_links").fetchone()[0] == 0


# --- 저장소의 읽기·쓰기 길 (운영 구성) -----------------------------------------

def _pairing(db):
    from app.pc_device_pairing_store import D1PcPairingStore
    return D1PcPairingStore(db)


def _drives(db):
    from app.mesh_device_drive_store import D1MeshDeviceDriveStore
    return D1MeshDeviceDriveStore(db)


def _presence(db):
    from app.mesh_device_presence_store import D1MeshDevicePresenceStore
    return D1MeshDevicePresenceStore(db)


def _history(db):
    from app.history import D1HistoryStore
    return D1HistoryStore(db)


from datetime import datetime, timezone  # noqa: E402

NOW = datetime(2026, 12, 22, tzinfo=timezone.utc)

STORE_PATHS = {
    # pc_device_links (읽기)
    "links.list_links": (_pairing, "list_links", {"user_id": USER}),
    "links.links_for_owner": (_pairing, "links_for_owner", {"user_id": USER}),
    "links.link_for": (_pairing, "link_for", {"user_id": USER, "mesh_node_id": NODE}),
    "links.list_active_device_ids": (_pairing, "list_active_device_ids", {}),
    "links.list_managed_device_ids": (_pairing, "list_managed_device_ids", {}),
    "links.device_scope": (_pairing, "device_scope", {"device_id": NODE}),
    # pc_device_links (쓰기)
    "links.revoke_link": (_pairing, "revoke_link", {"user_id": USER, "link_id": LINK, "now": NOW}),
    "links.pause_link": (_pairing, "pause_link", {"user_id": USER, "link_id": LINK, "now": NOW}),
    "links.delete_account_pc_data": (_pairing, "delete_account_pc_data", {"user_id": USER}),
    # pc_pairing_codes / pc_install_tokens
    "codes.list_codes": (_pairing, "list_codes", {"user_id": USER, "now": NOW}),
    "codes.issue_code": (_pairing, "issue_code", {"user_id": USER, "issued_at": NOW}),
    # pc_helper_rollout
    "rollout.load_helper_rollout": (_pairing, "load_helper_rollout", {}),
    "rollout.save_helper_rollout": (_pairing, "save_helper_rollout",
                                    {"plan": {"stage": "all"}, "revision": 0, "now": NOW}),
    # mesh_device_presence
    "presence.load": (_presence, "load", {"device_id": NODE}),
    # mesh_device_drives
    "drives.load_drives": (_drives, "load_drives", {"device_id": NODE}),
    "drives.request_drive_refresh": (_drives, "request_drive_refresh", {"device_id": NODE}),
    # mesh_device_helper_ready / pc_helper_rollout_outcomes / pc_helper_registration
    "ready.load_helper_ready": (_drives, "load_helper_ready", {"device_id": NODE}),
    "outcomes.load_rollout_outcomes": (_drives, "load_rollout_outcomes", {"sha256": "a" * 64}),
    "registration.load": (_drives, "load_updater_registration", {"device_id": NODE, "sha256": "a" * 64}),
    # oracle_mesh_dispatch (+ 결과 시도)
    "dispatch.lane_status": (_history, "oracle_mesh_lane_status", {}),
    "dispatch.run_correlation": (_history, "get_oracle_mesh_run_correlation", {"user_id": USER, "run_id": "run_1"}),
    "dispatch.run_open_state": (_history, "get_oracle_mesh_run_open_state", {"user_id": USER, "run_id": "run_1"}),
    "dispatch.owner_in_flight": (_history, "oracle_mesh_owner_in_flight", {"user_id": USER}),
    "dispatch.settle": (_history, "settle_unredeliverable_oracle_mesh_claims", {}),
    "attempts.dispatch_pin": (_history, "get_oracle_mesh_dispatch_pin",
                              {"user_id": USER, "dispatch_id": "d_1", "attempt_ref": "r_1"}),
}


@pytest.mark.parametrize("name", sorted(STORE_PATHS))
def test_store_paths_end_in_check_failure_not_zero(name):
    build, method, arguments = STORE_PATHS[name]
    store = build(_db())
    with pytest.raises(PcStoreMisrouted):
        run(getattr(store, method)(**arguments))


def test_managed_mark_read_stays_closed_and_is_recorded(caplog):
    """관리 표시 읽기는 실패를 '관리 아님'(SYSTEM 거부)으로 닫는다. 이제 그 실패가 기록에 남는다."""
    with caplog.at_level(logging.WARNING, logger=guard.__name__):
        managed = run(_pairing(_db()).is_managed_link(user_id=USER, mesh_node_id=NODE))
    assert managed is False
    assert any(r.getMessage() == "pc_store_misrouted table=pc_device_links operation=select"
               for r in caplog.records)


def test_forwarding_store_fallthrough_no_longer_reads_chat_dispatch_rows():
    """전달 목록 밖 이름은 Chat D1 으로 떨어졌다(조용히 0). 이제 확인 실패."""
    class NoCall:
        async def call(self, *_a, **_k):
            raise AssertionError("not a forwarded name")
    store = QueueForwardingHistoryStore(_history(_db()), NoCall())
    with pytest.raises(PcStoreMisrouted):
        run(store.settle_unredeliverable_oracle_mesh_claims())


def test_the_same_store_path_reads_normally_in_local_config():
    db = _db({})
    db.connection.execute(
        "CREATE TABLE pc_helper_rollout (singleton INTEGER, revision INTEGER, plan_json TEXT, updated_at TEXT)")
    assert run(_pairing(db).load_helper_rollout()) is None


# --- 큐가 안 될 때: 연결 없음이 아니라 확인 실패 --------------------------------

class _DownClient:
    async def call(self, *_a, **_k):
        raise QueueUnavailable("the queue could not be reached", unanswered=True)


@pytest.mark.parametrize("store_kind", ["queue_down", "chat_db_guarded"])
def test_pairing_list_answers_check_failure(store_kind):
    from app.pc_device_pairing_routes import _await_store
    store = (QueueBackedPairingStore(_DownClient()) if store_kind == "queue_down"
             else _pairing(_db()))
    links, refused = run(_await_store(store.list_links, user_id=USER))
    assert links is None
    assert refused.status_code == 503
    assert b"pc_pairing_unavailable" in refused.body


def _helper_state(pairing):
    return SimpleNamespace(
        pc_pairing_user_helper_url="https://downloads.padiem.net/pc-helper/0.3.0-rc15/padiem-user-helper.exe",
        pc_pairing_user_helper_sha256="b" * 64,
        pc_device_pairing_store=pairing,
    )


def test_helper_version_is_not_offered_from_an_empty_chat_rollout():
    """Chat DB 의 빈 rollout 행은 stage all 로 읽혀 모든 PC 에 후보를 주었다. 이제 503."""
    from app.pc_helper_version_routes import pc_helper_version
    request = SimpleNamespace(app=SimpleNamespace(state=_helper_state(_pairing(_db()))),
                              headers={})
    response = run(pc_helper_version(request))
    assert response.status_code == 503
    assert b"helper_release_unavailable" in response.body


def test_helper_version_local_config_still_offers_from_its_own_rollout():
    from app.pc_helper_version_routes import pc_helper_version
    db = _db({})
    db.connection.execute(
        "CREATE TABLE pc_helper_rollout (singleton INTEGER, revision INTEGER, plan_json TEXT, updated_at TEXT)")
    from _support.pc_rollout_row import rollout_row
    from app.pc_helper_version_routes import helper_manifest
    state = _helper_state(_pairing(db))
    db.connection.execute("INSERT INTO pc_helper_rollout VALUES (1, 1, ?, 'now')",
                          (json.dumps(rollout_row(helper_manifest(state))["plan"]),))
    request = SimpleNamespace(app=SimpleNamespace(state=state), headers={})
    response = run(pc_helper_version(request))
    assert response.status_code == 200


# --- 직접 SQL 길: 회원 상세 PC 연결 수 ----------------------------------------

def _member_db(environ):
    db = _db(environ)
    db.connection.executescript(
        "CREATE TABLE users (id TEXT, display_name TEXT, email TEXT, created_at TEXT, ai_tester INTEGER);"
        "CREATE TABLE b66_memberships (user_id TEXT, tier TEXT);"
        "CREATE TABLE product_feedback (id INTEGER, user_id TEXT, body TEXT, status TEXT, created_at TEXT);"
        "CREATE TABLE conversations (user_id TEXT, updated_at TEXT, deleted_at TEXT);"
        "CREATE TABLE pc_device_links (user_id TEXT, state TEXT);")
    db.connection.execute("INSERT INTO users VALUES (?, 'n', 'e', ?, 0)", (USER, NOW_TEXT))
    db.connection.execute("INSERT INTO pc_device_links VALUES (?, 'active')", (USER,))
    return db


def test_member_detail_counts_chat_links_in_local_config():
    from app.ops_member_store import D1OpsMemberStore
    member = run(D1OpsMemberStore(_member_db({})).get_member(USER))
    assert member["pc_link_count"] == 1


def test_member_detail_leaves_the_count_to_the_queue_in_production():
    from app.ops_member_store import D1OpsMemberStore
    member = run(D1OpsMemberStore(_member_db(PROD)).get_member(USER))
    assert member["pc_link_count"] is None
    assert member["conversation_count"] == 0


class _Links:
    def __init__(self, links=None, error=None):
        self._links, self._error = links, error

    async def list_links(self, *, user_id):
        assert user_id == USER
        if self._error is not None:
            raise self._error
        return self._links


def _request(pairing):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(pc_device_pairing_store=pairing)))


def test_member_pc_count_comes_from_the_queue():
    from app.ops_member_routes import _queue_pc_link_count
    links = [{"state": "active"}, {"state": "paused"}, {"state": "replaced"}, {"state": "revoked"}]
    assert run(_queue_pc_link_count(_request(_Links(links)), USER)) == 2
    assert run(_queue_pc_link_count(_request(_Links([])), USER)) == 0


@pytest.mark.parametrize("pairing", [_Links(error=QueueUnavailable("down")), _Links(links={"x": 1}), None])
def test_member_pc_count_unreadable_is_check_failure_not_zero(pairing):
    from app.ops_member_routes import _queue_pc_link_count
    assert run(_queue_pc_link_count(_request(pairing), USER)) is None


def test_member_route_fills_the_count_only_when_the_store_could_not():
    source = (APP / "ops_member_routes.py").read_text(encoding="utf-8")
    assert "if member.get('pc_link_count') is None:" in source
    assert "member['pc_link_count'] = await _queue_pc_link_count(request, user_id)" in source


# --- 직접 SQL 길: 탈퇴 정리 대상 기기 -------------------------------------------

def _cleanup_db(environ):
    db = _db(environ)
    db.connection.executescript(
        "CREATE TABLE padiem_mcp_tokens (id TEXT, user_id TEXT, device_id TEXT, device_scope_json TEXT);"
        "CREATE TABLE padiem_mcp_audit (user_id TEXT, device_id TEXT);"
        "CREATE TABLE padiem_mcp_approvals (user_id TEXT, device_id TEXT);"
        "CREATE TABLE pc_device_links (user_id TEXT, mesh_node_id TEXT);")
    db.connection.execute("INSERT INTO padiem_mcp_tokens VALUES ('tok', ?, NULL, NULL)", (USER,))
    db.connection.execute("INSERT INTO pc_device_links VALUES (?, 'chat-node')", (USER,))
    return db


def _keys(db, devices):
    from app.account_cleanup_pending import _browser_context_key, collect_cleanup_targets
    targets = run(collect_cleanup_targets(db, USER, pc_link_devices=devices))
    return {target for _kind, target in targets}, _browser_context_key


def test_cleanup_devices_come_from_the_queue_in_production():
    keys, key = _keys(_cleanup_db(PROD), ["queue-node"])
    assert key(USER, "tok", "queue-node") in keys
    assert key(USER, "tok", "chat-node") not in keys


def test_cleanup_without_queue_devices_refuses_in_production():
    from app.account_cleanup_pending import collect_cleanup_targets
    with pytest.raises(PcStoreMisrouted):
        run(collect_cleanup_targets(_cleanup_db(PROD), USER))


def test_cleanup_reads_the_chat_table_in_local_config():
    keys, key = _keys(_cleanup_db({}), None)
    assert key(USER, "tok", "chat-node") in keys


def _deletion_request(queue_client, pairing):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        queue_client=queue_client, pc_device_pairing_store=pairing)))


def test_deletion_reads_queue_devices_only_with_a_queue():
    from app.account_deletion import _queue_pc_link_devices
    pairing = _Links([{"mesh_node_id": "n1"}, {"mesh_node_id": None}, "x"])
    assert run(_queue_pc_link_devices(_deletion_request(None, pairing), USER)) is None
    assert run(_queue_pc_link_devices(_deletion_request(object(), pairing), USER)) == ["n1"]
    assert run(_queue_pc_link_devices(_deletion_request(object(), pairing), None)) is None


@pytest.mark.parametrize("pairing", [_Links(error=QueueUnavailable("down")), _Links(links=None)])
def test_deletion_stops_when_queue_devices_cannot_be_read(pairing):
    from app.account_deletion import _queue_pc_link_devices
    with pytest.raises(Exception):
        run(_queue_pc_link_devices(_deletion_request(object(), pairing), USER))


def test_deletion_reads_queue_devices_before_the_queue_forgets_them():
    source = (APP / "account_deletion.py").read_text(encoding="utf-8")
    rpc = source[source.index("async def chat_account_delete_rpc"):]
    assert rpc.index("_queue_pc_link_devices(request, user_id)") < rpc.index("delete_account_pc_data")
    assert "pc_link_devices=pc_link_devices" in rpc
    web = source[source.index("async def _account_delete_impl"):source.index("async def chat_account_delete_rpc")]
    assert web.index("pc_link_devices=await _queue_pc_link_devices(request, user_id)") < web.index(
        "delete_account_pc_data")

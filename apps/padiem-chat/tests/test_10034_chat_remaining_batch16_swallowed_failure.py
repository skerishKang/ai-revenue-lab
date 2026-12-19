"""#10034 chat batch 16 (1/2): 열림 쪽 두 곳과 저장·삭제·정리 6곳의 삼킨 실패가 종류와 자리를 남긴다.

여덟 곳 모두 응답·반환값은 그대로다(조회 실패 → 있는 사용자로 계속, 자격 정보 없는 답, 503, 정리 재시도).
실패 경로는 예외 종류와 자리를 한 줄 남기고(메시지는 남기지 않는다), 정상 경로는 한 줄도 남기지 않는다.
"""
from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import account_cleanup_pending
from app import account_skill_routes
from app import b66_quote_history_routes
from app import password_rpc
from app import session_revocation_guard as guard_module
from app.account_skill_contract import SkillError
from app.auth import SESSION_COOKIE, create_session_token
from app.b66_quote_history_store import QuoteHistoryStoreError
from app.config import Settings
from _support.password_change import NEW_PASSWORD, SqliteD1
from _support.swallowed_failure_evidence import (
    BODY,
    USER,
    assert_silent,
    broken,
    only_entry,
    records,
    request_stub,
    returns,
)

GUARD_LOG = guard_module.__name__
RPC_LOG = password_rpc._LOG.name
HISTORY_LOG = b66_quote_history_routes.__name__
SKILL_LOG = account_skill_routes.__name__
CLEANUP_LOG = account_cleanup_pending.LOG.name
MIGRATION = Path(__file__).parents[1] / "migrations" / "109_account_deletion_cleanup_pending.sql"


def _body(response):
    return json.loads(response.body)


# --- 1. session_revocation_guard: 사용자 행 확인이 실패하면 세션을 이어 간다 -----------------

def _guard(monkeypatch, user_row_exists):
    monkeypatch.setattr(guard_module, "sidless_session_cutoff_passed", lambda now=None: False)
    settings = Settings.from_values(
        runtime_mode="mock", auth_mode="password",
        public_base_url="https://chat.example.test",
        session_secret="batch16-guard-session-secret-not-real-0000",
        session_max_age_seconds=3600)
    # 정식 번호 없는 호환 쿠키: 이 한 곳은 그런 쿠키에서만 닿는다.
    token = create_session_token(settings, USER, canonical_session_id=None)
    state = SimpleNamespace(
        settings=settings,
        control_plane_identity_authority=SimpleNamespace(resolve_auth_session=returns(None)),
        history_store=SimpleNamespace(user_row_exists=user_row_exists))
    scope = {"type": "http", "path": "/api/guarded",
             "headers": [(b"cookie", f"{SESSION_COOKIE}={token}".encode())],
             "app": SimpleNamespace(state=state)}
    return asyncio.run(guard_module.SessionRevocationGuardMiddleware(None).resolve_verdict(scope))


def test_guard_row_check_failure_continues_the_session_and_logs(monkeypatch, caplog):
    with caplog.at_level(logging.WARNING, logger=GUARD_LOG):
        verdict = _guard(monkeypatch, broken)
    assert verdict is None
    entry = only_entry(
        caplog, GUARD_LOG, event="session_revocation_guard", stage="legacy_user_row_exists")
    assert entry["at"].endswith(":broken")


def test_guard_row_check_answers_are_silent(monkeypatch, caplog):
    with caplog.at_level(logging.WARNING, logger=GUARD_LOG):
        assert _guard(monkeypatch, returns(True)) is None
        missing = _guard(monkeypatch, returns(False))
    assert missing is not None and missing.authenticated is False
    assert missing.reason == "user_row_missing"
    assert_silent(caplog, GUARD_LOG)


# --- 2. password_rpc._register_credentials: 가입 뒤 계정 조회 실패 ------------------------

PROFILE = SimpleNamespace(id="usr_" + "b" * 32)
REGISTER = {"email": "newcomer@example.test", "password": NEW_PASSWORD, "name": "Newcomer"}


def _rpc_register(find):
    store = SimpleNamespace(register_password_user=returns(PROFILE), find_password_credential=find)
    return asyncio.run(password_rpc._register_credentials(request_stub(), store, dict(REGISTER)))


def test_rpc_register_lookup_failure_answers_without_credential_and_logs(caplog):
    with caplog.at_level(logging.WARNING, logger=RPC_LOG):
        response = _rpc_register(broken)
    assert response.status_code == 200
    assert _body(response) == {"ok": True, "product_user_id": PROFILE.id}
    entry = only_entry(
        caplog, RPC_LOG, event="password_rpc", stage="register_find_credential")
    assert entry["at"].endswith(":broken")


def test_rpc_register_lookup_success_is_silent(caplog):
    credential = SimpleNamespace(user=PROFILE, created_at="2026-10-01T00:00:00Z")
    with caplog.at_level(logging.WARNING, logger=RPC_LOG):
        response = _rpc_register(returns(credential))
    assert response.status_code == 200
    assert _body(response) == {
        "ok": True, "product_user_id": PROFILE.id,
        "credential_epoch": "2026-10-01T00:00:00Z"}
    assert_silent(caplog, RPC_LOG)


# --- 3·4. b66_quote_history_routes: 견적 저장·삭제 -------------------------------------

QUOTE_ID = "b66quote_" + "a" * 32


class _HistoryRequest:
    def __init__(self, store, quote_id=QUOTE_ID):
        self.app = SimpleNamespace(state=SimpleNamespace(b66_quote_history_store=store))
        self.path_params = {"quote_history_id": quote_id}
        self.query_params = {}

    async def json(self):
        return {"title": "synthetic"}


def _history(monkeypatch, route, **store_methods):
    monkeypatch.setattr(b66_quote_history_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(b66_quote_history_routes, "current_user_id", lambda request: USER)
    monkeypatch.setattr(b66_quote_history_routes, "_resolve_memory_workspace", returns("ws-a"))
    monkeypatch.setattr(
        b66_quote_history_routes, "normalize_quote_draft_snapshot", lambda body: body)
    request = _HistoryRequest(SimpleNamespace(**store_methods))
    return asyncio.run(getattr(b66_quote_history_routes, route)(request))


def test_quote_history_save_failure_logs_and_answers_503(monkeypatch, caplog):
    with caplog.at_level(logging.WARNING, logger=HISTORY_LOG):
        response = _history(monkeypatch, "b66_quote_history_save", save_quote=broken)
    assert response.status_code == 503
    assert _body(response)["error"]["code"] == "quote_history_write_failed"
    entry = only_entry(
        caplog, HISTORY_LOG, event="b66_quote_history_routes", stage="quote_history_save")
    assert entry["at"].endswith(":broken")


def test_quote_history_save_normal_and_store_refusal_are_silent(monkeypatch, caplog):
    async def refused(**kwargs):
        raise QuoteHistoryStoreError("refused")

    with caplog.at_level(logging.WARNING, logger=HISTORY_LOG):
        saved = _history(
            monkeypatch, "b66_quote_history_save", save_quote=returns({"id": QUOTE_ID}))
        refusal = _history(monkeypatch, "b66_quote_history_save", save_quote=refused)
    assert saved.status_code == 201
    assert refusal.status_code == 503
    assert _body(refusal)["error"]["code"] == "quote_history_write_failed"
    assert_silent(caplog, HISTORY_LOG)


def test_quote_history_delete_failure_logs_and_answers_503(monkeypatch, caplog):
    with caplog.at_level(logging.WARNING, logger=HISTORY_LOG):
        response = _history(monkeypatch, "b66_quote_history_delete", delete_quote=broken)
    assert response.status_code == 503
    assert _body(response)["error"]["code"] == "quote_history_delete_failed"
    entry = only_entry(
        caplog, HISTORY_LOG, event="b66_quote_history_routes", stage="quote_history_delete")
    assert entry["at"].endswith(":broken")


def test_quote_history_delete_normal_is_silent(monkeypatch, caplog):
    with caplog.at_level(logging.WARNING, logger=HISTORY_LOG):
        deleted = _history(monkeypatch, "b66_quote_history_delete", delete_quote=returns(True))
        missing = _history(monkeypatch, "b66_quote_history_delete", delete_quote=returns(False))
    assert deleted.status_code == 200 and _body(deleted)["deleted"] == QUOTE_ID
    assert missing.status_code == 404
    assert_silent(caplog, HISTORY_LOG)


# --- 5·6. account_skill_routes._permanent_delete: 영구 삭제 실패와 표식 풀기 실패 -----------

SKILL_ID = "skl_" + "a" * 32
MARKED_AT = "2026-12-19T00:00:00Z"


class _SkillStore:
    def __init__(self, purge, unmark=None):
        self.unmarked = []
        self._purge = purge
        self._unmark = unmark

    async def get_trashed(self, uid, sid):
        return {"name": "synthetic-skill"}

    async def mark_skill_purging(self, uid, sid):
        return MARKED_AT

    async def purge_skill(self, uid, sid, marked_at):
        return await self._purge(uid, sid, marked_at)

    async def unmark_skill_purging(self, uid, sid, marked_at):
        self.unmarked.append((uid, sid, marked_at))
        if self._unmark is not None:
            await self._unmark(uid, sid, marked_at)


def _permanent_delete(monkeypatch, store):
    monkeypatch.setattr(account_skill_routes, "_body", returns({"name": "synthetic-skill"}))
    request = SimpleNamespace(path_params={"skill_id": SKILL_ID})
    return asyncio.run(
        account_skill_routes._permanent_delete(request, USER, "ws-a", store, None))


def test_skill_purge_failure_logs_and_answers_503_after_releasing_the_mark(monkeypatch, caplog):
    store = _SkillStore(broken)
    with caplog.at_level(logging.WARNING, logger=SKILL_LOG):
        with pytest.raises(SkillError) as raised:
            _permanent_delete(monkeypatch, store)
    assert (raised.value.code, raised.value.status) == ("skill_store_unavailable", 503)
    assert store.unmarked == [(USER, SKILL_ID, MARKED_AT)]
    entry = only_entry(
        caplog, SKILL_LOG, event="account_skill_routes", stage="permanent_delete_purge")
    assert entry["at"].endswith(":broken")


def test_skill_unmark_failure_logs_after_the_purge_failure_and_still_answers_503(
    monkeypatch, caplog
):
    store = _SkillStore(broken, unmark=broken)
    with caplog.at_level(logging.WARNING, logger=SKILL_LOG):
        with pytest.raises(SkillError) as raised:
            _permanent_delete(monkeypatch, store)
    assert (raised.value.code, raised.value.status) == ("skill_store_unavailable", 503)
    stages = [json.loads(record.getMessage())["stage"] for record in records(caplog, SKILL_LOG)]
    assert stages == ["permanent_delete_purge", "permanent_delete_unmark"]
    for record in records(caplog, SKILL_LOG):
        assert BODY not in record.getMessage()


def test_skill_purge_refusal_and_success_are_silent(monkeypatch, caplog):
    async def not_purged(uid, sid, marked_at):
        return False

    async def purged(uid, sid, marked_at):
        return True

    refused_store = _SkillStore(not_purged)
    with caplog.at_level(logging.WARNING, logger=SKILL_LOG):
        with pytest.raises(SkillError) as raised:
            _permanent_delete(monkeypatch, refused_store)
        done = _permanent_delete(monkeypatch, _SkillStore(purged))
    assert raised.value.status == 503
    assert refused_store.unmarked == [(USER, SKILL_ID, MARKED_AT)]
    assert done.status_code == 200 and _body(done) == {"ok": True, "purged": True}
    assert_silent(caplog, SKILL_LOG)


# --- 7. account_cleanup_pending.drain: 외부 정리 한 건이 실패하면 다시 시도로 남긴다 ----------

class _Bucket:
    def __init__(self, fail):
        self.fail = fail
        self.deleted = []

    async def delete(self, key):
        if self.fail:
            raise RuntimeError(BODY)
        self.deleted.append(key)


def _drain(bucket):
    db = SqliteD1()
    db.conn.executescript(MIGRATION.read_text(encoding="utf-8"))
    db.conn.execute(
        "INSERT INTO account_deletion_cleanup_pending(item_id, kind, target, created_at) "
        "VALUES ('item-1', 'r2_key', 'workspaces/ws-a/object', '2026-12-19T00:00:00Z')")
    counts = asyncio.run(account_cleanup_pending.drain(
        db, account_cleanup_pending.CleanupPorts(bucket=bucket)))
    row = db.conn.execute(
        "SELECT attempts FROM account_deletion_cleanup_pending WHERE item_id='item-1'").fetchone()
    return counts, row


def test_cleanup_item_failure_logs_and_keeps_the_row_for_retry(caplog):
    with caplog.at_level(logging.WARNING, logger=CLEANUP_LOG):
        counts, row = _drain(_Bucket(fail=True))
    assert (counts["done"], counts["failed"], counts["pending"]) == (0, 1, 1)
    assert row["attempts"] == 1
    entry = only_entry(
        caplog, CLEANUP_LOG, event="account_cleanup_pending", stage="drain_item")
    assert entry["at"].endswith(":delete")


def test_cleanup_item_success_is_silent(caplog):
    bucket = _Bucket(fail=False)
    with caplog.at_level(logging.WARNING, logger=CLEANUP_LOG):
        counts, row = _drain(bucket)
    assert (counts["done"], counts["failed"], counts["pending"]) == (1, 0, 0)
    assert row is None
    assert bucket.deleted == ["workspaces/ws-a/object"]
    assert_silent(caplog, CLEANUP_LOG)

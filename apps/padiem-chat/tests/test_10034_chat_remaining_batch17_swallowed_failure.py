"""#10034 chat batch 17: 사용자 흐름에 가까운 열 곳의 삼킨 실패가 종류와 자리를 남긴다.

열 곳 모두 응답·반환값은 그대로다. 실패 경로는 예외 종류와 자리를 한 줄 남기고
(메시지는 남기지 않는다), 정상 경로는 한 줄도 남기지 않는다.
"""
from __future__ import annotations

import json
import logging
from types import SimpleNamespace

import pytest
from starlette.requests import Request

from app import auth_routes
from app import auth_validation_cache
from app import chat_continue_routes
from app import config
from app import document_convert_routes
from app import document_convert_trash_routes
from app import home_product_access_routes
from app import session_revocation_guard
from app import shared_login_flow
from app import site_feedback_routes
from _support.swallowed_failure_evidence import (
    assert_silent,
    broken,
    only_entry,
    request_stub,
    returns,
)

USER = "usr_" + "a" * 32
CID = "chat_" + "a" * 32
NOW_MS = 1_700_000_000_000
LOGIN_BASE = "https://chat.example.test"

pytestmark = pytest.mark.asyncio


# --- chat_continue_routes: 대화 조회와 최종 전송 검사 -------------------------------

def _continue_store(get_conversation):
    store = SimpleNamespace(get_conversation=get_conversation)

    async def append_exchange(*args, **kwargs):
        return None

    store.append_exchange = append_exchange
    return store


def _continue_request(store):
    return request_stub(
        method="POST",
        headers={"content-type": "application/json"},
        body=json.dumps({"conversation_id": CID}).encode(),
        state=SimpleNamespace(
            settings=SimpleNamespace(runtime_mode="mock"),
            history_store=store))


def _sign_in_continue(monkeypatch):
    monkeypatch.setattr(chat_continue_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(chat_continue_routes, "current_user_id", lambda request: USER)


async def test_continue_conversation_lookup_failure_logs(monkeypatch, caplog):
    _sign_in_continue(monkeypatch)
    log = chat_continue_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await chat_continue_routes._api_chat_continue_body(
            _continue_request(_continue_store(broken)))
    assert response.status_code == 503
    entry = only_entry(
        caplog, log, event="chat_continue_routes", stage="load_conversation")
    assert entry["at"].endswith(":broken")


async def test_continue_conversation_lookup_success_is_silent(monkeypatch, caplog):
    _sign_in_continue(monkeypatch)
    log = chat_continue_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await chat_continue_routes._api_chat_continue_body(
            _continue_request(_continue_store(returns(None))))
    assert response.status_code == 404
    assert_silent(caplog, log)


class _TierContext:
    async def __aenter__(self):
        return ("free", "test-model")

    async def __aexit__(self, *exc):
        return False


async def test_continue_dispatch_guard_failure_logs(monkeypatch, caplog):
    _sign_in_continue(monkeypatch)
    messages = [
        {"role": "user", "content": "질문"},
        {"role": "assistant", "content": "앞부분", "status": "partial"},
    ]
    store = _continue_store(returns({"messages": messages}))
    request = _continue_request(store)
    request.app.state.central_model_policy_store = object()
    request.app.state.b14_catalog_source = object()
    request.app.state.b14_client = object()

    async def prepare(*args, **kwargs):
        return None, None

    monkeypatch.setattr(chat_continue_routes, "prepare_conversation_turn", prepare)
    monkeypatch.setattr(
        chat_continue_routes, "chat_request_tier_context",
        lambda request, tier: _TierContext())
    monkeypatch.setattr(
        chat_continue_routes, "resolve_request_model_policy",
        lambda messages: SimpleNamespace(model_id="test-model"))
    monkeypatch.setattr(chat_continue_routes, "create_guard_from_request", broken)
    log = chat_continue_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await chat_continue_routes._api_chat_continue_body(request)
    assert response.status_code == 503
    entry = only_entry(
        caplog, log, event="chat_continue_routes", stage="create_dispatch_guard")
    assert entry["at"].endswith(":broken")


# --- home_product_access_routes: 사용자 조회와 묶음 권한 계산 ------------------------

def _sign_in_home(monkeypatch):
    monkeypatch.setattr(home_product_access_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(
        home_product_access_routes, "current_user_id", lambda request: USER)


def _home_request(history):
    return request_stub(state=SimpleNamespace(history_store=history, settings=None))


async def test_home_user_lookup_failure_logs(monkeypatch, caplog):
    _sign_in_home(monkeypatch)
    log = home_product_access_routes._LOG.name
    history = SimpleNamespace(get_user=broken)
    with caplog.at_level(logging.WARNING, logger=log):
        response = await home_product_access_routes.home_product_access(
            _home_request(history))
    assert response.status_code == 503
    entry = only_entry(
        caplog, log, event="home_product_access_routes", stage="load_user")
    assert entry["at"].endswith(":broken")


async def test_home_bundle_projection_failure_logs(monkeypatch, caplog):
    _sign_in_home(monkeypatch)
    history = SimpleNamespace(get_user=returns(SimpleNamespace()))
    request = request_stub(state=SimpleNamespace(
        history_store=history,
        identity_shadow_store=object(),
        control_plane_identity_authority=object(),
        settings=None))
    monkeypatch.setattr(home_product_access_routes, "resolve_refreshed_session", broken)
    monkeypatch.setattr(
        home_product_access_routes, "request_canonical_session_id", lambda request: None)
    log = home_product_access_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await home_product_access_routes.home_product_access(request)
    assert response.status_code == 503
    entry = only_entry(
        caplog, log, event="home_product_access_routes",
        stage="resolve_product_access")
    assert entry["at"].endswith(":broken")


async def test_home_missing_user_answer_is_silent(monkeypatch, caplog):
    _sign_in_home(monkeypatch)
    log = home_product_access_routes._LOG.name
    history = SimpleNamespace(get_user=returns(None))
    with caplog.at_level(logging.WARNING, logger=log):
        response = await home_product_access_routes.home_product_access(
            _home_request(history))
    assert response.status_code == 401
    assert_silent(caplog, log)


# --- document_convert_trash_routes: 휴지통 목록·되돌리기·영구 삭제 -----------------

def _patch_identity(monkeypatch, ledger):
    async def identity(request):
        return USER, ledger, object(), None

    monkeypatch.setattr(document_convert_routes, "_identity", identity)


async def test_document_convert_trash_list_failure_logs(monkeypatch, caplog):
    ledger = SimpleNamespace(trash=SimpleNamespace(ready=broken, list=broken))
    _patch_identity(monkeypatch, ledger)
    log = document_convert_trash_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await document_convert_trash_routes.convert_trash_list(request_stub())
    assert response.status_code == 503
    entry = only_entry(
        caplog, log, event="document_convert_trash_routes",
        stage="convert_trash_list")
    assert entry["at"].endswith(":broken")


async def test_document_convert_trash_list_empty_is_silent(monkeypatch, caplog):
    ledger = SimpleNamespace(trash=SimpleNamespace(ready=returns(False), list=broken))
    _patch_identity(monkeypatch, ledger)
    log = document_convert_trash_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await document_convert_trash_routes.convert_trash_list(request_stub())
    assert response.status_code == 200
    assert json.loads(response.body) == {"jobs": [], "items": []}
    assert_silent(caplog, log)


async def test_document_convert_trash_restore_failure_logs(monkeypatch, caplog):
    ledger = SimpleNamespace(trash=SimpleNamespace(ready=broken))
    _patch_identity(monkeypatch, ledger)
    request = request_stub(path_params={"job_id": "job_" + "a" * 32})
    log = document_convert_trash_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await document_convert_trash_routes.convert_trash_restore(request)
    assert response.status_code == 503
    entry = only_entry(
        caplog, log, event="document_convert_trash_routes", stage="change_trash")
    assert entry["at"].endswith(":broken")


# --- site_feedback_routes: 의견 접수·사이트 관리자 확인·상태 변경 --------------------

def _ingest_request(store):
    return request_stub(
        method="POST",
        headers={
            "x-lt-site": "lovetree",
            "x-lt-timestamp": str(NOW_MS),
            "x-lt-signature": "sha256=" + "a" * 64,
            "content-type": "application/json",
        },
        state=SimpleNamespace(
            site_feedback_store=store,
            settings=SimpleNamespace(
                site_feedback_secret_lovetree="synthetic-secret")))


async def test_site_feedback_ingest_body_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(site_feedback_routes, "_now_ms", lambda: NOW_MS)
    monkeypatch.setattr(site_feedback_routes, "read_bounded_request_body", broken)
    log = site_feedback_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await site_feedback_routes.site_feedback_ingest(
            _ingest_request(object()))
    assert response.status_code == 400
    entry = only_entry(
        caplog, log, event="site_feedback_routes",
        stage="site_feedback_ingest_body")
    assert entry["at"].endswith(":broken")


def _sign_in_feedback(monkeypatch):
    monkeypatch.setattr(site_feedback_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(site_feedback_routes, "current_user_id", lambda request: USER)


async def test_site_feedback_access_sites_lookup_failure_logs(monkeypatch, caplog):
    _sign_in_feedback(monkeypatch)
    monkeypatch.setattr(site_feedback_routes, "_central_admin", returns(object()))
    authorizer = SimpleNamespace(sites_for=broken)
    request = request_stub(state=SimpleNamespace(
        site_feedback_admin_authorizer=authorizer))
    log = site_feedback_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        role, sites, denied = await site_feedback_routes._site_access(request)
    assert role is None and sites is None and denied.status_code == 503
    entry = only_entry(
        caplog, log, event="site_feedback_routes", stage="site_access_sites_for")
    assert entry["at"].endswith(":broken")


async def test_site_feedback_access_central_is_silent(monkeypatch, caplog):
    monkeypatch.setattr(site_feedback_routes, "_central_admin", returns(None))
    log = site_feedback_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        assert await site_feedback_routes._site_access(
            request_stub()) == ("central", None, None)
    assert_silent(caplog, log)


async def test_site_feedback_status_store_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(
        site_feedback_routes, "_site_access", returns(("central", None, None)))
    store = SimpleNamespace(set_status=broken)
    monkeypatch.setattr(site_feedback_routes, "_store", lambda request: store)
    monkeypatch.setattr(
        site_feedback_routes, "_body", returns(({"status": "fixed"}, None)))
    request = request_stub(
        method="PATCH", path_params={"feedback_id": "sf_" + "a" * 32})
    log = site_feedback_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await site_feedback_routes.admin_site_feedback_status(request)
    assert response.status_code == 503
    entry = only_entry(
        caplog, log, event="site_feedback_routes",
        stage="admin_site_feedback_status")
    assert entry["at"].endswith(":broken")


# --- shared_login_flow.logout: 로그아웃 때 세션 캐시 무효화 실패 ---------------------

def _logout_flow(invalidate):
    flow = object.__new__(shared_login_flow.SharedLoginFlow)
    flow.public_base_url = LOGIN_BASE
    flow.allowed_origins = (LOGIN_BASE,)
    flow.auth = SimpleNamespace(invalidate_session=invalidate)
    return flow


def _logout_request():
    return Request({
        "type": "http", "method": "POST", "path": "/auth/shared/logout",
        "headers": [(b"origin", LOGIN_BASE.encode())],
    })


async def _patch_logout(monkeypatch):
    monkeypatch.setattr(config, "session_local_verify_enabled", lambda settings=None: True)
    monkeypatch.setattr(
        session_revocation_guard, "verify_access_cookie_for_revocation",
        returns({"sessionId": "sid-synthetic"}))

    async def record(request, **kwargs):
        return None

    monkeypatch.setattr(auth_validation_cache, "record_auth_revocation", record)
    monkeypatch.setattr(auth_routes, "_revoke_canonical_session", returns(None))


async def test_logout_invalidate_session_failure_logs(monkeypatch, caplog):
    await _patch_logout(monkeypatch)
    log = shared_login_flow.logger.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await _logout_flow(broken).logout(_logout_request())
    assert response.status_code == 503
    assert json.loads(response.body) == {"error": "authentication_unavailable"}
    entry = only_entry(
        caplog, log, event="shared_login_flow", stage="logout_invalidate_session")
    assert entry["at"].endswith(":broken")


async def test_logout_invalidate_session_success_is_silent(monkeypatch, caplog):
    await _patch_logout(monkeypatch)
    log = shared_login_flow.logger.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = await _logout_flow(returns(None)).logout(_logout_request())
    assert response.status_code == 200
    assert json.loads(response.body) == {"ok": True}
    assert_silent(caplog, log)

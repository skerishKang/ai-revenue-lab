"""#10034 a~m 파일 다음 10곳: 권한·인증·등급·삭제 실패에 한 줄 기록을 남긴다.

반환값과 동작은 바꾸지 않는다. 각 곳은 오류일 때 event/stage/exception/at
네 필드 한 줄만 남기고, 정상 경로에서는 아무것도 남기지 않는다.
"""
from __future__ import annotations

import json
import logging
from types import SimpleNamespace

from app import claw_local_access_routes
from app import claw_memory_routes
from app import claw_routes
from app import connector_gateway_broker_do_upgrade as broker_upgrade
from app import connector_gateway_tls_ingress_source_review as tls_ingress
from app import desktop_conversation_routes
from app import document_convert_routes
from app import document_convert_trash_routes
from app import feedback_routes
from app import mcp_gateway_account_routes
from app import member_tier_read_routes

USER = "usr_" + "a" * 32
BODY = "private-body-marker"


def _records(caplog, logger_name):
    return [record for record in caplog.records if record.name == logger_name]


def _only_entry(caplog, logger_name, *, event, stage, exception):
    records = _records(caplog, logger_name)
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    message = records[0].getMessage()
    assert BODY not in message
    entry = json.loads(message)
    assert set(entry) == {"event", "stage", "exception", "at"}
    assert (entry["event"], entry["stage"], entry["exception"]) == (event, stage, exception)
    return entry


async def _broken(*args, **kwargs):
    raise RuntimeError(BODY)


# --- mcp_gateway_account_routes: MCP token deletion -------------------------------


async def test_mcp_token_delete_failure_logs_and_unavailable(monkeypatch, caplog):
    store = SimpleNamespace(revoke_token=_broken)
    monkeypatch.setattr(mcp_gateway_account_routes, "current_user_id",
                        lambda request: USER)
    monkeypatch.setattr(mcp_gateway_account_routes, "_mutation_origin",
                        lambda request: None)
    monkeypatch.setattr(mcp_gateway_account_routes, "_store", lambda request: store)
    request = SimpleNamespace(path_params={"token_id": "entry-1"})
    with caplog.at_level(logging.WARNING,
                         logger=mcp_gateway_account_routes._LOG.name):
        response = await mcp_gateway_account_routes.mcp_token_delete(request)
    assert response.status_code == 503
    entry = _only_entry(caplog, mcp_gateway_account_routes._LOG.name,
                        event="mcp_gateway_account_routes",
                        stage="mcp_token_delete", exception="RuntimeError")
    assert entry["at"].endswith(":_broken")


async def test_mcp_token_delete_success_stays_silent(monkeypatch, caplog):
    async def revoke(**kwargs):
        return True

    store = SimpleNamespace(revoke_token=revoke)
    monkeypatch.setattr(mcp_gateway_account_routes, "current_user_id",
                        lambda request: USER)
    monkeypatch.setattr(mcp_gateway_account_routes, "_mutation_origin",
                        lambda request: None)
    monkeypatch.setattr(mcp_gateway_account_routes, "_store", lambda request: store)
    request = SimpleNamespace(path_params={"token_id": "entry-1"})
    with caplog.at_level(logging.WARNING,
                         logger=mcp_gateway_account_routes._LOG.name):
        response = await mcp_gateway_account_routes.mcp_token_delete(request)
    assert response.status_code == 200
    assert _records(caplog, mcp_gateway_account_routes._LOG.name) == []


# --- claw_routes: generated document ownership ----------------------------------------


async def test_generated_document_owner_failure_logs_and_denies(caplog):
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        history_store=SimpleNamespace(get_claw_run_for_artifact_document=_broken))))
    with caplog.at_level(logging.WARNING, logger=claw_routes._logger.name):
        result = await claw_routes._owns_generated_document(request, USER, "doc-1")
    assert result is False
    entry = _only_entry(caplog, claw_routes._logger.name, event="claw_routes",
                        stage="owns_generated_document", exception="RuntimeError")
    assert entry["at"].endswith(":_broken")


async def test_generated_document_owner_success_stays_silent(caplog):
    async def lookup(user_id, document_id):
        return {"run_id": "run-1"}

    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        history_store=SimpleNamespace(get_claw_run_for_artifact_document=lookup))))
    with caplog.at_level(logging.WARNING, logger=claw_routes._logger.name):
        result = await claw_routes._owns_generated_document(request, USER, "doc-1")
    assert result is True
    assert _records(caplog, claw_routes._logger.name) == []


# --- claw_memory_routes: owner from session -------------------------------------------


def test_memory_owner_failure_logs_and_returns_none(monkeypatch, caplog):
    def broken_owner(request):
        raise RuntimeError(BODY)

    monkeypatch.setattr(claw_memory_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(claw_memory_routes, "current_user_id", broken_owner)
    with caplog.at_level(logging.WARNING, logger=claw_memory_routes._LOG.name):
        result = claw_memory_routes._require_owner(SimpleNamespace())
    assert result is None
    entry = _only_entry(caplog, claw_memory_routes._LOG.name,
                        event="claw_memory_routes", stage="require_owner",
                        exception="RuntimeError")
    assert entry["at"].endswith(":broken_owner")


def test_memory_owner_success_stays_silent(monkeypatch, caplog):
    monkeypatch.setattr(claw_memory_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(claw_memory_routes, "current_user_id", lambda request: USER)
    with caplog.at_level(logging.WARNING, logger=claw_memory_routes._LOG.name):
        result = claw_memory_routes._require_owner(SimpleNamespace())
    assert result == USER
    assert _records(caplog, claw_memory_routes._LOG.name) == []


# --- claw_local_access_routes: linked PC lookup ---------------------------------------


async def test_linked_pc_failure_logs_and_returns_false(caplog):
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        pc_device_pairing_store=SimpleNamespace(list_links=_broken))))
    with caplog.at_level(logging.WARNING, logger=claw_local_access_routes._LOG.name):
        result = await claw_local_access_routes._owner_has_linked_pc(request, USER)
    assert result is False
    entry = _only_entry(caplog, claw_local_access_routes._LOG.name,
                        event="claw_local_access_routes",
                        stage="owner_has_linked_pc", exception="RuntimeError")
    assert entry["at"].endswith(":_broken")


async def test_linked_pc_success_stays_silent(caplog):
    async def links(*, user_id):
        return [{"id": "pair-1"}]

    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        pc_device_pairing_store=SimpleNamespace(list_links=links))))
    with caplog.at_level(logging.WARNING, logger=claw_local_access_routes._LOG.name):
        result = await claw_local_access_routes._owner_has_linked_pc(request, USER)
    assert result is True
    assert _records(caplog, claw_local_access_routes._LOG.name) == []


# --- desktop_conversation_routes: device session authentication -----------------------


async def test_desktop_auth_failure_logs_and_refuses(monkeypatch, caplog):
    authority = SimpleNamespace(configured=True, authenticate_device_session=_broken)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        desktop_device_session_authority=authority)))
    monkeypatch.setattr(desktop_conversation_routes, "_device_session_material",
                        lambda request: ("sess-1", "bind-1", "value-1"))
    with caplog.at_level(logging.WARNING,
                         logger=desktop_conversation_routes._LOG.name):
        account, response = await desktop_conversation_routes._authenticate_request(
            request)
    assert account is None
    assert response.status_code == 503
    assert json.loads(response.body)["error"]["code"] == "desktop_device_session_unavailable"
    entry = _only_entry(caplog, desktop_conversation_routes._LOG.name,
                        event="desktop_conversation_routes",
                        stage="authenticate_request", exception="RuntimeError")
    assert entry["at"].endswith(":_broken")


async def test_desktop_auth_success_stays_silent(monkeypatch, caplog):
    async def authenticate(**kwargs):
        return {"authenticated": True, "account_ref": "acct-1"}

    authority = SimpleNamespace(configured=True,
                                authenticate_device_session=authenticate)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        desktop_device_session_authority=authority)))
    monkeypatch.setattr(desktop_conversation_routes, "_device_session_material",
                        lambda request: ("sess-1", "bind-1", "value-1"))
    with caplog.at_level(logging.WARNING,
                         logger=desktop_conversation_routes._LOG.name):
        account, response = await desktop_conversation_routes._authenticate_request(
            request)
    assert account == "acct-1"
    assert response is None
    assert _records(caplog, desktop_conversation_routes._LOG.name) == []


# --- feedback_routes: operations audit record ----------------------------------------


async def test_feedback_audit_failure_logs_and_returns_none(monkeypatch, caplog):
    audit = SimpleNamespace(append=_broken)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        ops_audit_store=audit)))
    monkeypatch.setattr(feedback_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(feedback_routes, "current_user_id", lambda request: USER)
    with caplog.at_level(logging.WARNING, logger=feedback_routes._LOG.name):
        result = await feedback_routes._record_ops_action(
            request, action="set_status", target_id="fb-1", detail={"state": "open"})
    assert result is None
    entry = _only_entry(caplog, feedback_routes._LOG.name,
                        event="feedback_routes", stage="record_ops_action",
                        exception="RuntimeError")
    assert entry["at"].endswith(":_broken")


async def test_feedback_audit_success_stays_silent(monkeypatch, caplog):
    calls = []

    async def append(**kwargs):
        calls.append(kwargs)

    audit = SimpleNamespace(append=append)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        ops_audit_store=audit)))
    monkeypatch.setattr(feedback_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(feedback_routes, "current_user_id", lambda request: USER)
    with caplog.at_level(logging.WARNING, logger=feedback_routes._LOG.name):
        result = await feedback_routes._record_ops_action(
            request, action="set_status", target_id="fb-1", detail={"state": "open"})
    assert result is None
    assert len(calls) == 1
    assert _records(caplog, feedback_routes._LOG.name) == []


# --- connector_gateway_tls_ingress_source_review: headers check -----------------------


def test_tls_ingress_headers_failure_logs_and_returns_false(caplog):
    class BrokenHeaders:
        def get(self, name):
            raise RuntimeError(BODY)

    with caplog.at_level(logging.WARNING, logger=tls_ingress._LOG.name):
        result = tls_ingress._headers_clean(BrokenHeaders())
    assert result is False
    entry = _only_entry(caplog, tls_ingress._LOG.name,
                        event="connector_gateway_tls_ingress_source_review",
                        stage="headers_clean", exception="RuntimeError")
    assert entry["at"].endswith(":get")


def test_tls_ingress_headers_success_stays_silent(caplog):
    with caplog.at_level(logging.WARNING, logger=tls_ingress._LOG.name):
        result = tls_ingress._headers_clean({})
    assert result is True
    assert _records(caplog, tls_ingress._LOG.name) == []


# --- connector_gateway_broker_do_upgrade: WSS review target check --------------------


def test_broker_upgrade_target_failure_logs_and_returns_false(caplog):
    class BrokenHeaders:
        def get(self, name):
            if name == "upgrade":
                return "websocket"
            raise RuntimeError(BODY)

    request = SimpleNamespace(url=broker_upgrade._STAGE_URL, method="GET",
                              headers=BrokenHeaders())
    with caplog.at_level(logging.WARNING, logger=broker_upgrade._LOG.name):
        result = broker_upgrade.is_native_wss_review_target(request)
    assert result is False
    entry = _only_entry(caplog, broker_upgrade._LOG.name,
                        event="connector_gateway_broker_do_upgrade",
                        stage="is_native_wss_review_target", exception="RuntimeError")
    assert entry["at"].endswith(":get")


def test_broker_upgrade_target_success_stays_silent(caplog):
    request = SimpleNamespace(url=broker_upgrade._STAGE_URL, method="GET",
                              headers={"upgrade": "websocket"})
    with caplog.at_level(logging.WARNING, logger=broker_upgrade._LOG.name):
        result = broker_upgrade.is_native_wss_review_target(request)
    assert result is True
    assert _records(caplog, broker_upgrade._LOG.name) == []


# --- member_tier_read_routes: member record read -------------------------------------


async def test_member_record_failure_logs_and_returns_not_found(caplog):
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        b66_member_admin_store=SimpleNamespace(runtime_access=_broken))))
    with caplog.at_level(logging.WARNING,
                         logger=member_tier_read_routes._log.name):
        result = await member_tier_read_routes._read_member_record(request, USER)
    assert result == (None, False)
    entry = _only_entry(caplog, member_tier_read_routes._log.name,
                        event="member_tier_read_routes",
                        stage="read_member_record", exception="RuntimeError")
    assert entry["at"].endswith(":_broken")


async def test_member_record_success_stays_silent(caplog):
    record = {"status": "approved", "tier": "pro"}

    async def read(user_id):
        return record

    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        b66_member_admin_store=SimpleNamespace(runtime_access=read))))
    with caplog.at_level(logging.WARNING,
                         logger=member_tier_read_routes._log.name):
        result = await member_tier_read_routes._read_member_record(request, USER)
    assert result == (record, True)
    assert _records(caplog, member_tier_read_routes._log.name) == []


# --- document_convert_trash_routes: item delete --------------------------------------


async def test_convert_item_delete_failure_logs_and_unavailable(monkeypatch, caplog):
    class BrokenTrash:
        async def ready(self):
            raise RuntimeError(BODY)

        async def move(self, *args):
            return True

    ledger = SimpleNamespace(trash=BrokenTrash(), get_item=_broken, refresh_job=_broken)
    job = SimpleNamespace(id="job-1", public_dict=lambda: {"id": "job-1"})

    async def resolve_item(request):
        return USER, ledger, None, SimpleNamespace(id="item-1"), job, None

    monkeypatch.setattr(document_convert_routes, "_resolve_item", resolve_item)
    with caplog.at_level(logging.WARNING,
                         logger=document_convert_trash_routes._LOG.name):
        response = await document_convert_trash_routes.convert_item_delete(
            SimpleNamespace())
    assert response.status_code == 503
    entry = _only_entry(caplog, document_convert_trash_routes._LOG.name,
                        event="document_convert_trash_routes",
                        stage="convert_item_delete", exception="RuntimeError")
    assert entry["at"].endswith(":ready")


async def test_convert_item_delete_success_stays_silent(monkeypatch, caplog):
    class Trash:
        async def ready(self):
            return True

        async def move(self, *args):
            return True

    async def refresh_job(user_id, job_id):
        return None

    ledger = SimpleNamespace(trash=Trash(), get_item=_broken, refresh_job=refresh_job)
    job = SimpleNamespace(id="job-1", public_dict=lambda: {"id": "job-1"})

    async def resolve_item(request):
        return USER, ledger, None, SimpleNamespace(id="item-1"), job, None

    monkeypatch.setattr(document_convert_routes, "_resolve_item", resolve_item)
    with caplog.at_level(logging.WARNING,
                         logger=document_convert_trash_routes._LOG.name):
        response = await document_convert_trash_routes.convert_item_delete(
            SimpleNamespace())
    assert response.status_code == 200
    assert _records(caplog, document_convert_trash_routes._LOG.name) == []

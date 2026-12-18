"""#10034 a~m 파일 다음 10곳: 권한·세션·삭제 실패에 한 줄 기록을 남긴다.

반환값과 동작은 바꾸지 않는다. 각 곳은 오류일 때 event/stage/exception/at
네 필드 한 줄만 남기고, 정상 경로에서는 아무것도 남기지 않는다.
"""
from __future__ import annotations

import json
import logging
from types import SimpleNamespace

from app import auth_routes
from app import b54_canonical_session
from app import chat_pc_drive
from app import claw_automation_mutation_authority
from app import claw_automation_rules_routes
from app import claw_routes
from app import connector_gateway_first_pairing_tls_review as first_pair_tls
from app import connector_retention
from app import document_convert_routes
from app import github_oauth_routes
from app import mcp_gateway_execution
from app import mcp_gateway_shell
from app import platform_admin_authority

USER = "usr_" + "a" * 32
CHAT_ID = "chat_" + "b" * 32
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


# --- chat_pc_drive: owner link ownership check -----------------------------------------


async def test_owner_links_failure_logs_and_returns_false(caplog):
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        pc_device_pairing_store=SimpleNamespace(links_for_owner=_broken))))
    with caplog.at_level(logging.WARNING, logger=chat_pc_drive._LOG.name):
        result = await chat_pc_drive._owner_links_active(request, USER, "pc-1")
    assert result is False
    entry = _only_entry(caplog, chat_pc_drive._LOG.name, event="chat_pc_drive",
                        stage="owner_links_active", exception="RuntimeError")
    assert entry["at"].endswith(":_broken")


async def test_owner_links_success_stays_silent(caplog):
    async def links(*, user_id):
        return [{"mesh_node_id": "pc-1", "state": "active", "user_id": user_id}]

    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        pc_device_pairing_store=SimpleNamespace(links_for_owner=links))))
    with caplog.at_level(logging.WARNING, logger=chat_pc_drive._LOG.name):
        result = await chat_pc_drive._owner_links_active(request, USER, "pc-1")
    assert result is True
    assert _records(caplog, chat_pc_drive._LOG.name) == []


# --- claw_routes: canonical owner resolution -----------------------------------------


async def test_canonical_owner_failure_logs_and_returns_none(monkeypatch, caplog):
    monkeypatch.setattr(claw_routes, "_resolve_canonical_owner_strict", _broken)
    with caplog.at_level(logging.WARNING, logger=claw_routes._logger.name):
        result = await claw_routes._resolve_canonical_owner(SimpleNamespace())
    assert result is None
    entry = _only_entry(caplog, claw_routes._logger.name, event="claw_routes",
                        stage="resolve_canonical_owner", exception="RuntimeError")
    assert entry["at"].endswith(":_broken")


async def test_canonical_owner_success_stays_silent(monkeypatch, caplog):
    async def resolve(request):
        return (USER, "tenant-1")

    monkeypatch.setattr(claw_routes, "_resolve_canonical_owner_strict", resolve)
    with caplog.at_level(logging.WARNING, logger=claw_routes._logger.name):
        result = await claw_routes._resolve_canonical_owner(SimpleNamespace())
    assert result == (USER, "tenant-1")
    assert _records(caplog, claw_routes._logger.name) == []


# --- claw_automation_rules_routes: signed-in owner --------------------------------


def test_automation_owner_failure_logs_and_returns_none(monkeypatch, caplog):
    def broken_owner(request):
        raise RuntimeError(BODY)

    monkeypatch.setattr(auth_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(auth_routes, "current_user_id", broken_owner)
    with caplog.at_level(logging.WARNING, logger=claw_automation_rules_routes._LOG.name):
        result = claw_automation_rules_routes._require_owner(SimpleNamespace())
    assert result is None
    entry = _only_entry(caplog, claw_automation_rules_routes._LOG.name,
                        event="claw_automation_rules_routes", stage="require_owner",
                        exception="RuntimeError")
    assert entry["at"].endswith(":broken_owner")


def test_automation_owner_success_stays_silent(monkeypatch, caplog):
    monkeypatch.setattr(auth_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(auth_routes, "current_user_id", lambda request: USER)
    with caplog.at_level(logging.WARNING, logger=claw_automation_rules_routes._LOG.name):
        result = claw_automation_rules_routes._require_owner(SimpleNamespace())
    assert result == USER
    assert _records(caplog, claw_automation_rules_routes._LOG.name) == []


# --- claw_automation_mutation_authority: current B54 session -----------------------


async def test_current_b54_session_failure_logs_and_returns_none(monkeypatch, caplog):
    monkeypatch.setattr(b54_canonical_session,
                        "resolve_current_b54_canonical_session", _broken)
    with caplog.at_level(
        logging.WARNING, logger=claw_automation_mutation_authority._LOG.name
    ):
        result = await claw_automation_mutation_authority._current_b54_session(
            SimpleNamespace())
    assert result is None
    entry = _only_entry(caplog, claw_automation_mutation_authority._LOG.name,
                        event="claw_automation_mutation_authority",
                        stage="current_b54_session", exception="RuntimeError")
    assert entry["at"].endswith(":_broken")


async def test_current_b54_session_success_stays_silent(monkeypatch, caplog):
    sentinel = object()

    async def resolve(request):
        return sentinel

    monkeypatch.setattr(b54_canonical_session,
                        "resolve_current_b54_canonical_session", resolve)
    with caplog.at_level(
        logging.WARNING, logger=claw_automation_mutation_authority._LOG.name
    ):
        result = await claw_automation_mutation_authority._current_b54_session(
            SimpleNamespace())
    assert result is sentinel
    assert _records(caplog, claw_automation_mutation_authority._LOG.name) == []


# --- connector_gateway_first_pairing_tls_review: forbidden header check -------------


def test_first_pair_headers_failure_logs_and_returns_false(caplog):
    class BrokenHeaders:
        def get(self, name):
            raise RuntimeError(BODY)

    with caplog.at_level(logging.WARNING, logger=first_pair_tls._LOG.name):
        result = first_pair_tls._first_pair_headers_clean(BrokenHeaders())
    assert result is False
    entry = _only_entry(caplog, first_pair_tls._LOG.name,
                        event="connector_gateway_first_pairing_tls_review",
                        stage="first_pair_headers_clean", exception="RuntimeError")
    assert entry["at"].endswith(":get")


def test_first_pair_headers_success_stays_silent(caplog):
    with caplog.at_level(logging.WARNING, logger=first_pair_tls._LOG.name):
        result = first_pair_tls._first_pair_headers_clean({})
    assert result is True
    assert _records(caplog, first_pair_tls._LOG.name) == []


# --- github_oauth_routes: owner lookup ---------------------------------------------


async def test_github_owner_failure_logs_and_returns_none(monkeypatch, caplog):
    monkeypatch.setattr(github_oauth_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(github_oauth_routes, "current_user_id", lambda request: USER)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        history_store=SimpleNamespace(get_user=_broken))))
    with caplog.at_level(logging.WARNING, logger=github_oauth_routes._LOG.name):
        result = await github_oauth_routes._owner(request)
    assert result is None
    entry = _only_entry(caplog, github_oauth_routes._LOG.name,
                        event="github_oauth_routes", stage="owner",
                        exception="RuntimeError")
    assert entry["at"].endswith(":_broken")


async def test_github_owner_success_stays_silent(monkeypatch, caplog):
    async def get_user(uid):
        return {"id": uid}

    monkeypatch.setattr(github_oauth_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(github_oauth_routes, "current_user_id", lambda request: USER)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        history_store=SimpleNamespace(get_user=get_user))))
    with caplog.at_level(logging.WARNING, logger=github_oauth_routes._LOG.name):
        result = await github_oauth_routes._owner(request)
    assert result == USER
    assert _records(caplog, github_oauth_routes._LOG.name) == []


# --- mcp_gateway_execution: managed PC system permission ---------------------------


async def test_pc_system_mode_failure_logs_and_returns_false(monkeypatch, caplog):
    async def admin(*, user_id):
        return True

    monkeypatch.setattr(platform_admin_authority, "platform_authority_for",
                        lambda request: SimpleNamespace(is_global_model_admin=admin))
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        pc_device_pairing_store=SimpleNamespace(is_managed_link=_broken))))
    with caplog.at_level(logging.WARNING, logger=mcp_gateway_execution._LOG.name):
        result = await mcp_gateway_execution._pc_system_mode_allowed(
            request, uid=USER, device_id="pc-1")
    assert result is False
    entry = _only_entry(caplog, mcp_gateway_execution._LOG.name,
                        event="mcp_gateway_execution",
                        stage="pc_system_mode_allowed", exception="RuntimeError")
    assert entry["at"].endswith(":_broken")


async def test_pc_system_mode_success_stays_silent(monkeypatch, caplog):
    async def admin(*, user_id):
        return True

    async def managed(*, user_id, mesh_node_id):
        return True

    monkeypatch.setattr(platform_admin_authority, "platform_authority_for",
                        lambda request: SimpleNamespace(is_global_model_admin=admin))
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        pc_device_pairing_store=SimpleNamespace(is_managed_link=managed))))
    with caplog.at_level(logging.WARNING, logger=mcp_gateway_execution._LOG.name):
        result = await mcp_gateway_execution._pc_system_mode_allowed(
            request, uid=USER, device_id="pc-1")
    assert result is True
    assert _records(caplog, mcp_gateway_execution._LOG.name) == []


# --- mcp_gateway_shell: admin check for recent job limit ---------------------------


async def test_pc_jobs_recent_admin_failure_logs_and_returns_false(monkeypatch, caplog):
    logger = logging.getLogger("test_10034_am.shell")
    monkeypatch.setattr(mcp_gateway_shell, "_LOGGER", logger)
    monkeypatch.setattr(platform_admin_authority, "platform_authority_for",
                        lambda request: SimpleNamespace(is_global_model_admin=_broken))
    with caplog.at_level(logging.WARNING, logger=logger.name):
        result = await mcp_gateway_shell._pc_jobs_recent_admin(
            SimpleNamespace(), {"user_id": USER})
    assert result is False
    entry = _only_entry(caplog, logger.name,
                        event="mcp_gateway_shell", stage="pc_jobs_recent_admin",
                        exception="RuntimeError")
    assert entry["at"].endswith(":_broken")


async def test_pc_jobs_recent_admin_success_stays_silent(monkeypatch, caplog):
    logger = logging.getLogger("test_10034_am.shell_ok")
    monkeypatch.setattr(mcp_gateway_shell, "_LOGGER", logger)

    async def admin(*, user_id):
        return True

    monkeypatch.setattr(platform_admin_authority, "platform_authority_for",
                        lambda request: SimpleNamespace(is_global_model_admin=admin))
    with caplog.at_level(logging.WARNING, logger=logger.name):
        result = await mcp_gateway_shell._pc_jobs_recent_admin(
            SimpleNamespace(), {"user_id": USER})
    assert result is True
    assert _records(caplog, logger.name) == []


# --- document_convert_routes: conversion grade fallback ----------------------------


async def test_conversion_grade_failure_logs_and_returns_free(monkeypatch, caplog):
    monkeypatch.setattr(document_convert_routes, "is_model_admin", _broken)
    with caplog.at_level(logging.WARNING, logger=document_convert_routes._LOG.name):
        result = await document_convert_routes._conversion_grade(
            SimpleNamespace(), USER)
    assert result == "free"
    entry = _only_entry(caplog, document_convert_routes._LOG.name,
                        event="document_convert_routes", stage="conversion_grade",
                        exception="RuntimeError")
    assert entry["at"].endswith(":_broken")


async def test_conversion_grade_success_stays_silent(monkeypatch, caplog):
    async def admin(request, user_id):
        return False

    async def grade(request, user_id):
        return "plus"

    monkeypatch.setattr(document_convert_routes, "is_model_admin", admin)
    monkeypatch.setattr(document_convert_routes, "verified_member_grade", grade)
    with caplog.at_level(logging.WARNING, logger=document_convert_routes._LOG.name):
        result = await document_convert_routes._conversion_grade(
            SimpleNamespace(), USER)
    assert result == "plus"
    assert _records(caplog, document_convert_routes._LOG.name) == []


# --- connector_retention: deleting stored originals --------------------------------


class _StoredObject:
    def __init__(self, key):
        self.key = key


class _Listing:
    def __init__(self, keys):
        self.objects = [_StoredObject(key) for key in keys]
        self.truncated = False
        self.cursor = None


class _Bucket:
    def __init__(self, *, fail_delete=False):
        self.fail_delete = fail_delete
        self.calls = 0

    async def list(self, options):
        self.calls += 1
        if self.calls == 1:
            prefix = options["prefix"]
            return _Listing([prefix + "original"])
        return _Listing([])

    async def delete(self, key):
        if self.fail_delete:
            raise RuntimeError(BODY)


async def test_drop_originals_failure_logs_and_keeps_count(caplog):
    prefix = connector_retention._original_prefix(CHAT_ID)
    assert prefix
    with caplog.at_level(logging.WARNING, logger=connector_retention._LOG.name):
        result = await connector_retention._drop_originals(
            _Bucket(fail_delete=True), CHAT_ID)
    assert result == (0, 1)
    entry = _only_entry(caplog, connector_retention._LOG.name,
                        event="connector_retention", stage="drop_originals",
                        exception="RuntimeError")
    assert entry["at"].endswith(":delete")


async def test_drop_originals_success_stays_silent(caplog):
    with caplog.at_level(logging.WARNING, logger=connector_retention._LOG.name):
        result = await connector_retention._drop_originals(
            _Bucket(fail_delete=False), CHAT_ID)
    assert result == (1, 0)
    assert _records(caplog, connector_retention._LOG.name) == []

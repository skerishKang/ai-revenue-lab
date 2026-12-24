"""#10034 chat remaining batch 3: 10 swallowed failures log kind and place only."""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from padiem_control_plane.auth_sessions import AuthSessionSnapshot, AuthSessionState
from padiem_control_plane.contracts import CanonicalSubjectRef, SubjectType

from app import connector_pending_pc_owner_rpc
from app import connector_retention
from app import desktop_conversation_authority
from app import dispatch_quota
from app import d1_sqlite
from app import expired_purge
from app import local_cpython
from app import local_r2

BODY = "synthetic-private-failure-marker"


def _records(caplog, logger_name):
    return [record for record in caplog.records if record.name == logger_name]


def _only_entry(caplog, logger_name, *, event, stage, exception="RuntimeError"):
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


def _broken_sync(*args, **kwargs):
    raise RuntimeError(BODY)


async def _quiet(*args, **kwargs):
    return None


# --- connector_pending_pc_owner_rpc._valid_owner -------------------------------------

def _snapshot():
    now = datetime.now(timezone.utc)
    return AuthSessionSnapshot(
        session_id="session.owner.1", product_id="b54-padiem-claw",
        subject=CanonicalSubjectRef(
            subject_type=SubjectType.USER, subject_id="subject.owner.1"),
        issued_at=now - timedelta(minutes=1),
        expires_at=now + timedelta(hours=1),
        state=AuthSessionState.ACTIVE, tenant_id="tenant.1",
    )


def test_pending_owner_valid_owner_failure_logs_false(monkeypatch, caplog):
    monkeypatch.setattr(AuthSessionSnapshot, "is_active", _broken_sync)
    with caplog.at_level(logging.WARNING, logger=connector_pending_pc_owner_rpc._LOG.name):
        result = connector_pending_pc_owner_rpc._valid_owner(_snapshot())
    assert result is False
    entry = _only_entry(
        caplog, connector_pending_pc_owner_rpc._LOG.name,
        event="connector_pending_pc_owner_rpc", stage="valid_owner")
    assert entry["at"].endswith(":_broken_sync")


def test_pending_owner_valid_owner_success_is_silent(caplog):
    with caplog.at_level(logging.WARNING, logger=connector_pending_pc_owner_rpc._LOG.name):
        result = connector_pending_pc_owner_rpc._valid_owner(_snapshot())
    assert result is True
    assert _records(caplog, connector_pending_pc_owner_rpc._LOG.name) == []


# --- connector_retention: _run_once_async queue cleanup and closer -------------------

def _patch_retention_runtime(monkeypatch, tmp_path, client, counts):
    monkeypatch.setattr(d1_sqlite, "SqliteD1", lambda connection: object())
    monkeypatch.setattr(
        d1_sqlite, "connect", lambda path: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(local_cpython, "local_data_dir", lambda: tmp_path)
    monkeypatch.setattr(local_r2, "ThreadedLocalDiskR2", lambda path: object())
    monkeypatch.setattr(
        connector_retention, "_host_in_flight_reader", lambda binding: (None, client))

    async def purge(connection, **kwargs):
        return counts

    monkeypatch.setattr(connector_retention, "purge_under_lock", purge)
    monkeypatch.setattr(connector_retention, "clear_purged_pc_records", _quiet)


_RETENTION_CALL_ENV = {
    "PADIEM_CHAT_CONNECTOR_CALL_RECORD_RETENTION_DAYS": "30",
    "PADIEM_CHAT_CONNECTOR_CONVERSATION_RETENTION_DAYS": "30",
}
_RETENTION_CONVERSATION_ENV = {
    "PADIEM_CHAT_CONNECTOR_CONVERSATION_RETENTION_DAYS": "30",
}


async def _run_retention_async(monkeypatch, tmp_path, client, env, counts):
    _patch_retention_runtime(monkeypatch, tmp_path, client, counts)
    periods = connector_retention.periods_from_env(env)
    return await connector_retention._run_once_async(periods, dry_run=False)


async def test_connector_retention_stale_search_failure_logs(monkeypatch, tmp_path, caplog):
    client = SimpleNamespace(call=_broken, aclose=_quiet)
    with caplog.at_level(logging.WARNING, logger=connector_retention._LOG.name):
        status = await _run_retention_async(
            monkeypatch, tmp_path, client, _RETENTION_CALL_ENV,
            {"conversations": 1, "originals": 0, "call_records": 0})
    assert status.startswith(connector_retention.STATUS_PREFIX + "ok ")
    entry = _only_entry(
        caplog, connector_retention._LOG.name,
        event="connector_retention", stage="run_once_async")
    assert entry["at"].endswith(":_broken")


async def test_connector_retention_client_close_failure_logs(monkeypatch, tmp_path, caplog):
    client = SimpleNamespace(call=_broken, aclose=_broken)
    with caplog.at_level(logging.WARNING, logger=connector_retention._LOG.name):
        status = await _run_retention_async(
            monkeypatch, tmp_path, client, _RETENTION_CONVERSATION_ENV,
            {"conversations": 1})
    assert status.startswith(connector_retention.STATUS_PREFIX + "ok ")
    entry = _only_entry(
        caplog, connector_retention._LOG.name,
        event="connector_retention", stage="run_once_async")
    assert entry["at"].endswith(":_broken")


async def test_connector_retention_async_success_is_silent(monkeypatch, tmp_path, caplog):
    client = SimpleNamespace(call=_quiet, aclose=_quiet)
    with caplog.at_level(logging.WARNING, logger=connector_retention._LOG.name):
        status = await _run_retention_async(
            monkeypatch, tmp_path, client, _RETENTION_CALL_ENV,
            {"conversations": 1, "originals": 0, "call_records": 0})
    assert status.startswith(connector_retention.STATUS_PREFIX + "ok ")
    assert _records(caplog, connector_retention._LOG.name) == []


# --- connector_retention.run_once ----------------------------------------------------

def test_connector_retention_run_once_entry_skip_logs(caplog):
    env = dict(_RETENTION_CONVERSATION_ENV)
    with caplog.at_level(logging.WARNING, logger=connector_retention._LOG.name):
        status = connector_retention.run_once(env)
    assert status == connector_retention.STATUS_PREFIX + "SKIPPED reason=cpython_host_entry_required"
    entry = _only_entry(
        caplog, connector_retention._LOG.name,
        event="connector_retention", stage="run_once", exception="ConfigError")
    assert entry["at"].endswith(":_entry_mode")


def test_connector_retention_run_once_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(connector_retention, "_run_once_async", _broken)
    env = dict(_RETENTION_CONVERSATION_ENV)
    env["PADIEM_CHAT_CPYTHON_HOST"] = "1"
    with caplog.at_level(logging.WARNING, logger=connector_retention._LOG.name):
        status = connector_retention.run_once(env)
    assert status == connector_retention.STATUS_PREFIX + "ERROR reason=connector_retention_failed"
    entry = _only_entry(
        caplog, connector_retention._LOG.name,
        event="connector_retention", stage="run_once")
    assert entry["at"].endswith(":_broken")


def test_connector_retention_run_once_disabled_is_silent(caplog):
    env = dict(_RETENTION_CONVERSATION_ENV)
    env["PADIEM_CHAT_CPYTHON_HOST"] = "1"
    env[connector_retention.DISABLED_ENV] = "1"
    with caplog.at_level(logging.WARNING, logger=connector_retention._LOG.name):
        status = connector_retention.run_once(env)
    assert status == connector_retention.STATUS_PREFIX + "SKIPPED reason=disabled_by_env"
    assert _records(caplog, connector_retention._LOG.name) == []


# --- desktop_conversation_authority --------------------------------------------------

class _ExplodingBoundary:
    def __getattr__(self, name):
        raise RuntimeError(BODY)


async def test_desktop_authority_port_read_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(
        desktop_conversation_authority, "binding_value",
        lambda env, name: _ExplodingBoundary())
    with caplog.at_level(
            logging.WARNING, logger=desktop_conversation_authority._LOG.name):
        authority, diagnostic = (
            desktop_conversation_authority
            .build_desktop_device_session_authority_with_diagnostic({}))
    assert authority is None
    assert diagnostic == desktop_conversation_authority.DESKTOP_AUTH_DIAG_PORT_INCOMPATIBLE
    entry = _only_entry(
        caplog, desktop_conversation_authority._LOG.name,
        event="desktop_conversation_authority",
        stage="build_desktop_device_session_authority_with_diagnostic")
    assert entry["at"].endswith(":__getattr__")


async def test_desktop_authority_construction_failure_logs(monkeypatch, caplog):
    boundary = SimpleNamespace(authenticate_device_session=lambda: None)
    monkeypatch.setattr(
        desktop_conversation_authority, "binding_value", lambda env, name: boundary)
    monkeypatch.setattr(
        desktop_conversation_authority, "BrokerAuthorityDeviceSessionAuthPort",
        _broken_sync)
    with caplog.at_level(
            logging.WARNING, logger=desktop_conversation_authority._LOG.name):
        authority, diagnostic = (
            desktop_conversation_authority
            .build_desktop_device_session_authority_with_diagnostic({}))
    assert authority is None
    assert diagnostic == desktop_conversation_authority.DESKTOP_AUTH_DIAG_CONSTRUCTION_FAILED
    entry = _only_entry(
        caplog, desktop_conversation_authority._LOG.name,
        event="desktop_conversation_authority",
        stage="build_desktop_device_session_authority_with_diagnostic")
    assert entry["at"].endswith(":_broken_sync")


async def test_desktop_authority_success_is_silent(monkeypatch, caplog):
    boundary = SimpleNamespace(authenticate_device_session=lambda: None)
    expected = object()
    monkeypatch.setattr(
        desktop_conversation_authority, "binding_value", lambda env, name: boundary)
    monkeypatch.setattr(
        desktop_conversation_authority, "BrokerAuthorityDeviceSessionAuthPort",
        lambda value: expected)
    with caplog.at_level(
            logging.WARNING, logger=desktop_conversation_authority._LOG.name):
        authority, diagnostic = (
            desktop_conversation_authority
            .build_desktop_device_session_authority_with_diagnostic({}))
    assert authority is expected
    assert diagnostic is None
    assert _records(caplog, desktop_conversation_authority._LOG.name) == []


# --- dispatch_quota._close_delegated_stream ------------------------------------------

async def test_dispatch_quota_close_failure_logs(caplog):
    stream = SimpleNamespace(aclose=_broken)
    with caplog.at_level(logging.WARNING, logger=dispatch_quota._LOG.name):
        result = await dispatch_quota._close_delegated_stream(stream)
    assert result is None
    entry = _only_entry(
        caplog, dispatch_quota._LOG.name,
        event="dispatch_quota", stage="close_delegated_stream")
    assert entry["at"].endswith(":_broken")


async def test_dispatch_quota_close_success_is_silent(caplog):
    stream = SimpleNamespace(aclose=_quiet)
    with caplog.at_level(logging.WARNING, logger=dispatch_quota._LOG.name):
        result = await dispatch_quota._close_delegated_stream(stream)
    assert result is None
    assert _records(caplog, dispatch_quota._LOG.name) == []


# --- expired_purge.run_once ----------------------------------------------------------

def test_expired_purge_run_once_entry_skip_logs(caplog):
    with caplog.at_level(logging.WARNING, logger=expired_purge._LOG.name):
        status = expired_purge.run_once({})
    assert status == expired_purge.STATUS_PREFIX + "SKIPPED reason=cpython_host_entry_required"
    entry = _only_entry(
        caplog, expired_purge._LOG.name,
        event="expired_purge", stage="run_once", exception="ConfigError")
    assert entry["at"].endswith(":_entry_mode")


def test_expired_purge_run_once_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(expired_purge, "_run_once_async", _broken)
    with caplog.at_level(logging.WARNING, logger=expired_purge._LOG.name):
        status = expired_purge.run_once({"PADIEM_CHAT_CPYTHON_HOST": "1"})
    assert status == expired_purge.STATUS_PREFIX + "ERROR reason=purge_failed"
    entry = _only_entry(
        caplog, expired_purge._LOG.name,
        event="expired_purge", stage="run_once")
    assert entry["at"].endswith(":_broken")


def test_expired_purge_run_once_success_is_silent(monkeypatch, caplog):
    async def ok(env, *, dry_run):
        return expired_purge.STATUS_PREFIX + "ok detail={}"

    monkeypatch.setattr(expired_purge, "_run_once_async", ok)
    with caplog.at_level(logging.WARNING, logger=expired_purge._LOG.name):
        status = expired_purge.run_once({"PADIEM_CHAT_CPYTHON_HOST": "1"})
    assert status == expired_purge.STATUS_PREFIX + "ok detail={}"
    assert _records(caplog, expired_purge._LOG.name) == []

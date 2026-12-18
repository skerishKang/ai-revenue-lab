"""#10034 chat remaining batch 6: 10 swallowed failures log kind and place only."""
from __future__ import annotations

import base64
import builtins
import json
import logging
import sys
import types
from types import SimpleNamespace

from app import auth_shadow_verify
from app import chat_pc_drive
from app import connector_account_shadow
from app import mcp_oauth
from app import retention_purge
from app import session_revocation_guard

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


# --- mcp_oauth._client_auth touch ----------------------------------------------------

_CLIENT_ID = "mcpc_" + "a" * 32


class _OAuthStore:
    def __init__(self, *, fail_touch):
        self.fail_touch = fail_touch
        self.touched = []

    async def get_oauth_client(self, client_id):
        return {"token_endpoint_auth_method": "none"}

    async def touch_oauth_client(self, client_id):
        self.touched.append(client_id)
        if self.fail_touch:
            raise RuntimeError(BODY)


async def test_mcp_oauth_client_auth_touch_failure_logs(monkeypatch, caplog):
    store = _OAuthStore(fail_touch=True)
    monkeypatch.setattr(mcp_oauth, "_store", lambda request: store)
    request = SimpleNamespace(headers={})
    with caplog.at_level(logging.WARNING, logger=mcp_oauth._LOG.name):
        client, error = await mcp_oauth._client_auth(request, {"client_id": _CLIENT_ID})
    assert error is None
    assert client == {"token_endpoint_auth_method": "none"}
    assert store.touched == [_CLIENT_ID]
    entry = _only_entry(
        caplog, mcp_oauth._LOG.name, event="mcp_oauth", stage="client_auth_touch")
    assert entry["at"].endswith(":touch_oauth_client")


async def test_mcp_oauth_client_auth_touch_success_is_silent(monkeypatch, caplog):
    store = _OAuthStore(fail_touch=False)
    monkeypatch.setattr(mcp_oauth, "_store", lambda request: store)
    request = SimpleNamespace(headers={})
    with caplog.at_level(logging.WARNING, logger=mcp_oauth._LOG.name):
        client, error = await mcp_oauth._client_auth(request, {"client_id": _CLIENT_ID})
    assert error is None
    assert client == {"token_endpoint_auth_method": "none"}
    assert _records(caplog, mcp_oauth._LOG.name) == []


# --- mcp_oauth._converted_owner_id ---------------------------------------------------

def _owner_request():
    identity = SimpleNamespace(resolve_connector_owner_scope=lambda *a, **k: None)
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        control_plane_identity_authority=identity)))


async def test_mcp_oauth_converted_owner_resolve_failure_logs_user_id(monkeypatch, caplog):
    monkeypatch.setattr(chat_pc_drive, "_resolve_chat_owner", _broken)
    with caplog.at_level(logging.WARNING, logger=mcp_oauth._LOG.name):
        result = await mcp_oauth._converted_owner_id(_owner_request(), "usr_1")
    assert result == "usr_1"
    entry = _only_entry(
        caplog, mcp_oauth._LOG.name,
        event="mcp_oauth", stage="converted_owner_id_resolve")
    assert entry["at"].endswith(":_broken")


async def test_mcp_oauth_converted_owner_scope_failure_logs_user_id(monkeypatch, caplog):
    async def resolve(request, user_id):
        return SimpleNamespace(session_id="sid_1"), "sub_1", "ws_1"

    monkeypatch.setattr(chat_pc_drive, "_resolve_chat_owner", resolve)
    monkeypatch.setattr(connector_account_shadow, "mode_connector_read", _broken)
    with caplog.at_level(logging.WARNING, logger=mcp_oauth._LOG.name):
        result = await mcp_oauth._converted_owner_id(_owner_request(), "usr_1")
    assert result == "usr_1"
    entry = _only_entry(
        caplog, mcp_oauth._LOG.name,
        event="mcp_oauth", stage="converted_owner_id_scope")
    assert entry["at"].endswith(":_broken")


async def test_mcp_oauth_converted_owner_success_is_silent(monkeypatch, caplog):
    async def resolve(request, user_id):
        return SimpleNamespace(session_id="sid_1"), "sub_1", "ws_1"

    async def read_scope(identity, scope, *, session_id):
        return {"owner_subject_id": "usr_1"}

    monkeypatch.setattr(chat_pc_drive, "_resolve_chat_owner", resolve)
    monkeypatch.setattr(connector_account_shadow, "mode_connector_read", read_scope)
    with caplog.at_level(logging.WARNING, logger=mcp_oauth._LOG.name):
        result = await mcp_oauth._converted_owner_id(_owner_request(), "usr_1")
    assert result == "usr_1"
    assert _records(caplog, mcp_oauth._LOG.name) == []


# --- retention_purge.run_once --------------------------------------------------------

def test_retention_purge_run_once_entry_skip_logs(caplog):
    with caplog.at_level(logging.WARNING, logger=retention_purge._LOG.name):
        status = retention_purge.run_once({})
    assert status == retention_purge.STATUS_PREFIX + "SKIPPED reason=cpython_host_entry_required"
    entry = _only_entry(
        caplog, retention_purge._LOG.name,
        event="retention_purge", stage="run_once", exception="ConfigError")
    assert entry["at"].endswith(":_entry_mode")


def test_retention_purge_run_once_disabled_is_silent(caplog):
    env = {
        "PADIEM_CHAT_CPYTHON_HOST": "1",
        retention_purge.DISABLED_ENV: "1",
    }
    with caplog.at_level(logging.WARNING, logger=retention_purge._LOG.name):
        status = retention_purge.run_once(env)
    assert status == retention_purge.STATUS_PREFIX + "SKIPPED reason=disabled_by_env"
    assert _records(caplog, retention_purge._LOG.name) == []


# --- auth_shadow_verify._decode_header_kid -------------------------------------------

def test_auth_shadow_decode_header_kid_failure_logs_none(monkeypatch, caplog):
    monkeypatch.setattr(base64, "urlsafe_b64decode", _broken_sync)
    with caplog.at_level(logging.WARNING, logger=auth_shadow_verify._LOG.name):
        result = auth_shadow_verify._decode_header_kid("synthetic.synthetic.synthetic")
    assert result is None
    entry = _only_entry(
        caplog, auth_shadow_verify._LOG.name,
        event="auth_shadow_verify", stage="decode_header_kid")
    assert entry["at"].endswith(":_broken_sync")


def test_auth_shadow_decode_header_kid_success_is_silent(caplog):
    token = _token_with_kid("kid1")
    with caplog.at_level(logging.WARNING, logger=auth_shadow_verify._LOG.name):
        result = auth_shadow_verify._decode_header_kid(token)
    assert result == "kid1"
    assert _records(caplog, auth_shadow_verify._LOG.name) == []


# --- session_revocation_guard._header ------------------------------------------------

class _BadScope:
    def get(self, key, default=None):
        if key == "headers":
            raise RuntimeError(BODY)
        return default


def test_session_guard_header_failure_logs_none(caplog):
    with caplog.at_level(logging.WARNING, logger=session_revocation_guard._LOG.name):
        result = session_revocation_guard._header(_BadScope(), b"x-test")
    assert result is None
    entry = _only_entry(
        caplog, session_revocation_guard._LOG.name,
        event="session_revocation_guard", stage="header")
    assert entry["at"].endswith(":get")


def test_session_guard_header_success_is_silent(caplog):
    scope = {"headers": [(b"x-test", b"value")]}
    with caplog.at_level(logging.WARNING, logger=session_revocation_guard._LOG.name):
        result = session_revocation_guard._header(scope, b"x-test")
    assert result == "value"
    assert _records(caplog, session_revocation_guard._LOG.name) == []


# --- session_revocation_guard.load_padiem_auth_verify_module -------------------------

def test_session_guard_load_verify_module_failure_logs_and_falls_back(monkeypatch, caplog):
    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "padiem_auth_verify":
            raise RuntimeError(BODY)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(session_revocation_guard, "_VERIFY_MODULE", None)
    monkeypatch.setattr(builtins, "__import__", fake_import)
    with caplog.at_level(logging.WARNING, logger=session_revocation_guard._LOG.name):
        module = session_revocation_guard.load_padiem_auth_verify_module()
    assert module is not None
    entry = _only_entry(
        caplog, session_revocation_guard._LOG.name,
        event="session_revocation_guard", stage="load_padiem_auth_verify_module")
    assert entry["at"].endswith(":fake_import")


def test_session_guard_load_verify_module_success_is_silent(monkeypatch, caplog):
    fake = types.ModuleType("padiem_auth_verify")

    class Verifier:
        def __init__(self, leeway_seconds=0):
            self.leeway_seconds = leeway_seconds

    fake.Verifier = Verifier
    monkeypatch.setitem(sys.modules, "padiem_auth_verify", fake)
    monkeypatch.setattr(session_revocation_guard, "_VERIFY_MODULE", None)
    with caplog.at_level(logging.WARNING, logger=session_revocation_guard._LOG.name):
        module = session_revocation_guard.load_padiem_auth_verify_module()
    assert module is fake
    assert _records(caplog, session_revocation_guard._LOG.name) == []


# --- session_revocation_guard._verify_access_token_locally ---------------------------

def _patch_verify_deps(monkeypatch, verifier_factory):
    monkeypatch.setattr(
        session_revocation_guard, "load_padiem_auth_verify_module",
        lambda: SimpleNamespace(_fetch=None))
    monkeypatch.setattr(
        session_revocation_guard, "get_local_token_verifier",
        lambda state: verifier_factory())


async def test_session_guard_get_verifier_failure_logs_unavailable(monkeypatch, caplog):
    def fail(state):
        raise RuntimeError(BODY)

    monkeypatch.setattr(
        session_revocation_guard, "load_padiem_auth_verify_module",
        lambda: SimpleNamespace(_fetch=None))
    monkeypatch.setattr(session_revocation_guard, "get_local_token_verifier", fail)
    with caplog.at_level(logging.WARNING, logger=session_revocation_guard._LOG.name):
        result = await session_revocation_guard._verify_access_token_locally(None, "token")
    assert result == (None, "unavailable")
    entry = _only_entry(
        caplog, session_revocation_guard._LOG.name,
        event="session_revocation_guard",
        stage="verify_access_token_locally_get_verifier")
    assert entry["at"].endswith(":fail")


async def test_session_guard_get_verifier_success_is_silent(monkeypatch, caplog):
    verifier = SimpleNamespace(verify=lambda raw: {"sub": "usr_1"})
    _patch_verify_deps(monkeypatch, lambda: verifier)
    with caplog.at_level(logging.WARNING, logger=session_revocation_guard._LOG.name):
        result = await session_revocation_guard._verify_access_token_locally(None, "token")
    assert result == ({"sub": "usr_1"}, "ok")
    assert _records(caplog, session_revocation_guard._LOG.name) == []


async def test_session_guard_local_verify_unexpected_failure_logs_unavailable(monkeypatch, caplog):
    verifier = SimpleNamespace(verify=_broken_sync)
    _patch_verify_deps(monkeypatch, lambda: verifier)
    with caplog.at_level(logging.WARNING, logger=session_revocation_guard._LOG.name):
        result = await session_revocation_guard._verify_access_token_locally(None, "token")
    assert result == (None, "unavailable")
    entry = _only_entry(
        caplog, session_revocation_guard._LOG.name,
        event="session_revocation_guard",
        stage="verify_access_token_locally_verify")
    assert entry["at"].endswith(":_broken_sync")


async def test_session_guard_local_verify_success_is_silent(monkeypatch, caplog):
    verifier = SimpleNamespace(verify=lambda raw: {"sub": "usr_1"})
    _patch_verify_deps(monkeypatch, lambda: verifier)
    with caplog.at_level(logging.WARNING, logger=session_revocation_guard._LOG.name):
        result = await session_revocation_guard._verify_access_token_locally(None, "token")
    assert result == ({"sub": "usr_1"}, "ok")
    assert _records(caplog, session_revocation_guard._LOG.name) == []


def _token_with_kid(kid):
    header = base64.urlsafe_b64encode(
        json.dumps({"alg": "ES256", "kid": kid}).encode("utf-8")
    ).rstrip(b"=").decode("ascii")
    return header + ".synthetic-payload.synthetic-signature"


def _cached_verifier(*, fail_refresh):
    return SimpleNamespace(
        cached=[{"kid": "kid1"}], until=100, clock=lambda: 50,
        _keys=_broken_sync if fail_refresh else (lambda refresh: None),
        verify=lambda raw: {"sub": "usr_1"},
        last_refresh_reason="jwks_refreshed",
    )


async def test_session_guard_refresh_ahead_failure_logs_and_continues(monkeypatch, caplog):
    _patch_verify_deps(monkeypatch, lambda: _cached_verifier(fail_refresh=True))
    with caplog.at_level(logging.WARNING, logger=session_revocation_guard._LOG.name):
        result = await session_revocation_guard._verify_access_token_locally(
            None, _token_with_kid("kid1"))
    assert result == ({"sub": "usr_1"}, "ok")
    entry = _only_entry(
        caplog, session_revocation_guard._LOG.name,
        event="session_revocation_guard",
        stage="verify_access_token_locally_refresh_ahead")
    assert entry["at"].endswith(":_broken_sync")


async def test_session_guard_refresh_ahead_success_is_silent(monkeypatch, caplog):
    _patch_verify_deps(monkeypatch, lambda: _cached_verifier(fail_refresh=False))
    with caplog.at_level(logging.WARNING, logger=session_revocation_guard._LOG.name):
        result = await session_revocation_guard._verify_access_token_locally(
            None, _token_with_kid("kid1"))
    assert result == ({"sub": "usr_1"}, "ok")
    assert _records(caplog, session_revocation_guard._LOG.name) == []

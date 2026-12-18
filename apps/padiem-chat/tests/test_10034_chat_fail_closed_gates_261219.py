"""#10034: Chat gates that swallowed failures and let the request through.

Three sites now refuse when their protection could not be evaluated; the
refresh allowed-session bookkeeping failure keeps its answer because it only
leaves the fresh session less cached (fail-closed), and it already logs.
Every site leaves one warning with kind and place only, and stays silent on
the normal path.
"""
from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace

from starlette.requests import Request

from app import config
from app import external_token_revoke
from app import oracle_mesh_engine_auth
from app import persona_key_routes
from app import shared_login_flow
from app import shared_session_revoke

MARK = "fixture-message-must-not-leak"
USER = "usr_" + "a" * 32
KEY_ROW = {
    "id": "pkey_fixture",
    "user_id": USER,
    "display_name": "Fixture Customer",
    "password_username": "fixture@example.test",
    "auth_provider": "password",
    "provider_subject": None,
}


def _records(caplog, logger):
    return [record for record in caplog.records if record.name == logger.name]


def _only_entry(caplog, logger, *, event, stage, exception="RuntimeError"):
    records = _records(caplog, logger)
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    message = records[0].getMessage()
    assert MARK not in message
    entry = json.loads(message)
    assert set(entry) == {"event", "stage", "exception", "at"}
    assert (entry["event"], entry["stage"], entry["exception"]) == (event, stage, exception)
    assert entry["at"]
    return entry


def _json(response):
    return json.loads(response.body)


# --- 1. persona_key_routes._failure: rate accounting failure refuses ---------------

class _Gate:
    def __init__(self, *, error=None, window=None):
        self.error = error
        self.window = window
        self.identifiers = []

    async def record_failure_window(self, *, identifier, raw_ip):
        self.identifiers.append((identifier, raw_ip))
        if self.error is not None:
            raise self.error
        return self.window


def _persona_request(gate):
    return SimpleNamespace(
        headers={"cf-connecting-ip": "198.51.100.7"},
        app=SimpleNamespace(state=SimpleNamespace(auth_abuse_gate=gate)),
    )


def test_persona_key_rate_accounting_error_refuses_and_logs(caplog):
    gate = _Gate(error=RuntimeError(MARK))
    request = _persona_request(gate)
    with caplog.at_level(logging.WARNING, logger=persona_key_routes.log.name):
        response = asyncio.run(persona_key_routes._failure(request))
    assert response.status_code == 503
    assert _json(response) == {"error": {"code": "auth_storage_error"}}
    assert gate.identifiers == [("persona-key:198.51.100.7", "198.51.100.7")]
    _only_entry(caplog, persona_key_routes.log, event="persona_key_routes",
                stage="failure_rate_limit")


def test_persona_key_rate_accounting_normal_stays_401_without_log(caplog):
    gate = _Gate(window=SimpleNamespace(identifier_failures=1, reason="normal"))
    request = _persona_request(gate)
    with caplog.at_level(logging.WARNING, logger=persona_key_routes.log.name):
        response = asyncio.run(persona_key_routes._failure(request))
    assert response.status_code == 401
    assert _json(response) == {"error": {"code": "persona_key_invalid"}}
    assert _records(caplog, persona_key_routes.log) == []


def test_persona_key_rate_unavailable_window_refuses(caplog):
    gate = _Gate(window=SimpleNamespace(
        identifier_failures=0, reason="authority_unavailable"))
    request = _persona_request(gate)
    with caplog.at_level(logging.WARNING, logger=persona_key_routes.log.name):
        response = asyncio.run(persona_key_routes._failure(request))
    assert response.status_code == 503
    assert _json(response) == {"error": {"code": "auth_storage_error"}}
    assert _records(caplog, persona_key_routes.log) == []


def test_persona_key_rate_limit_above_limit_stays_429_without_log(caplog):
    gate = _Gate(window=SimpleNamespace(
        identifier_failures=persona_key_routes.IDENTIFIER_DAILY_FAILURE_LIMIT + 1,
        reason="budget_spent"))
    request = _persona_request(gate)
    with caplog.at_level(logging.WARNING, logger=persona_key_routes.log.name):
        response = asyncio.run(persona_key_routes._failure(request))
    assert response.status_code == 429
    assert _json(response) == {"error": {"code": "persona_key_rate_limited"}}
    assert _records(caplog, persona_key_routes.log) == []


# --- 2. persona_key_routes.persona_key_login: unexpected shadow failure refuses ----

class _PersonaStore:
    def __init__(self):
        self.touched = []

    async def find_live_by_key(self, key):
        assert key == "fixture-key-value"
        return dict(KEY_ROW)

    async def touch(self, key_id):
        self.touched.append(key_id)


def _login_request(store):
    return SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(
            persona_key_store=store,
            settings=SimpleNamespace(session_max_age_seconds=3600),
        )),
    )


def _prepare_login(monkeypatch, *, shadow):
    store = _PersonaStore()
    calls = {"token": [], "shadow": []}

    async def body(request):
        return {"key": "fixture-key-value"}

    async def not_admin(authorizer, user_id):
        return False

    async def shadow_call(request, **kwargs):
        calls["shadow"].append(kwargs)
        if isinstance(shadow, Exception):
            raise shadow
        return shadow

    def token(settings, user_id, **kwargs):
        calls["token"].append((user_id, kwargs))
        return "fixture-session-value"

    monkeypatch.setattr(persona_key_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(persona_key_routes, "_json_body", body)
    monkeypatch.setattr(persona_key_routes, "KEY_RE",
                        SimpleNamespace(fullmatch=lambda value: object()))
    monkeypatch.setattr(persona_key_routes, "account_is_admin", not_admin)
    monkeypatch.setattr(persona_key_routes, "_write_identity_shadow_after_login", shadow_call)
    monkeypatch.setattr(persona_key_routes, "create_session_token", token)
    monkeypatch.setattr(persona_key_routes, "session_cookie_kwargs", lambda settings: {})
    return store, calls


def test_persona_key_login_shadow_error_refuses_and_logs(monkeypatch, caplog):
    store, calls = _prepare_login(monkeypatch, shadow=RuntimeError(MARK))
    request = _login_request(store)
    with caplog.at_level(logging.WARNING, logger=persona_key_routes.log.name):
        response = asyncio.run(persona_key_routes.persona_key_login(request))
    assert response.status_code == 503
    assert _json(response) == {"error": {"code": "auth_storage_error"}}
    assert not any(name == b"set-cookie" for name, _value in response.raw_headers)
    assert calls["token"] == [] and store.touched == []
    assert len(calls["shadow"]) == 1
    _only_entry(caplog, persona_key_routes.log, event="persona_key_routes",
                stage="persona_key_login_identity_shadow")


def test_persona_key_login_normal_issues_cookie_without_log(monkeypatch, caplog):
    store, calls = _prepare_login(monkeypatch, shadow="fixture-canonical-sid")
    request = _login_request(store)
    with caplog.at_level(logging.WARNING, logger=persona_key_routes.log.name):
        response = asyncio.run(persona_key_routes.persona_key_login(request))
    assert response.status_code == 200
    assert _json(response)["ok"] is True
    assert any(name == b"set-cookie" for name, _value in response.raw_headers)
    assert calls["token"] == [(USER, {
        "canonical_session_id": "fixture-canonical-sid", "persona_key_id": "pkey_fixture",
    })]
    assert store.touched == ["pkey_fixture"]
    assert _records(caplog, persona_key_routes.log) == []


# --- 3. oracle_mesh_engine_auth: directory lookup error must not fall back to map ---

class _Source:
    configured = True
    execution_mode = "mesh"

    def __init__(self):
        self.asked = []

    def command_target(self, *, account_ref, device_id=None):
        self.asked.append((account_ref, device_id))
        return {
            "account_ref": account_ref,
            "device_id": "pc@mesh+7",
            "node_ref": "pc@mesh+7",
            "file_path": "C:/approved-folder/example.txt",
            "command_exec": True,
        }


class _Identity:
    async def resolve_connector_owner_scope(self, *, session_id):
        return {"account_ref": "acct_fixture", "workspace_ref": "ws_fixture"}


class _Pairing:
    def __init__(self, *, error=None, links=None):
        self.error = error
        self.links = list(links or [])
        self.asked = []

    async def links_for_owner(self, *, user_id):
        self.asked.append(user_id)
        if self.error is not None:
            raise self.error
        return list(self.links)


def _mesh_request(pairing):
    state = SimpleNamespace(
        oracle_mesh_return_source=_Source(),
        control_plane_identity_authority=_Identity(),
        pc_device_pairing_store=pairing,
    )
    return SimpleNamespace(app=SimpleNamespace(state=state))


def _resolve_mesh(request):
    return asyncio.run(oracle_mesh_engine_auth._engine_pc_files_target(
        request, session=SimpleNamespace(session_id="sess_fixture"),
        selected_device_id=None, user_id=USER,
    ))


def test_directory_lookup_error_refuses_instead_of_map_fallback(caplog):
    request = _mesh_request(_Pairing(error=RuntimeError(MARK)))
    with caplog.at_level(logging.WARNING, logger=oracle_mesh_engine_auth._LOG.name):
        target, refusal = _resolve_mesh(request)
    assert target is None
    assert refusal.status_code == 503
    assert _json(refusal)["error"]["code"] == "oracle_mesh_device_directory_unavailable"
    assert request.app.state.oracle_mesh_return_source.asked == []
    assert request.app.state.pc_device_pairing_store.asked == [USER]
    _only_entry(caplog, oracle_mesh_engine_auth._LOG,
                event="oracle_mesh_engine_auth", stage="pc_files_directory_target")


def test_directory_empty_normal_still_uses_map_without_log(caplog):
    request = _mesh_request(_Pairing(links=[]))
    with caplog.at_level(logging.WARNING, logger=oracle_mesh_engine_auth._LOG.name):
        target, refusal = _resolve_mesh(request)
    assert refusal is None
    assert target["authorized"] is True
    assert target["target"]["node_ref"] == "pc@mesh+7"
    assert len(request.app.state.oracle_mesh_return_source.asked) == 1
    assert _records(caplog, oracle_mesh_engine_auth._LOG) == []


# --- 4. shared_login_flow.refresh: allowed-session record failure is safe + logged --

class _LoginCache:
    def __init__(self, *, error=None):
        self.error = error
        self.calls = []

    async def record_allowed_session(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error


class _Crypto:
    async def sign(self, key, data):
        return b"x" * 64


def _refresh_flow(monkeypatch, cache):
    async def exchange(url, data):
        return {"access_token": "fixture-access", "refresh_token": "fixture-refresh"}

    async def resolve(request, access):
        return USER

    async def issue_session(request, user, access, refresh):
        raise AssertionError("refresh must not issue a login session")

    async def verify(token):
        return {"sessionId": "fixture-session"}

    async def pending(request, user_id):
        return False

    async def flushed(request, user_id):
        return True

    monkeypatch.setattr(config, "session_local_verify_enabled", lambda settings: True)
    monkeypatch.setattr(shared_session_revoke, "has_pending", pending)
    monkeypatch.setattr(shared_session_revoke, "flush_pending", flushed)
    monkeypatch.setattr(external_token_revoke, "flush_pending", flushed)
    flow = shared_login_flow.SharedLoginFlow(
        state_key=b"k" * 32, client_id="b62", kid="fixture",
        client_jwk={"kty": "EC", "crv": "P-256", "x": "x", "y": "y", "d": "d"},
        operator_guard=lambda request: True, legacy_user=lambda request: None,
        comparator=lambda *args: None, exchange=exchange, crypto=_Crypto(),
        resolve_account=resolve, issue_session=issue_session, clock=lambda: 1000,
    )
    flow.auth = SimpleNamespace(verifier=SimpleNamespace(verify=verify))
    scope = {
        "type": "http", "method": "POST", "path": "/auth/shared/refresh",
        "query_string": b"",
        "headers": [
            (b"cookie", (shared_login_flow.REFRESH_COOKIE + "=fixture-refresh").encode()),
            (b"origin", b"https://chat.padiem.net"),
        ],
        "app": SimpleNamespace(state=SimpleNamespace(auth_validation_cache=cache)),
    }
    return asyncio.run(flow.refresh(Request(scope)))


def test_refresh_allowed_session_record_error_keeps_200_and_logs(monkeypatch, caplog):
    cache = _LoginCache(error=RuntimeError(MARK))
    with caplog.at_level(logging.WARNING, logger=shared_login_flow.logger.name):
        response = _refresh_flow(monkeypatch, cache)
    assert response.status_code == 200
    assert response.headers.getlist("set-cookie")
    assert len(cache.calls) == 1
    _only_entry(caplog, shared_login_flow.logger, event="shared_login_flow",
                stage="refresh_record_allowed_session")


def test_refresh_allowed_session_record_normal_is_silent(monkeypatch, caplog):
    cache = _LoginCache()
    with caplog.at_level(logging.WARNING, logger=shared_login_flow.logger.name):
        response = _refresh_flow(monkeypatch, cache)
    assert response.status_code == 200
    assert response.headers.getlist("set-cookie")
    assert len(cache.calls) == 1
    assert _records(caplog, shared_login_flow.logger) == []

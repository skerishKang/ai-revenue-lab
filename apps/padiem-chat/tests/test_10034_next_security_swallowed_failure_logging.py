"""#10034 다음 10곳: 인증·세션·비밀·허용 목록 실패에 한 줄 기록을 남긴다.

반환값과 동작은 바꾸지 않는다. 각 곳은 오류일 때 event/stage/exception/at
네 필드 한 줄만 남기고, 정상 경로에서는 아무것도 남기지 않는다.
"""
from __future__ import annotations

import base64
import json
import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from app import auth
from app import auth_routes
from app import control_plane_identity
from app import conversation_model_options
from app import cpython_shared_login
from app import github_oauth_store
from app import oracle_mesh_source
from app import shared_auth_adapter
from app import shared_auth_compare_flow
from app import shared_login_flow
from app import worker_config

USER = "usr_" + "b" * 32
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


def _request(*, authority=True, shadow=True):
    state = SimpleNamespace(
        control_plane_identity_authority=object() if authority else None,
        identity_shadow_store=SimpleNamespace(save_projection=_noop) if shadow else None,
        settings=SimpleNamespace(session_max_age_seconds=60),
    )
    return SimpleNamespace(app=SimpleNamespace(state=state))


async def _noop(*args, **kwargs):
    return None


async def _broken(*args, **kwargs):
    raise RuntimeError(BODY)


# --- auth_routes: shared identity shadow ------------------------------------------------


async def test_shared_shadow_failure_logs_and_returns_none(monkeypatch, caplog):
    monkeypatch.setattr(control_plane_identity, "bridge_verified_canonical_subject", _broken)
    now = datetime.now(timezone.utc)
    with caplog.at_level(logging.WARNING, logger=auth_routes._LOG.name):
        result = await auth_routes._write_shared_identity_shadow_after_login(
            _request(), product_user_id=USER, canonical_subject_id="sub_1",
            authenticated_at=now, expires_at=now + timedelta(minutes=5))
    assert result is None
    entry = _only_entry(caplog, auth_routes._LOG.name, event="auth_routes",
                        stage="write_shared_identity_shadow_after_login",
                        exception="RuntimeError")
    assert entry["at"].endswith(":_broken")


async def test_shared_shadow_success_stays_silent(monkeypatch, caplog):
    async def bridged(*args, **kwargs):
        return SimpleNamespace(auth_session=SimpleNamespace(session_id="sess-1"))

    monkeypatch.setattr(control_plane_identity, "bridge_verified_canonical_subject", bridged)
    now = datetime.now(timezone.utc)
    with caplog.at_level(logging.WARNING, logger=auth_routes._LOG.name):
        result = await auth_routes._write_shared_identity_shadow_after_login(
            _request(), product_user_id=USER, canonical_subject_id="sub_1",
            authenticated_at=now, expires_at=now + timedelta(minutes=5))
    assert result == "sess-1"
    assert _records(caplog, auth_routes._LOG.name) == []


# --- auth_routes: B54 after password and Google login -----------------------------------


def _producer(establish):
    return SimpleNamespace(establish=establish)


async def test_b54_password_login_failure_logs_and_returns_none(monkeypatch, caplog):
    async def establish(owner):
        return await _broken()

    monkeypatch.setattr(auth_routes, "b54_canonical_session_producer",
                        lambda **kwargs: _producer(establish))
    monkeypatch.setattr(auth_routes.B54ServerAuthenticatedOwner, "from_password_credential",
                        classmethod(lambda cls, credential: "owner"))
    with caplog.at_level(logging.WARNING, logger=auth_routes._LOG.name):
        result = await auth_routes.establish_b54_canonical_session_after_login(
            _request(), SimpleNamespace())
    assert result is None
    entry = _only_entry(caplog, auth_routes._LOG.name, event="auth_routes",
                        stage="establish_b54_canonical_session_after_login",
                        exception="RuntimeError")
    assert entry["at"].endswith(":_broken")


async def test_b54_password_login_success_stays_silent(monkeypatch, caplog):
    async def establish(owner):
        return "b54-session"

    monkeypatch.setattr(auth_routes, "b54_canonical_session_producer",
                        lambda **kwargs: _producer(establish))
    monkeypatch.setattr(auth_routes.B54ServerAuthenticatedOwner, "from_password_credential",
                        classmethod(lambda cls, credential: "owner"))
    with caplog.at_level(logging.WARNING, logger=auth_routes._LOG.name):
        result = await auth_routes.establish_b54_canonical_session_after_login(
            _request(), SimpleNamespace())
    assert result == "b54-session"
    assert _records(caplog, auth_routes._LOG.name) == []


async def test_b54_google_owner_build_failure_logs_and_returns_none(monkeypatch, caplog):
    def broken_owner(**kwargs):
        raise RuntimeError(BODY)

    monkeypatch.setattr(auth_routes, "b54_canonical_session_producer",
                        lambda **kwargs: _producer(_noop))
    monkeypatch.setattr(auth_routes.B54ServerAuthenticatedOwner,
                        "from_verified_google_identity", broken_owner)
    with caplog.at_level(logging.WARNING, logger=auth_routes._LOG.name):
        result = await auth_routes.establish_b54_canonical_session_after_google_login(
            _request(), USER, {"verified_email": "true"})
    assert result is None
    entry = _only_entry(caplog, auth_routes._LOG.name, event="auth_routes",
                        stage="google_login_owner_build", exception="RuntimeError")
    assert entry["at"].endswith(":broken_owner")


async def test_b54_google_establish_failure_logs_and_returns_none(monkeypatch, caplog):
    async def establish(owner):
        return await _broken()

    monkeypatch.setattr(auth_routes, "b54_canonical_session_producer",
                        lambda **kwargs: _producer(establish))
    monkeypatch.setattr(auth_routes.B54ServerAuthenticatedOwner,
                        "from_verified_google_identity", lambda **kwargs: "owner")
    with caplog.at_level(logging.WARNING, logger=auth_routes._LOG.name):
        result = await auth_routes.establish_b54_canonical_session_after_google_login(
            _request(), USER, {"verified_email": "true"})
    assert result is None
    entry = _only_entry(caplog, auth_routes._LOG.name, event="auth_routes",
                        stage="google_login_session_establish", exception="RuntimeError")
    assert entry["at"].endswith(":_broken")


async def test_b54_google_login_success_stays_silent(monkeypatch, caplog):
    async def establish(owner):
        return "google-session"

    monkeypatch.setattr(auth_routes, "b54_canonical_session_producer",
                        lambda **kwargs: _producer(establish))
    monkeypatch.setattr(auth_routes.B54ServerAuthenticatedOwner,
                        "from_verified_google_identity", lambda **kwargs: "owner")
    with caplog.at_level(logging.WARNING, logger=auth_routes._LOG.name):
        result = await auth_routes.establish_b54_canonical_session_after_google_login(
            _request(), USER, {"verified_email": "true"})
    assert result == "google-session"
    assert _records(caplog, auth_routes._LOG.name) == []


# --- shared_login_flow: attach Chat default session -------------------------------------


async def test_attach_chat_session_failure_logs_and_returns_none(caplog):
    verifier = SimpleNamespace(verify=lambda access: (_ for _ in ()).throw(RuntimeError(BODY)))
    with caplog.at_level(logging.WARNING, logger=shared_login_flow.logger.name):
        result = await shared_login_flow.attach_chat_default_session(
            SimpleNamespace(), _request(), user_id=USER, access="a", verifier=verifier)
    assert result is None
    entry = _only_entry(caplog, shared_login_flow.logger.name, event="shared_login_flow",
                        stage="attach_chat_default_session", exception="RuntimeError")
    assert entry["at"].endswith(":<genexpr>")


async def test_attach_chat_session_success_stays_silent(monkeypatch, caplog):
    async def shadow(*args, **kwargs):
        return "sess-9"

    class Response:
        cookie = None

        def set_cookie(self, key, value, **kwargs):
            self.cookie = (key, value, kwargs)

    monkeypatch.setattr(auth_routes, "_write_shared_identity_shadow_after_login", shadow)
    monkeypatch.setattr(auth, "create_session_token", lambda *args, **kwargs: "token")
    monkeypatch.setattr(auth, "session_cookie_kwargs", lambda settings: {"path": "/"})
    request = _request()
    request.app.state.settings.session_secret = "session-material"
    response = Response()
    verifier = SimpleNamespace(verify=lambda access: {"accountId": "sub_1"})
    with caplog.at_level(logging.WARNING, logger=shared_login_flow.logger.name):
        result = await shared_login_flow.attach_chat_default_session(
            response, request, user_id=USER, access="a", verifier=verifier)
    assert result == "sess-9"
    assert response.cookie[0] == auth.SESSION_COOKIE
    assert _records(caplog, shared_login_flow.logger.name) == []


# --- shared_login_flow: worker shared login composition ---------------------------------


def _worker_env(monkeypatch, private):
    values = {
        "PADIEM_CHAT_SHARED_LOGIN_ENABLED": "true",
        "PADIEM_CHAT_SHARED_AUTH_CLIENT_PRIVATE_JWK": private,
        "PADIEM_CHAT_SHARED_AUTH_COMPARE_STATE_KEY": "state-key",
        "PADIEM_CHAT_SHARED_AUTH_CLIENT_KID": "kid",
        "PADIEM_CHAT_SHARED_AUTH_CLIENT_ID": "b62",
        "PADIEM_CHAT_PUBLIC_BASE_URL": "https://chat.example",
    }
    monkeypatch.setattr(worker_config, "binding_value", lambda env, name: values.get(name, ""))
    async def resolve(env, name):
        return values.get(name, "")
    monkeypatch.setattr(worker_config, "resolve_secret_binding", resolve)


async def test_worker_shared_login_failure_logs_and_returns_none(monkeypatch, caplog, capsys):
    _worker_env(monkeypatch, "{not-json")
    monkeypatch.setattr(shared_auth_compare_flow, "WorkerJwksVerifier",
                        lambda **kwargs: object())
    monkeypatch.setattr(shared_auth_adapter, "SharedChatAuth",
                        lambda **kwargs: SimpleNamespace(user_id="uid"))
    monkeypatch.setattr(shared_login_flow, "_un64", lambda raw: b"state")
    with caplog.at_level(logging.WARNING, logger=shared_login_flow.logger.name):
        result = await shared_login_flow.create_worker_shared_login_flow({}, object())
    assert result is None
    entry = _only_entry(caplog, shared_login_flow.logger.name, event="shared_login_flow",
                        stage="create_worker_shared_login_flow", exception="JSONDecodeError")
    assert entry["at"].endswith(":raw_decode")
    assert "shared_login: unavailable" in capsys.readouterr().out


async def test_worker_shared_login_success_stays_silent(monkeypatch, caplog):
    _worker_env(monkeypatch, "{}")
    monkeypatch.setattr(shared_login_flow, "_un64", lambda raw: b"state")
    monkeypatch.setattr(shared_login_flow, "parse_extra_origins", lambda raw: ())
    monkeypatch.setattr(shared_login_flow, "SharedLoginFlow",
                        lambda **kwargs: SimpleNamespace(**kwargs))
    monkeypatch.setattr(shared_auth_compare_flow, "WorkerJwksVerifier",
                        lambda **kwargs: object())
    monkeypatch.setattr(shared_auth_adapter, "SharedChatAuth",
                        lambda **kwargs: SimpleNamespace(user_id="uid"))
    with caplog.at_level(logging.WARNING, logger=shared_login_flow.logger.name):
        flow = await shared_login_flow.create_worker_shared_login_flow({}, object())
    assert flow is not None
    assert _records(caplog, shared_login_flow.logger.name) == []


# --- cpython_shared_login: host shared login composition --------------------------------


def _host_env(private):
    return {
        "PADIEM_CHAT_SHARED_LOGIN_ENABLED": "true",
        "PADIEM_CHAT_SHARED_AUTH_CLIENT_PRIVATE_JWK": private,
        "PADIEM_CHAT_SHARED_AUTH_COMPARE_STATE_KEY": "state-key",
        "PADIEM_CHAT_SHARED_AUTH_CLIENT_KID": "kid",
        "PADIEM_CHAT_SHARED_AUTH_CLIENT_ID": "b62",
    }


def test_host_shared_login_failure_logs_and_returns_none(caplog, capsys):
    with caplog.at_level(logging.WARNING, logger=cpython_shared_login._LOG.name):
        result = cpython_shared_login.create_host_shared_login_flow(
            _host_env("{not-json"), object(), "https://chat.example")
    assert result is None
    entry = _only_entry(caplog, cpython_shared_login._LOG.name, event="cpython_shared_login",
                        stage="create_host_shared_login_flow", exception="JSONDecodeError")
    assert entry["at"].endswith(":raw_decode")
    assert "shared_login: unavailable" in capsys.readouterr().out


def test_host_shared_login_success_stays_silent(monkeypatch, caplog):
    monkeypatch.setattr(cpython_shared_login, "_un64", lambda raw: b"state")
    monkeypatch.setattr(cpython_shared_login, "parse_extra_origins", lambda raw: ())
    monkeypatch.setattr(cpython_shared_login, "NativeES256Signer",
                        lambda: SimpleNamespace(prepare=lambda jwk: None))
    monkeypatch.setattr(cpython_shared_login, "NativeTokenVerifier", lambda client_id: object())
    monkeypatch.setattr(cpython_shared_login, "SharedChatAuth",
                        lambda **kwargs: SimpleNamespace(user_id="uid"))
    monkeypatch.setattr(cpython_shared_login, "ReusableHttpxTokenExchange", lambda: object())
    monkeypatch.setattr(cpython_shared_login, "SharedLoginFlow",
                        lambda **kwargs: SimpleNamespace(**kwargs))
    with caplog.at_level(logging.WARNING, logger=cpython_shared_login._LOG.name):
        flow = cpython_shared_login.create_host_shared_login_flow(
            _host_env("{}"), object(), "https://chat.example")
    assert flow is not None
    assert _records(caplog, cpython_shared_login._LOG.name) == []


# --- github_oauth_store: token pair -----------------------------------------------------


async def test_github_token_pair_failure_logs_and_returns_none(monkeypatch, caplog):
    store = github_oauth_store.D1GitHubOAuthStore.__new__(github_oauth_store.D1GitHubOAuthStore)

    async def first(*args, **kwargs):
        return {"sealed_credential": "not-base64!",
                "access_expires_at": "9999999999", "refresh_expires_at": "9999999999"}

    store._first = first
    with caplog.at_level(logging.WARNING, logger=github_oauth_store._LOG.name):
        result = await store.token_pair(USER)
    assert result is None
    _only_entry(caplog, github_oauth_store._LOG.name, event="github_oauth_store",
                stage="token_pair", exception="Error")


async def test_github_token_pair_success_stays_silent(monkeypatch, caplog):
    store = github_oauth_store.D1GitHubOAuthStore.__new__(github_oauth_store.D1GitHubOAuthStore)
    sealed = base64.b64encode(b"0123456789ab" + b"payload")

    async def first(*args, **kwargs):
        return {"sealed_credential": sealed.decode("ascii"),
                "access_expires_at": "9999999999", "refresh_expires_at": "9999999999"}

    async def decrypt(**kwargs):
        return b'{"access_token":"access-value","refresh_token":"refresh-value"}'

    store._first = first
    store.cipher = SimpleNamespace(decrypt=decrypt)
    store.key = b"key"
    with caplog.at_level(logging.WARNING, logger=github_oauth_store._LOG.name):
        result = await store.token_pair(USER)
    assert result["access_token"] == "access-value"
    assert result["refresh_expires_at"] == 9999999999
    assert _records(caplog, github_oauth_store._LOG.name) == []


# --- oracle_mesh_source: optional secret ------------------------------------------------


async def test_optional_secret_failure_logs_and_returns_none(caplog):
    class Broken:
        def get(self):
            raise RuntimeError(BODY)

    with caplog.at_level(logging.WARNING, logger=oracle_mesh_source._LOG.name):
        result = await oracle_mesh_source._resolve_optional_secret(Broken())
    assert result is None
    entry = _only_entry(caplog, oracle_mesh_source._LOG.name, event="oracle_mesh_source",
                        stage="resolve_optional_secret", exception="RuntimeError")
    assert entry["at"].endswith(":get")


async def test_optional_secret_success_stays_silent(caplog):
    raw = SimpleNamespace(get=lambda: "watch-value")
    with caplog.at_level(logging.WARNING, logger=oracle_mesh_source._LOG.name):
        result = await oracle_mesh_source._resolve_optional_secret(raw)
    assert result == "watch-value"
    assert _records(caplog, oracle_mesh_source._LOG.name) == []


# --- conversation_model_options: Max allowlist ------------------------------------------


def test_model_allowlist_failure_logs_and_returns_none(tmp_path, caplog):
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        settings=SimpleNamespace(model_allowlist_path=str(tmp_path / "missing.json")))))
    with caplog.at_level(logging.WARNING, logger=conversation_model_options._LOG.name):
        result = conversation_model_options._max_model_allowlist(request)
    assert result is None
    entry = _only_entry(caplog, conversation_model_options._LOG.name,
                        event="conversation_model_options", stage="max_model_allowlist",
                        exception="FileNotFoundError")
    assert entry["at"].endswith(":open")


def test_model_allowlist_success_stays_silent(tmp_path, caplog):
    path = tmp_path / "allowlist.json"
    path.write_text(json.dumps({"max": ["alpha", "beta", "alpha"]}), encoding="utf-8")
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        settings=SimpleNamespace(model_allowlist_path=str(path)))))
    with caplog.at_level(logging.WARNING, logger=conversation_model_options._LOG.name):
        result = conversation_model_options._max_model_allowlist(request)
    assert result == ("alpha", "beta")
    assert _records(caplog, conversation_model_options._LOG.name) == []

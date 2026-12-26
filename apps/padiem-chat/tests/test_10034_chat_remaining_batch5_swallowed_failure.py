"""#10034 chat remaining batch 5: 10 swallowed failures log kind and place only."""
from __future__ import annotations

import json
import logging
import time
from types import SimpleNamespace

import pytest
from starlette.responses import RedirectResponse

from app import auth_validation_cache
from app import platform_model_authority
from app import session_identity_cache
from app import session_revocation_guard
from app import shared_auth_compare_flow
from app import shared_login_flow
from app import shared_session_revoke
from app import usage_exemption
from app import usage_gate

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


# --- shared_auth_compare_flow.exchange_with_httpx rejection body ---------------------

class _StreamContext:
    def __init__(self, response):
        self.response = response

    async def __aenter__(self):
        return self.response

    async def __aexit__(self, *args):
        return False


class _ExchangeClient:
    def __init__(self, response):
        self.response = response

    def stream(self, *args, **kwargs):
        return _StreamContext(self.response)


class _RejectingResponse:
    status_code = 400
    headers = {}

    def __init__(self, chunks):
        self.chunks = chunks

    def aiter_bytes(self):
        return self.chunks()


async def _broken_chunks():
    raise RuntimeError(BODY)
    yield b""


async def _invalid_grant_chunks():
    yield b'{"error":"invalid_grant"}'


async def test_compare_exchange_rejection_body_failure_logs_and_raises(caplog):
    response = _RejectingResponse(_broken_chunks)
    client = _ExchangeClient(response)
    with caplog.at_level(logging.WARNING, logger=shared_auth_compare_flow._LOG.name):
        with pytest.raises(ValueError, match="exchange_unavailable"):
            await shared_auth_compare_flow.exchange_with_httpx(
                shared_auth_compare_flow.TOKEN_URL, {}, client=client)
    entry = _only_entry(
        caplog, shared_auth_compare_flow._LOG.name,
        event="shared_auth_compare_flow", stage="exchange_rejection_body")
    assert entry["at"].endswith(":_broken_chunks")


async def test_compare_exchange_rejection_valid_body_is_silent(caplog):
    response = _RejectingResponse(_invalid_grant_chunks)
    client = _ExchangeClient(response)
    with caplog.at_level(logging.WARNING, logger=shared_auth_compare_flow._LOG.name):
        with pytest.raises(ValueError, match="invalid_grant"):
            await shared_auth_compare_flow.exchange_with_httpx(
                shared_auth_compare_flow.TOKEN_URL, {}, client=client)
    assert _records(caplog, shared_auth_compare_flow._LOG.name) == []


# --- shared_auth_compare_flow.ComparisonFlow.callback --------------------------------

def _comparison_flow(*, guard_value=True, comparator_value="MATCH"):
    async def guard(request):
        return guard_value

    async def legacy_user(request):
        return "usr_1"

    async def comparator(request, token_value):
        return comparator_value

    async def exchange(url, data):
        return {"access_token": "synthetic-access-value"}

    async def sign(key, signed):
        return b"x" * 64

    return shared_auth_compare_flow.ComparisonFlow(
        state_key=b"k" * 32, client_id="b62",
        client_jwk={"kty": "EC", "crv": "P-256", "x": "synthetic-x", "y": "synthetic-y", "d": "synthetic-d"},
        kid="synthetic-kid", operator_guard=guard, legacy_user=legacy_user,
        comparator=comparator, exchange=exchange,
        crypto=SimpleNamespace(sign=sign),
    )


class _QueryParams:
    def __init__(self, values):
        self.values = values

    def getlist(self, name):
        return self.values.get(name, [])


def _callback_request(flow, *, guard_ok):
    if not guard_ok:
        return SimpleNamespace()
    state_value = "synthetic-state"
    binding = shared_auth_compare_flow._b64(flow._mac(b"legacy-user", b"usr_1"))
    data = shared_auth_compare_flow._encoded({
        "state": state_value, "verifier": "synthetic-verifier",
        "binding": binding, "exp": int(time.time()) + 600,
    })
    cookie = data + "." + shared_auth_compare_flow._b64(
        flow._mac(b"flow", data.encode("ascii")))
    return SimpleNamespace(
        query_params=_QueryParams({"state": [state_value], "code": ["synthetic-code"]}),
        cookies={shared_auth_compare_flow.COOKIE: cookie},
    )


async def test_compare_callback_failure_logs_and_returns_unknown(caplog):
    flow = _comparison_flow(guard_value=True)
    flow.guard = _broken
    with caplog.at_level(logging.WARNING, logger=shared_auth_compare_flow._LOG.name):
        response = await flow.callback(_callback_request(flow, guard_ok=False))
    assert response.status_code == 200
    assert json.loads(response.body) == {"result": "UNKNOWN"}
    entry = _only_entry(
        caplog, shared_auth_compare_flow._LOG.name,
        event="shared_auth_compare_flow", stage="callback")
    assert entry["at"].endswith(":_broken")


async def test_compare_callback_success_is_silent(caplog):
    flow = _comparison_flow(guard_value=True)
    with caplog.at_level(logging.WARNING, logger=shared_auth_compare_flow._LOG.name):
        response = await flow.callback(_callback_request(flow, guard_ok=True))
    assert response.status_code == 200
    assert json.loads(response.body) == {"result": "MATCH"}
    assert _records(caplog, shared_auth_compare_flow._LOG.name) == []


# --- shared_login_flow._finish_login_timed record_allowed_session --------------------

class _RecordingCache:
    def __init__(self, *, fail):
        self.fail = fail
        self.calls = []

    async def record_allowed_session(self, **kwargs):
        self.calls.append(kwargs)
        if self.fail:
            raise RuntimeError(BODY)


class _FailingVerifier:
    async def verify(self, access):
        return {"expiresAt": 9999999999, "sessionId": "sid_1", "accountId": "acct_1"}


def _login_cookie(mac, state_value):
    data = shared_auth_compare_flow._encoded({
        "state": state_value, "verifier": "synthetic-verifier", "exp": 9999999999,
    })
    return data + "." + shared_auth_compare_flow._b64(
        mac(b"shared-login", data.encode("ascii")))


def _finish_request(cache, *, cookie):
    state = SimpleNamespace(
        settings=SimpleNamespace(local_verify_enabled=True),
        auth_validation_cache=cache,
    )
    return SimpleNamespace(
        app=SimpleNamespace(state=state),
        cookies={shared_login_flow.STATE_COOKIE: cookie},
        query_params=_QueryParams({"state": ["synthetic-state"], "code": ["synthetic-code"]}),
        headers={"accept-language": "en"},
    )


def _finish_flow(*, fail_cache):
    def mac(purpose, message):
        import hmac
        import hashlib
        return hmac.new(b"s" * 32, purpose + b"\0" + message, hashlib.sha256).digest()

    async def assertion(now):
        return "synthetic-assertion"

    async def exchange(url, data):
        return {"access_token": "synthetic-access-value",
                "refresh_token": "synthetic-refresh-value"}

    async def resolve_account(request, access):
        return "usr_1"

    async def issue_session(request, user, access, refresh):
        return RedirectResponse("/", status_code=302)

    cache = _RecordingCache(fail=fail_cache)
    cookie = _login_cookie(mac, "synthetic-state")
    flow = SimpleNamespace(
        client_id="b62", state_key=b"s" * 32, clock=lambda: 0,
        callback_for=lambda request: "https://chat.padiem.net/auth/shared/callback",
        _mac=mac, _assertion=assertion, exchange=exchange, resolve_account=resolve_account,
        issue_session=issue_session, provision_profile=None,
        auth=SimpleNamespace(verifier=_FailingVerifier()),
    )
    return flow, _finish_request(cache, cookie=cookie), cache


async def test_login_finish_cache_record_failure_logs_and_redirects(caplog):
    flow, request, cache = _finish_flow(fail_cache=True)
    with caplog.at_level(logging.WARNING, logger=shared_login_flow.logger.name):
        response = await shared_login_flow.SharedLoginFlow._finish_login_timed(
            flow, request, "req-1", {})
    assert response.status_code == 302
    assert len(cache.calls) == 1
    entry = _only_entry(
        caplog, shared_login_flow.logger.name,
        event="shared_login_flow", stage="finish_record_allowed_session")
    assert entry["at"].endswith(":record_allowed_session")


async def test_login_finish_cache_record_success_is_silent(caplog):
    flow, request, cache = _finish_flow(fail_cache=False)
    with caplog.at_level(logging.WARNING, logger=shared_login_flow.logger.name):
        response = await shared_login_flow.SharedLoginFlow._finish_login_timed(
            flow, request, "req-1", {})
    assert response.status_code == 302
    assert len(cache.calls) == 1
    assert _records(caplog, shared_login_flow.logger.name) == []


# --- shared_login_flow.refresh record_auth_revocation ---------------------------------

def _refresh_flow():
    async def assertion(now):
        return "synthetic-assertion"

    async def exchange(url, data):
        return {"access_token": "synthetic-access-value",
                "refresh_token": "synthetic-refresh-value"}

    async def resolve_account(request, access):
        return "usr_1"

    flow = SimpleNamespace(
        client_id="b62", origin_allowed=lambda request: True, clock=lambda: 0,
        _assertion=assertion, exchange=exchange, resolve_account=resolve_account,
    )
    state = SimpleNamespace(settings=SimpleNamespace(local_verify_enabled=True))
    request = SimpleNamespace(
        app=SimpleNamespace(state=state),
        cookies={shared_login_flow.REFRESH_COOKIE: "synthetic-refresh-value"},
        headers={"origin": "https://chat.padiem.net"},
    )
    return flow, request


def _patch_refresh_pending(monkeypatch, *, fail_record):
    async def has_pending(request, user):
        return True

    async def flush_pending(request, user):
        return True

    async def record_auth_revocation(request, *, user_ids):
        if fail_record:
            raise RuntimeError(BODY)

    monkeypatch.setattr(shared_session_revoke, "has_pending", has_pending)
    monkeypatch.setattr(shared_session_revoke, "flush_pending", flush_pending)
    monkeypatch.setattr(auth_validation_cache, "record_auth_revocation", record_auth_revocation)


async def test_refresh_record_auth_revocation_failure_logs_and_expires(monkeypatch, caplog):
    _patch_refresh_pending(monkeypatch, fail_record=True)
    flow, request = _refresh_flow()
    with caplog.at_level(logging.WARNING, logger=shared_login_flow.logger.name):
        response = await shared_login_flow.SharedLoginFlow.refresh(flow, request)
    assert response.status_code == 401
    assert json.loads(response.body)["error"] == "authentication_expired"
    entry = _only_entry(
        caplog, shared_login_flow.logger.name,
        event="shared_login_flow", stage="refresh_record_auth_revocation")
    assert entry["at"].endswith(":record_auth_revocation")


async def test_refresh_record_auth_revocation_success_is_silent(monkeypatch, caplog):
    _patch_refresh_pending(monkeypatch, fail_record=False)
    flow, request = _refresh_flow()
    with caplog.at_level(logging.WARNING, logger=shared_login_flow.logger.name):
        response = await shared_login_flow.SharedLoginFlow.refresh(flow, request)
    assert response.status_code == 401
    assert _records(caplog, shared_login_flow.logger.name) == []


# --- shared_session_revoke.has_pending -----------------------------------------------

class _PendingDb:
    def __init__(self, *, fail, row):
        self.fail = fail
        self.row = row

    def prepare(self, query):
        if self.fail:
            raise RuntimeError(BODY)
        return self

    def bind(self, *args):
        return self

    async def first(self):
        return self.row


async def test_shared_session_revoke_has_pending_failure_logs_true(caplog):
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        account_data_db=_PendingDb(fail=True, row=None))))
    with caplog.at_level(logging.WARNING, logger=shared_session_revoke._LOG.name):
        result = await shared_session_revoke.has_pending(request, "usr_1")
    assert result is True
    entry = _only_entry(
        caplog, shared_session_revoke._LOG.name,
        event="shared_session_revoke", stage="has_pending")
    assert entry["at"].endswith(":prepare")


async def test_shared_session_revoke_has_pending_success_is_silent(caplog):
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        account_data_db=_PendingDb(fail=False, row=None))))
    with caplog.at_level(logging.WARNING, logger=shared_session_revoke._LOG.name):
        result = await shared_session_revoke.has_pending(request, "usr_1")
    assert result is False
    assert _records(caplog, shared_session_revoke._LOG.name) == []


# --- usage_exemption.check -----------------------------------------------------------

def _usage_authority(*, fail, value=False):
    authority = SimpleNamespace()
    if fail:
        authority.is_b66_platform_admin = _broken
    else:
        async def allowed(user_id):
            return value
        authority.is_b66_platform_admin = allowed
    return authority


async def test_usage_exemption_admin_check_failure_logs_false(caplog):
    check = usage_exemption.make_usage_exempt_check(
        None, _usage_authority(fail=True), None)
    with caplog.at_level(logging.WARNING, logger=usage_exemption._LOG.name):
        result = await check("usr_1")
    assert result is False
    entry = _only_entry(
        caplog, usage_exemption._LOG.name, event="usage_exemption", stage="check")
    assert entry["at"].endswith(":_broken")


async def test_usage_exemption_admin_check_success_is_silent(caplog):
    check = usage_exemption.make_usage_exempt_check(
        None, _usage_authority(fail=False), None)
    with caplog.at_level(logging.WARNING, logger=usage_exemption._LOG.name):
        result = await check("usr_1")
    assert result is False
    assert _records(caplog, usage_exemption._LOG.name) == []


# --- usage_gate.D1UsageCounterStore cleanup -------------------------------------------

class _UsageDb:
    def __init__(self, *, fail_cleanup, result_count):
        self.fail_cleanup = fail_cleanup
        self.results = [{"results": [{"request_count": 1}]} for _ in range(result_count)]

    def prepare(self, query):
        return self

    def bind(self, *args):
        return self

    async def run(self):
        if self.fail_cleanup:
            raise RuntimeError(BODY)
        return {"meta": {"changes": 0}}

    async def batch(self, statements):
        return self.results


_UPDATED_AT = "2026-12-19T00:00:00Z"


async def test_usage_gate_consume_conversion_cleanup_failure_logs_and_allows(caplog):
    store = usage_gate.D1UsageCounterStore(_UsageDb(fail_cleanup=True, result_count=1))
    with caplog.at_level(logging.WARNING, logger=usage_gate._LOG.name):
        decision = await store.consume_conversion(
            subject_type="user", subject_key="usr_1", day_bucket="2026-12-19",
            limit=10, updated_at=_UPDATED_AT)
    assert decision.allowed is True
    entry = _only_entry(
        caplog, usage_gate._LOG.name, event="usage_gate", stage="consume_conversion")
    assert entry["at"].endswith(":run")


async def test_usage_gate_consume_conversion_cleanup_success_is_silent(caplog):
    store = usage_gate.D1UsageCounterStore(_UsageDb(fail_cleanup=False, result_count=1))
    with caplog.at_level(logging.WARNING, logger=usage_gate._LOG.name):
        decision = await store.consume_conversion(
            subject_type="user", subject_key="usr_1", day_bucket="2026-12-19",
            limit=10, updated_at=_UPDATED_AT)
    assert decision.allowed is True
    assert _records(caplog, usage_gate._LOG.name) == []


async def test_usage_gate_consume_cleanup_failure_logs_and_allows(caplog):
    store = usage_gate.D1UsageCounterStore(_UsageDb(fail_cleanup=True, result_count=3))
    with caplog.at_level(logging.WARNING, logger=usage_gate._LOG.name):
        decision = await store.consume(
            subject_type="user", subject_key="usr_1", minute_bucket="m",
            day_bucket="2026-12-19", burst_limit=5, daily_limit=10,
            global_daily_limit=100, updated_at=_UPDATED_AT)
    assert decision.allowed is True
    entry = _only_entry(
        caplog, usage_gate._LOG.name, event="usage_gate", stage="consume")
    assert entry["at"].endswith(":run")


async def test_usage_gate_consume_cleanup_success_is_silent(caplog):
    store = usage_gate.D1UsageCounterStore(_UsageDb(fail_cleanup=False, result_count=3))
    with caplog.at_level(logging.WARNING, logger=usage_gate._LOG.name):
        decision = await store.consume(
            subject_type="user", subject_key="usr_1", minute_bucket="m",
            day_bucket="2026-12-19", burst_limit=5, daily_limit=10,
            global_daily_limit=100, updated_at=_UPDATED_AT)
    assert decision.allowed is True
    assert _records(caplog, usage_gate._LOG.name) == []


# --- session_identity_cache.session_material_for -------------------------------------

def test_session_identity_material_failure_logs_none(monkeypatch, caplog):
    monkeypatch.setattr(session_revocation_guard, "session_verdict", _broken_sync)
    request = SimpleNamespace(cookies={})
    with caplog.at_level(logging.WARNING, logger=session_identity_cache._log.name):
        result = session_identity_cache.session_material_for(request)
    assert result is None
    entry = _only_entry(
        caplog, session_identity_cache._log.name,
        event="session_identity_cache", stage="session_material_for")
    assert entry["at"].endswith(":_broken_sync")


def test_session_identity_material_success_is_silent(monkeypatch, caplog):
    monkeypatch.setattr(
        session_revocation_guard, "session_verdict",
        lambda request: SimpleNamespace(canonical_session_id="sid_1"))
    request = SimpleNamespace(cookies={})
    with caplog.at_level(logging.WARNING, logger=session_identity_cache._log.name):
        result = session_identity_cache.session_material_for(request)
    assert result == "sid_1"
    assert _records(caplog, session_identity_cache._log.name) == []


# --- platform_model_authority._admin_memo_for ----------------------------------------

class _RefusingState:
    def __getattr__(self, name):
        return None

    def __setattr__(self, name, value):
        raise RuntimeError(BODY)


def test_platform_model_admin_memo_failure_logs_none(caplog):
    request = SimpleNamespace(state=_RefusingState())
    with caplog.at_level(logging.WARNING, logger=platform_model_authority._LOG.name):
        result = platform_model_authority._admin_memo_for(request)
    assert result is None
    entry = _only_entry(
        caplog, platform_model_authority._LOG.name,
        event="platform_model_authority", stage="admin_memo_for")
    assert entry["at"].endswith(":__setattr__")


def test_platform_model_admin_memo_success_is_silent(caplog):
    request = SimpleNamespace(state=SimpleNamespace())
    with caplog.at_level(logging.WARNING, logger=platform_model_authority._LOG.name):
        result = platform_model_authority._admin_memo_for(request)
    assert result == {}
    assert _records(caplog, platform_model_authority._LOG.name) == []

"""Owner one-step Provider registration in the model console (#9346).

The console asks every time whether a key is the company's (a B14 credential
slot) or the administrator's own (personal BYOK). These tests pin the edges the
screen relies on: only a verified global model admin with a fresh login reaches
either branch, a missing scope is refused before anything is sent, the company
branch is relayed to B14 unchanged except for the scope and comes back through
the console's scrubber, a failed Provider call is shown as B14 reported it, the
personal branch seals the key for this administrator only, and the key value
appears in no answer and no log line.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from types import SimpleNamespace

import httpx

from app import model_admin_provider_register as register_module
from app.auth import SESSION_COOKIE, create_session_token
from app.b14_model_ops_source import PROVIDER_REGISTER_PATH
from app.config import Settings
from app.main import create_app

BASE = "https://chat.test"
ROUTE = "/api/admin/model-admin/provider-register"
OWNER = "usr_model_owner"
KEY = "sk-synthetic-owner-value-0123456789-wxyz"
PROVIDER = {"provider_id": "new-provider", "base_origin": "https://new-provider.example.net/v1"}


class GlobalAdmin:
    def __init__(self, allowed: bool = True):
        self.allowed = allowed

    async def is_global_model_admin(self, *, user_id: str):
        return self.allowed


class Source:
    def __init__(self, status=200, payload=None):
        self.status = status
        self.payload = payload
        self.calls: list[tuple[str, dict | None]] = []

    async def call(self, path, payload=None):
        self.calls.append((path, payload))
        return self.status, self.payload


class Store:
    def __init__(self):
        self.saved: list[dict] = []

    async def save(self, *, user_id, provider_id, api_key, endpoint=None):
        self.saved.append({"user_id": user_id, "provider_id": provider_id,
                           "api_key": api_key, "endpoint": endpoint})
        return {"provider": provider_id, "key_last4": api_key[-4:], "endpoint": endpoint,
                "endpoint_is_default": False, "updated_at": 1}


def built_app(*, admin=None, source=None, store=None):
    settings = Settings.from_values(
        runtime_mode="mock", auth_mode="password", public_base_url=BASE,
        session_secret="provider-register-test-session-secret",
        session_max_age_seconds=3600,
    )
    app = create_app(
        settings=settings, history_store=SimpleNamespace(),
        central_model_admin_authorizer=admin or GlobalAdmin(),
    )
    app.state.b14_model_ops_source = source
    app.state.custom_credential_store = store
    app.state.custom_provider_client = object()
    return app, settings


def send(app, settings, body, *, owner=OWNER, age=0, origin=BASE):
    async def inner():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=BASE,
        ) as client:
            if owner is not None:
                client.cookies.set(SESSION_COOKIE, create_session_token(
                    settings, owner, now=int(time.time()) - age,
                    canonical_session_id="session_test_a",
                ))
            raw = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
            return await client.post(ROUTE, content=raw,
                                     headers={"Content-Type": "application/json", "Origin": origin})
    return asyncio.run(inner())


def company(**over):
    return {"scope": "company", "provider": PROVIDER, "api_key": KEY, **over}


PASSED = {
    "ok": True, "registered": True, "provider_id": "new-provider", "slot_number": 15,
    "slot": "PADIEM_B14_CREDENTIAL_15", "configured": True, "length": len(KEY),
    "last4": KEY[-4:], "target": "secret_file", "backup_kept": False, "rotated": False,
    "provider_count": 3,
    "test": {"status": "PASS", "latency_ms": 23, "sample": KEY},
}


# --- authority ---------------------------------------------------------------------

def test_anonymous_and_non_admin_are_refused_before_any_call():
    source, store = Source(200, PASSED), Store()
    app, settings = built_app(source=source, store=store)
    assert send(app, settings, company(), owner=None).status_code == 401
    app, settings = built_app(admin=GlobalAdmin(False), source=source, store=store)
    response = send(app, settings, company())
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "global_model_admin_forbidden"
    assert source.calls == [] and store.saved == []


def test_a_key_write_needs_a_login_from_the_last_five_minutes():
    source = Source(200, PASSED)
    app, settings = built_app(source=source, store=Store())
    response = send(app, settings, company(), age=400)
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "reauth_required"
    assert source.calls == []


def test_the_scope_is_asked_every_time_with_no_default():
    source, store = Source(200, PASSED), Store()
    app, settings = built_app(source=source, store=store)
    for body in ({"provider": PROVIDER, "api_key": KEY}, company(scope="both"), company(scope="")):
        response = send(app, settings, body)
        assert response.status_code == 400
        assert response.json()["error"]["code"] == "register_scope_required"
    assert source.calls == [] and store.saved == []


# --- company -------------------------------------------------------------------------

def test_company_scope_is_relayed_to_b14_without_the_scope(caplog):
    caplog.set_level(logging.DEBUG)
    source = Source(200, PASSED)
    app, settings = built_app(source=source, store=Store())
    response = send(app, settings, company(test_model="m-a"))
    assert response.status_code == 200, response.text
    assert source.calls == [(PROVIDER_REGISTER_PATH,
                             {"provider": PROVIDER, "api_key": KEY, "test_model": "m-a", "actor_id": OWNER})]
    body = response.json()
    assert body["registered"] is True and body["slot"] == "PADIEM_B14_CREDENTIAL_15"
    assert body["configured"] is True
    assert {"last4", "length", "target", "backup_kept", "rotated"}.isdisjoint(body)
    assert body["test"] == {"status": "PASS", "latency_ms": 23}
    assert KEY[-4:] not in response.text
    assert KEY not in response.text
    assert KEY not in caplog.text


def test_a_failed_provider_call_shows_only_the_classification():
    blocked = {"ok": True, "registered": False, "provider_id": "new-provider", "test": {
        "status": "BLOCKED", "reason": "authentication_failed", "latency_ms": 11,
        "http_status": 401, "upstream_code": "invalid_api_key",
        "upstream_message": f"Incorrect key: {KEY}",
    }}
    app, settings = built_app(source=Source(200, blocked), store=Store())
    response = send(app, settings, company())
    assert response.status_code == 200
    assert response.json() == {**blocked, "test": {
        "status": "BLOCKED", "reason": "authentication_failed", "latency_ms": 11,
    }}
    assert KEY not in response.text and "Incorrect key" not in response.text


def test_a_b14_answer_carrying_a_key_field_is_withheld():
    leaked = {**PASSED, "api_key": KEY}
    app, settings = built_app(source=Source(200, leaked), store=Store())
    response = send(app, settings, company())
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "b14_model_ops_invalid_response"
    assert KEY not in response.text


def test_a_b14_refusal_keeps_its_code():
    refused = {"error": {"code": "credential_write_store_managed", "message": "쓸 수 없습니다."}}
    app, settings = built_app(source=Source(409, refused), store=Store())
    response = send(app, settings, company())
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "credential_write_store_managed"


def test_company_registrations_have_no_count_cap():
    source = Source(200, PASSED)
    app, settings = built_app(source=source, store=Store())
    for index in range(30):
        provider = {**PROVIDER, "provider_id": f"bulk-{index}"}
        assert send(app, settings, company(provider=provider)).status_code == 200
    assert len(source.calls) == 30


def test_an_unconfigured_b14_lane_is_reported_not_empty():
    app, settings = built_app(source=None, store=Store())
    response = send(app, settings, company())
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "b14_model_ops_unconfigured"


# --- personal ------------------------------------------------------------------------

def _detected(verified=True):
    async def detect(client, *, key, base_url=None):
        detect.seen = {"key": key, "base_url": base_url}
        if not verified:
            return {"provider": "example-byok", "endpoint": None, "models": [], "verified": False,
                    "reason": "공급자가 키를 거부했습니다(401·403)."}
        return {"provider": "example-byok", "endpoint": base_url, "models": ["m-a", "m-b"],
                "verified": True, "reason": "공급자 연결을 확인했습니다."}
    return detect


async def _client(request, uid):
    return object()


def test_personal_scope_seals_the_key_for_this_administrator(monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    detect = _detected()
    monkeypatch.setattr(register_module, "detect_byok", detect)
    monkeypatch.setattr(register_module, "request_custom_client", _client)
    source, store = Source(200, PASSED), Store()
    app, settings = built_app(source=source, store=store)
    response = send(app, settings, company(scope="personal"))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["scope"] == "personal" and body["registered"] is True
    assert body["provider_id"] == "example-byok" and body["last4"] == KEY[-4:]
    assert body["models_count"] == 2 and body["test"]["status"] == "PASS"
    assert detect.seen == {"key": KEY, "base_url": PROVIDER["base_origin"]}
    assert store.saved == [{"user_id": OWNER, "provider_id": "example-byok", "api_key": KEY,
                            "endpoint": PROVIDER["base_origin"]}]
    assert source.calls == []
    assert KEY not in response.text
    assert KEY not in caplog.text


def test_a_personal_key_the_provider_refuses_is_not_saved(monkeypatch):
    monkeypatch.setattr(register_module, "detect_byok", _detected(verified=False))
    monkeypatch.setattr(register_module, "request_custom_client", _client)
    store = Store()
    app, settings = built_app(source=Source(200, PASSED), store=store)
    response = send(app, settings, company(scope="personal"))
    assert response.status_code == 200
    body = response.json()
    assert body["registered"] is False
    assert body["test"] == {"status": "BLOCKED", "stage": "detect",
                            "reason": "공급자가 키를 거부했습니다(401·403)."}
    assert store.saved == []


def test_a_personal_branch_without_the_byok_store_is_reported(monkeypatch):
    monkeypatch.setattr(register_module, "request_custom_client", _client)
    app, settings = built_app(source=Source(200, PASSED), store=None)
    response = send(app, settings, company(scope="personal"))
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "personal_byok_unavailable"


def test_other_origins_cannot_register_company_or_personal_keys():
    source, store = Source(200, PASSED), Store()
    app, settings = built_app(source=source, store=store)
    for scope in ("company", "personal"):
        response = send(app, settings, company(scope=scope), origin="https://untrusted.example")
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "origin_rejected"
    assert source.calls == [] and store.saved == []

"""Owner model console: same authority, closed failures, no key value out.

The screen adds Providers, models and credential slots, so these tests pin the
edge rules that matter more than the happy path: the existing global-model-admin
check runs before any upstream call, a key write needs a login minted in the last
five minutes, and even a regressed B14 answer cannot carry a key value or an
unknown field into the browser.
"""
from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace

import httpx
import pytest

from app import auth
from app.auth import SESSION_COOKIE, create_session_token, decode_session_claims
from app.b14_model_ops_source import (
    PROOF_UNCONFIGURED,
    REFUSED,
    ModelOpsUnavailable,
)
from app.config import Settings
from app.main import create_app

BASE = "https://chat.test"
CREDENTIAL_VALUE = "sk-synthetic-owner-value-0123456789-wxyz"


class GlobalAdmin:
    def __init__(self, allowed: bool = True):
        self.allowed = allowed
        self.calls: list[str] = []

    async def is_global_model_admin(self, *, user_id: str):
        self.calls.append(user_id)
        return self.allowed


class Source:
    def __init__(self, status=200, payload=None, *, error: Exception | None = None):
        self.status = status
        self.payload = payload if payload is not None else {"ok": True}
        self.error = error
        self.calls: list[tuple[str, dict | None]] = []

    async def call(self, path, payload=None):
        self.calls.append((path, payload))
        if self.error is not None:
            raise self.error
        return self.status, self.payload


def built_app(*, admin="default", source="absent"):
    settings = Settings.from_values(
        runtime_mode="mock", auth_mode="password", public_base_url=BASE,
        session_secret="model-admin-ext-test-session-secret",
        session_max_age_seconds=3600,
    )
    if admin == "default":
        admin = GlobalAdmin()
    app = create_app(
        settings=settings, history_store=SimpleNamespace(),
        central_model_admin_authorizer=admin,
    )
    if source != "absent":
        app.state.b14_model_ops_source = source
    return app, settings


def call(app, settings, path, *, method="GET", body=None, cookie=None,
         owner="usr_model_owner", origin=BASE):
    async def inner():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=BASE
        ) as client:
            if cookie is not None:
                client.cookies.set(SESSION_COOKIE, cookie)
            elif owner is not None:
                client.cookies.set(SESSION_COOKIE, create_session_token(settings, owner, canonical_session_id="session_test_a"))
            if method == "GET":
                return await client.get(path)
            return await client.post(
                path, content=body, headers={
                    "Content-Type": "application/json", **({"Origin": origin} if origin is not None else {"x-test-no-origin": "1"}),
                },
            )
    return asyncio.run(inner())


def stale_cookie(settings, *, age=400):
    return create_session_token(settings, "usr_model_owner", now=int(time.time()) - age, canonical_session_id="session_test_a")


def legacy_cookie(settings):
    return auth._signed_token(
        settings.session_secret, "padiem-chat/session/v1",
        {"v": 1, "uid": "usr_model_owner", "exp": int(time.time()) + 3600},
    )


# --- authority and transport -------------------------------------------------

def test_anonymous_is_rejected_before_any_upstream_call():
    source = Source()
    app, settings = built_app(source=source)
    response = call(app, settings, "/api/admin/model-admin/registry", owner=None)
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "authentication_required"
    assert source.calls == []


def test_non_owner_is_forbidden_before_any_upstream_call():
    source = Source()
    app, settings = built_app(admin=GlobalAdmin(False), source=source)
    response = call(app, settings, "/api/admin/model-admin/registry")
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "global_model_admin_forbidden"
    assert source.calls == []


def test_missing_source_is_reported_not_empty():
    app, settings = built_app(source="absent")
    response = call(app, settings, "/api/admin/model-admin/registry")
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "b14_model_ops_unconfigured"


def test_verified_audit_query_forwards_only_the_cursor():
    from app.b14_model_ops_source import AUDIT_PATH, HttpsModelOpsSource

    observed = []
    def receiver(request):
        observed.append((request.url.path, dict(request.url.params)))
        return httpx.Response(200, json={"ok": True, "entries": [], "next_cursor": None})

    client = httpx.AsyncClient(transport=httpx.MockTransport(receiver))
    try:
        source = HttpsModelOpsSource("https://example.invalid", "x" * 32, client=client)
        endpoint = "/api/admin/model-admin/audit?before=1.2.3&ignored=extra"
        denied, denied_settings = built_app(admin=GlobalAdmin(False), source=source)
        assert call(denied, denied_settings, endpoint).status_code == 403
        assert not observed
        app, settings = built_app(source=source)
        result = call(app, settings, endpoint)
        assert result.status_code == 200
        assert result.json()["next_cursor"] is None
        assert observed == [(AUDIT_PATH, {"before": "1.2.3"})]
    finally:
        asyncio.run(client.aclose())


def test_registry_relay_returns_the_installed_document():
    source = Source(payload={"ok": True, "models": [{"id": "a/b"}],
                             "providers": [], "groups": {}})
    app, settings = built_app(source=source)
    response = call(app, settings, "/api/admin/model-admin/registry")
    assert response.status_code == 200
    assert response.json()["models"] == [{"id": "a/b"}]
    assert response.headers["cache-control"].startswith("private, no-store")
    assert source.calls[0][0].endswith("/registry")


def test_registry_reasoning_values_short_strings_relay_without_false_502():
    choices = ["minimal", "low", "medium", "high"]
    source = Source(payload={
        "ok": True,
        "models": [
            {"id": "sample/model", "reasoning": {"values": choices}},
            {"id": "sample/other", "reasoning": {"values": ["low"]}},
        ],
        "providers": [],
    })
    app, settings = built_app(source=source)
    response = call(app, settings, "/api/admin/model-admin/registry")
    assert response.status_code == 200
    assert response.json()["models"][0]["reasoning"]["values"] == choices
    assert response.json()["models"][1]["reasoning"]["values"] == ["low"]


@pytest.mark.parametrize("candidate", [
    {"values": ["low"]},
    {"models": [{"value": "placeholder"}]},
    {"models": [{"reasoning": {"value": "placeholder"}}]},
    {"models": [{"reasoning": {"key": "placeholder"}}]},
    {"models": [{"reasoning": {"secret": "placeholder"}}]},
    {"models": [{"reasoning": {"api_key": "placeholder"}}]},
    {"models": [{"reasoning": {"token": "placeholder"}}]},
    {"models": [{"reasoning": {"password": "placeholder"}}]},
    {"models": [{"reasoning": {"credential_value": "placeholder"}}]},
    {"providers": [{"values": ["low"]}]},
    {"models": [{"reasoning": {"values": ["low", {"key": "placeholder"}]}}]},
    {"models": [{"reasoning": {"values": ["x" * 65]}}]},
    {"models": [{"reasoning": {"values": ["x"] * 33}}]},
    {"models": [{"reasoning": {"values": [123]}}]},
    {"models": [{"reasoning": {"values": ["low"]}}], "value": "placeholder"},
])
def test_registry_other_secret_fields_and_malformed_reasoning_values_stay_502(candidate):
    source = Source(payload={"ok": True, **candidate})
    app, settings = built_app(source=source)
    response = call(app, settings, "/api/admin/model-admin/registry")
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "b14_model_ops_invalid_response"


def test_unconfigured_proof_stays_distinct_from_a_refusal():
    app, settings = built_app(source=Source(error=ModelOpsUnavailable(PROOF_UNCONFIGURED)))
    response = call(app, settings, "/api/admin/model-admin/registry")
    assert response.status_code == 503
    assert response.json()["error"]["code"] == PROOF_UNCONFIGURED


def test_refused_upstream_keeps_its_closed_code():
    app, settings = built_app(source=Source(error=ModelOpsUnavailable(REFUSED)))
    response = call(app, settings, "/api/admin/model-admin/registry")
    assert response.status_code == 502
    assert response.json()["error"]["code"] == REFUSED


def test_unexpected_transport_failure_is_not_reported_as_success():
    app, settings = built_app(source=Source(error=RuntimeError("driver traceback")))
    response = call(app, settings, "/api/admin/model-admin/registry")
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "b14_model_ops_unavailable"


def test_b14_error_code_is_relayed_bounded():
    source = Source(409, {"ok": False, "error": {
        "code": "model_probe_required", "message": "점검을 먼저 통과해야 합니다.",
    }})
    app, settings = built_app(source=source)
    response = call(app, settings, "/api/admin/model-admin/model-apply",
                    method="POST", body=json.dumps({"model": {}}))
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "model_probe_required"


def test_b14_error_code_is_never_echoed_when_malformed():
    source = Source(409, {"ok": False, "error": {"code": "Bad Code!", "message": "x"}})
    app, settings = built_app(source=source)
    response = call(app, settings, "/api/admin/model-admin/model-apply",
                    method="POST", body=json.dumps({"model": {}}))
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "b14_model_ops_invalid_response"


def test_unknown_status_is_not_passed_through():
    app, settings = built_app(source=Source(302, {"ok": True}))
    response = call(app, settings, "/api/admin/model-admin/registry")
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "b14_model_ops_invalid_response"


def test_success_without_ok_is_not_a_success():
    app, settings = built_app(source=Source(200, {"models": []}))
    response = call(app, settings, "/api/admin/model-admin/registry")
    assert response.status_code == 502


def test_secret_field_in_a_regressed_payload_never_reaches_the_browser():
    source = Source(payload={"ok": True, "models": [{"id": "a/b", "value": CREDENTIAL_VALUE}]})
    app, settings = built_app(source=source)
    response = call(app, settings, "/api/admin/model-admin/registry")
    assert response.status_code == 502
    assert CREDENTIAL_VALUE not in response.text


# --- request bodies ----------------------------------------------------------

def test_malformed_body_is_a_closed_400():
    source = Source()
    app, settings = built_app(source=source)
    response = call(app, settings, "/api/admin/model-admin/provider-apply",
                    method="POST", body="{not json")
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "request_body_invalid"
    assert source.calls == []


def test_non_object_body_is_a_closed_400():
    source = Source()
    app, settings = built_app(source=source)
    response = call(app, settings, "/api/admin/model-admin/provider-apply",
                    method="POST", body="[]")
    assert response.status_code == 400
    assert source.calls == []


def test_oversized_body_is_rejected_before_the_upstream_call():
    source = Source()
    app, settings = built_app(source=source)
    response = call(app, settings, "/api/admin/model-admin/provider-apply",
                    method="POST", body=json.dumps({"pad": "x" * (70 * 1024)}))
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "request_body_too_large"
    assert source.calls == []


# --- credential write needs a fresh login ------------------------------------

def test_credential_write_rejects_a_stale_login():
    source = Source(payload={"ok": True})
    app, settings = built_app(source=source)
    response = call(
        app, settings, "/api/admin/model-admin/credential-write", method="POST",
        body=json.dumps({"slot_number": 5, "value": CREDENTIAL_VALUE}),
        cookie=stale_cookie(settings),
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "reauth_required"
    assert source.calls == []


def test_credential_write_rejects_a_cookie_without_an_issue_time():
    source = Source(payload={"ok": True})
    app, settings = built_app(source=source)
    response = call(
        app, settings, "/api/admin/model-admin/credential-write", method="POST",
        body=json.dumps({"slot_number": 5, "value": CREDENTIAL_VALUE}),
        cookie=legacy_cookie(settings),
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "reauth_required"
    assert source.calls == []


def test_credential_write_accepts_a_fresh_login_and_returns_no_value():
    source = Source(payload={
        "ok": True, "slot_number": 5, "slot": "PADIEM_B14_CREDENTIAL_05",
        "configured": True, "length": len(CREDENTIAL_VALUE),
        "last4": CREDENTIAL_VALUE[-4:], "target": "env_file", "backup_kept": True,
    })
    app, settings = built_app(source=source)
    response = call(
        app, settings, "/api/admin/model-admin/credential-write", method="POST",
        body=json.dumps({"slot_number": 5, "value": CREDENTIAL_VALUE}),
    )
    assert response.status_code == 200
    assert response.json() == {
        "ok": True, "slot_number": 5, "slot": "PADIEM_B14_CREDENTIAL_05", "configured": True,
    }
    assert CREDENTIAL_VALUE[-4:] not in response.text
    assert CREDENTIAL_VALUE not in response.text
    assert source.calls[0][1]["slot_number"] == 5
    assert source.calls[0][1]["actor_id"] == "usr_model_owner"


def test_other_write_routes_do_not_require_a_fresh_login():
    source = Source(payload={"ok": True, "provider_count": 3})
    app, settings = built_app(source=source)
    response = call(
        app, settings, "/api/admin/model-admin/provider-apply", method="POST",
        body=json.dumps({"provider": {"provider_id": "example"}, "actor_id": "spoofed"}),
        cookie=stale_cookie(settings),
    )
    assert response.status_code == 200
    assert source.calls[0][1]["actor_id"] == "usr_model_owner"


# --- the session claim -------------------------------------------------------

def test_session_token_carries_the_issue_time():
    settings = Settings.from_values(
        runtime_mode="mock", auth_mode="password", public_base_url=BASE,
        session_secret="issue-time-test-session-secret-value", session_max_age_seconds=3600,
    )
    token = create_session_token(settings, "usr_issued", now=1_000, canonical_session_id="session_test_a")
    claims = decode_session_claims(settings, token, now=1_000)
    assert claims is not None
    assert claims.user_id == "usr_issued"
    assert claims.issued_at == 1_000


def test_missing_issue_time_stays_a_valid_old_session():
    settings = Settings.from_values(
        runtime_mode="mock", auth_mode="password", public_base_url=BASE,
        session_secret="issue-time-test-session-secret-value", session_max_age_seconds=3600,
    )
    token = auth._signed_token(
        settings.session_secret, "padiem-chat/session/v1",
        {"v": 1, "uid": "usr_old", "exp": 5_000},
    )
    claims = decode_session_claims(settings, token, now=1_000)
    assert claims is not None
    assert claims.issued_at is None


@pytest.mark.parametrize("bad", ["1000", -1, True, 1.5, [1]])
def test_a_malformed_issue_time_invalidates_the_token(bad):
    settings = Settings.from_values(
        runtime_mode="mock", auth_mode="password", public_base_url=BASE,
        session_secret="issue-time-test-session-secret-value", session_max_age_seconds=3600,
    )
    token = auth._signed_token(
        settings.session_secret, "padiem-chat/session/v1",
        {"v": 1, "uid": "usr_bad", "iat": bad, "exp": 5_000},
    )
    assert decode_session_claims(settings, token, now=1_000) is None

@pytest.mark.parametrize("endpoint", ["provider-apply", "model-apply", "model-retire", "model-probe", "credential-write"])
@pytest.mark.parametrize("origin", [None, "https://untrusted.example", "null", BASE + "/path"])
def test_each_write_and_trial_checks_same_origin_before_reading_the_body(endpoint, origin):
    source = Source()
    app, settings = built_app(source=source)
    response = call(app, settings, f"/api/admin/model-admin/{endpoint}",
                    method="POST", body="invalid body", origin=origin)
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "origin_rejected"
    assert source.calls == []


def test_non_admin_cannot_submit_a_same_origin_model_or_a_key():
    source = Source()
    app, settings = built_app(admin=GlobalAdmin(False), source=source)
    for endpoint, payload in (
        ("provider-apply", {"provider": {"provider_id": "fixture-provider"}}),
        ("credential-write", {"slot_number": 5, "value": CREDENTIAL_VALUE}),
        ("model-probe", {"model_id": "fixture-provider/fixture-model"}),
    ):
        response = call(app, settings, f"/api/admin/model-admin/{endpoint}",
                        method="POST", body=json.dumps(payload))
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "global_model_admin_forbidden"
    assert not source.calls


def test_trial_projection_drops_provider_text_and_the_stored_key(caplog):
    caplog.set_level("DEBUG")
    source = Source(payload={
        "ok": True, "registered": True,
        "probe": {"status": "BLOCKED", "reason": "model_not_found", "latency_ms": 13,
                  "sample": CREDENTIAL_VALUE, "upstream_message": CREDENTIAL_VALUE,
                  "http_status": 404},
    })
    app, settings = built_app(source=source)
    response = call(app, settings, "/api/admin/model-admin/model-probe",
                    method="POST", body=json.dumps({"model_id": "fixture-provider/fixture-model"}))
    assert response.status_code == 200
    assert response.json() == {"ok": True, "registered": True, "probe": {
        "status": "BLOCKED", "reason": "model_not_found", "latency_ms": 13,
    }}
    assert CREDENTIAL_VALUE not in response.text and CREDENTIAL_VALUE not in caplog.text


def test_sensitive_errors_relay_only_a_fixed_code():
    source = Source(503, {"error": {"code": "credential_write_failed", "message": CREDENTIAL_VALUE}})
    app, settings = built_app(source=source)
    response = call(app, settings, "/api/admin/model-admin/credential-write",
                    method="POST", body=json.dumps({"slot_number": 5, "value": CREDENTIAL_VALUE}))
    assert response.status_code == 503
    assert response.json() == {"ok": False, "error": {"code": "credential_write_failed"}}
    assert CREDENTIAL_VALUE not in response.text


def test_old_audit_and_registry_rows_do_not_expose_key_fingerprints():
    audit = Source(payload={"ok": True, "entries": [{
        "action": "credential_write", "slot": "PADIEM_B14_CREDENTIAL_05",
        "last4": CREDENTIAL_VALUE[-4:], "length": len(CREDENTIAL_VALUE),
    }], "next_cursor": None})
    app, settings = built_app(source=audit)
    result = call(app, settings, "/api/admin/model-admin/audit")
    assert result.json()["entries"] == [{"action": "credential_write", "slot": "PADIEM_B14_CREDENTIAL_05"}]

    slots = Source(payload={"ok": True, "slot_usage": [{
        "slot_number": 5, "providers": 1, "configured": True,
        "last4": CREDENTIAL_VALUE[-4:], "length": len(CREDENTIAL_VALUE),
    }]})
    app, settings = built_app(source=slots)
    result = call(app, settings, "/api/admin/model-admin/registry")
    assert result.json()["slot_usage"] == [{"slot_number": 5, "providers": 1, "configured": True}]

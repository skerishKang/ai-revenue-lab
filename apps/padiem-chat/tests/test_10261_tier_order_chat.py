"""#10261 Chat follows the model server's stored grade order, no restart.

Synthetic ids only. No provider call, no network egress: a fake order source
answers with the same document shape the model server's read returns.
"""
from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace

import httpx
import pytest

from app import tier_order_runtime
from app.auth import SESSION_COOKIE
from app.b14_tier_order_source import (
    B14_TIER_ORDER_PATH,
    PROOF_UNCONFIGURED,
    REFUSED,
    TierOrderUnavailable,
    HttpsTierOrderSource,
)
from app.central_model_route_runtime import chat_request_tier_context
from app.model_policy import (
    resolve_request_model_policy,
    tier_image_model_ids,
)

ALPHA = "example-a/alpha"
BETA = "example-a/beta"
GAMMA = "example-b/gamma"
DELTA = "example-b/delta"
MESSAGES = [{"role": "user", "content": "안녕하세요"}]
PROOF_SECRET = "order-suite-proof-secret-not-real-000000"


def _registry_document() -> dict:
    def row(provider_id: str, upstream: str, capabilities: list[str]) -> dict:
        return {
            "id": f"{provider_id}/{upstream}",
            "provider_id": provider_id,
            "upstream_model": upstream,
            "display_name": upstream.upper(),
            "provider_name": provider_id.upper(),
            "capabilities": capabilities,
            "context_window": 8192,
            "input_price_usd_per_1m": 0.0,
            "output_price_usd_per_1m": 0.0,
            "source": "synthetic",
            "source_checked_at": "2026-12-01",
            "enabled": True,
        }

    return {
        "version": "padiem.models.private.v1",
        "comment": "Synthetic catalog for the #10261 Chat suite.",
        "providers": {
            "example-a": {
                "base_origin": "https://example-a.example.invalid/v1",
                "allowed_hosts": ["example-a.example.invalid"],
                "credential_binding": "PADIEM_B14_CREDENTIAL_01",
            },
            "example-b": {
                "base_origin": "https://example-b.example.invalid/v1",
                "allowed_hosts": ["example-b.example.invalid"],
                "credential_binding": "PADIEM_B14_CREDENTIAL_02",
            },
        },
        "models": [
            row("example-a", "alpha", ["chat"]),
            row("example-a", "beta", ["chat"]),
            row("example-b", "gamma", ["chat", "image"]),
            row("example-b", "delta", ["chat"]),
        ],
        "tiers": {
            "free": {"primary": ALPHA, "fallback": [BETA]},
            "plus": {"primary": GAMMA, "fallback": [ALPHA]},
            "pro": {"primary": BETA, "fallback": [ALPHA]},
            "max": {"primary": GAMMA, "fallback": [BETA]},
            "admin": {"primary": DELTA, "fallback": [ALPHA]},
        },
    }


@pytest.fixture(autouse=True)
def _clean_runtime(tmp_path, monkeypatch):
    base = tmp_path / "registry.json"
    base.write_text(json.dumps(_registry_document()), encoding="utf-8")
    base.chmod(0o600)
    monkeypatch.setenv("PADIEM_MODELS_REGISTRY", str(base))
    monkeypatch.delenv("PADIEM_MODELS_REGISTRY_OVERRIDE", raising=False)
    tier_order_runtime.reset()
    yield
    tier_order_runtime.reset()


def _payload(free_order, *, plus_order=None, admin_order=None, image_order=None) -> dict:
    return {
        "ok": True,
        "effective": {
            "free": {"order": list(free_order), "image_order": list(image_order or [])},
            "plus": {"order": list(plus_order or [ALPHA, BETA]), "image_order": []},
            "pro": {"order": [BETA, ALPHA], "image_order": []},
            "max": {"order": [GAMMA, BETA], "image_order": []},
            "admin": {"order": list(admin_order or [DELTA, ALPHA]), "image_order": []},
        },
    }


class Source:
    def __init__(self, payload=None, error: Exception | None = None):
        self.payload = payload
        self.error = error
        self.calls = 0

    async def fetch(self):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.payload


def _request(source) -> SimpleNamespace:
    return SimpleNamespace(
        state=SimpleNamespace(b14_tier_order_source=source),
        app=SimpleNamespace(state=SimpleNamespace(
            central_model_route_store=None, central_model_policy_store=None,
        )),
    )


def _free_policy(source) -> str:
    async def run():
        async with chat_request_tier_context(_request(source), "free"):
            return resolve_request_model_policy(MESSAGES).model_id
    return asyncio.run(run())


def test_next_request_follows_the_model_server_order_without_restart():
    source = Source(_payload([ALPHA, BETA], image_order=[]))
    assert _free_policy(source) == ALPHA
    first_calls = source.calls
    source.payload = _payload([BETA, ALPHA], image_order=[GAMMA])
    assert _free_policy(source) == BETA
    assert source.calls == first_calls + 1
    assert tier_image_model_ids("free") == (GAMMA,)


def test_admin_grade_primary_follows_the_model_server_order():
    source = Source(_payload([ALPHA, BETA], admin_order=[ALPHA, DELTA]))

    async def run():
        async with chat_request_tier_context(_request(source), "admin"):
            return resolve_request_model_policy(MESSAGES).model_id
    assert asyncio.run(run()) == ALPHA
    source.payload = _payload([ALPHA, BETA], admin_order=[BETA, DELTA])
    assert asyncio.run(run()) == BETA


def test_plus_grade_and_fallback_follow_the_model_server_order():
    from app.central_model_route_runtime import resolve_chat_tier_route

    source = Source(_payload([ALPHA, BETA], plus_order=[BETA, GAMMA]))
    resolution = asyncio.run(resolve_chat_tier_route(_request(source), "plus"))
    assert (resolution.ok, resolution.model_id, resolution.fallback_model_id) == (True, BETA, GAMMA)


def test_unreachable_model_server_keeps_the_last_good_order_and_logs(caplog):
    source = Source(_payload([BETA, ALPHA]))
    assert _free_policy(source) == BETA
    source.error = TierOrderUnavailable("b14_tier_order_unreachable")
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="app.tier_order_runtime"):
        assert _free_policy(source) == BETA
    assert any("b14_tier_order_unreachable" in r.getMessage() for r in caplog.records)


def test_before_any_order_was_fetched_a_failing_source_answers_the_registry_order():
    from app.central_model_route_runtime import resolve_chat_tier_route

    source = Source(error=TierOrderUnavailable("b14_tier_order_unreachable"))
    resolution = asyncio.run(resolve_chat_tier_route(_request(source), "pro"))
    assert (resolution.ok, resolution.model_id) == (True, BETA)
    assert source.calls >= 1


def test_no_configured_source_keeps_the_registry_order():
    from app.central_model_route_runtime import resolve_chat_tier_route

    resolution = asyncio.run(resolve_chat_tier_route(_request(None), "pro"))
    assert (resolution.ok, resolution.model_id) == (True, BETA)


# --- the source itself -------------------------------------------------------

def _client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_https_source_refuses_without_origin_or_proof_secret():
    with pytest.raises(TierOrderUnavailable) as no_origin:
        asyncio.run(HttpsTierOrderSource(None, PROOF_SECRET).fetch())
    assert no_origin.value.code == "b14_tier_order_unconfigured"
    with pytest.raises(TierOrderUnavailable) as no_secret:
        asyncio.run(HttpsTierOrderSource("https://b14.example", "short").fetch())
    assert no_secret.value.code == PROOF_UNCONFIGURED


def test_https_source_signs_the_read_and_refuses_a_non_200():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, request.headers.get("x-padiem-b14-proof")))
        if len(seen) == 1:
            return httpx.Response(200, json=_payload([BETA, ALPHA]))
        return httpx.Response(401, json={"error": {"code": "b14_service_proof_required"}})

    async def run():
        async with _client(handler) as client:
            source = HttpsTierOrderSource("https://b14.example", PROOF_SECRET, client=client)
            payload = await source.fetch()
            with pytest.raises(TierOrderUnavailable) as refused:
                await source.fetch()
            return payload, refused.value.code

    payload, code = asyncio.run(run())
    assert payload["effective"]["free"]["order"] == [BETA, ALPHA]
    assert code == REFUSED
    assert seen[0][:2] == ("GET", B14_TIER_ORDER_PATH)
    assert seen[0][2] and len(seen[0][2]) == 64


# --- the admin relay on the existing admin authority -------------------------

class _GlobalAdmin:
    def __init__(self, allowed=True):
        self.allowed = allowed

    async def is_global_model_admin(self, *, user_id: str):
        return self.allowed


class _RelaySource:
    def __init__(self, payload):
        self.payload = payload
        self.calls = []

    async def call(self, path, payload=None):
        self.calls.append((path, payload))
        return 200, {"ok": True, **self.payload}


def _relay_app(source, *, admin_allowed=True):
    from app.auth import SESSION_COOKIE, create_session_token
    from app.config import Settings
    from app.main import create_app

    settings = Settings.from_values(
        runtime_mode="mock", auth_mode="password", public_base_url="https://chat.example.test",
        session_secret="order-suite-session-secret-not-real-0000", session_max_age_seconds=3600,
    )
    app = create_app(
        settings=settings, history_store=SimpleNamespace(),
        central_model_admin_authorizer=_GlobalAdmin(admin_allowed),
    )
    app.state.b14_model_ops_source = source
    token = create_session_token(settings, "usr_order_owner", canonical_session_id=None)
    return app, settings, token


def _call_relay(app, settings, method: str, path: str, token: str, body=None):
    async def run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://chat.example.test",
        ) as client:
            client.cookies.set(SESSION_COOKIE, token)
            headers = {"Origin": "https://chat.example.test", "Accept": "application/json"}
            return await client.request(method, path, json=body, headers=headers)
    return asyncio.run(run())


def test_admin_relay_reads_saves_and_reverts_through_the_signed_lane():
    from app.b14_model_ops_source import MODEL_ORDER_PATH, MODEL_ORDER_REVERT_PATH

    view = {"version": 2, "status": "ok", "reason": None, "updated_at": "2026-12-22T00:00:00+00:00",
            "stored": {}, "effective": {}, "defaults": {}, "history": []}
    source = _RelaySource(view)
    app, settings, token = _relay_app(source)
    read = _call_relay(app, settings, "GET", "/api/admin/model-admin/model-order", token)
    assert read.status_code == 200 and read.json()["version"] == 2
    saved = _call_relay(app, settings, "POST", "/api/admin/model-admin/model-order", token,
                        {"expected_version": 2, "grades": {}})
    assert saved.status_code == 200
    reverted = _call_relay(app, settings, "POST", "/api/admin/model-admin/model-order/revert", token,
                           {"expected_version": 3, "history_version": 1})
    assert reverted.status_code == 200
    paths = [path for path, _payload in source.calls]
    assert paths == [MODEL_ORDER_PATH, MODEL_ORDER_PATH, MODEL_ORDER_REVERT_PATH]
    assert source.calls[1][1]["expected_version"] == 2
    assert source.calls[2][1]["history_version"] == 1


def test_admin_relay_refuses_a_member_without_the_admin_authority():
    source = _RelaySource({"version": 0})
    app, settings, token = _relay_app(source, admin_allowed=False)
    refused = _call_relay(app, settings, "GET", "/api/admin/model-admin/model-order", token)
    assert refused.status_code == 403
    write = _call_relay(app, settings, "POST", "/api/admin/model-admin/model-order", token,
                        {"expected_version": 0, "grades": {}})
    assert write.status_code == 403
    assert source.calls == []

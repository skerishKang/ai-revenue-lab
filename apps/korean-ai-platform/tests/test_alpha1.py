"""Tests for Business 14 Alpha 1: OpenRouter Gateway + Router Core.

All tests are network-free (use httpx.MockTransport). No external network calls.
"""

from __future__ import annotations

import json
import os

import httpx
import pytest
from starlette.testclient import TestClient

from app.factory import create_app
from app.pilot.catalog import (
    CATALOG_BY_ID,
    CATALOG_MODELS,
    CatalogModel,
    get_catalog_by_id,
    list_catalog_summaries,
)
from app.pilot.b14_runtime_config import B14RuntimeConfig
from app.pilot import router_core as rcore
from app.pilot import platform as plat
from app.pilot.router_core import (
    RouteDecision,
    resolve_manual_route,
    resolve_route,
    is_error_fallback_allowed,
)
from app.pilot.errors import NoSafeRoute, PilotNotConfigured, UpstreamTimeout
from app.pilot.b14_runtime_config import runtime_config as rcfg
from _registry_values import (
    a_model_id,
    credential_binding_slot,
    model_ids,
    model_rows,
    provider_row,
    registry,
    requires_owner_document,
)
from app.pilot.model_registry_file import (
    credential_binding_names, installed_model_ids, retired_model_ids,
)
from _pilot_lane_paths import chat_surface


def _route_values(model_id: str) -> tuple[str, str, str, str]:
    """(model_id, upstream_model, provider display, platform provider id)."""
    cm = get_catalog_by_id(model_id)
    return cm.model_id, cm.upstream_model, cm.provider, cm.platform_provider_id


def _catalog_route_id() -> str:
    """One routable catalog id the effective registry serves."""
    return _route_values(a_model_id())[0]


def _route_id_outside_the_free_default() -> str:
    """A routable id that is not the free grade's owner-selected primary.

    The resolver adds one preselected grade fallback for that primary, so a
    test about the plain manual route has to name a different row.
    """
    from app.pilot.tier_fallback import effective_tier_default

    default = effective_tier_default()
    for row in model_rows():
        if not row.get("enabled", True) or row["id"] == default:
            continue
        if get_catalog_by_id(row["id"]) is None:
            continue
        try:
            decision = resolve_manual_route(row["id"])
        except NoSafeRoute:
            continue
        if decision.reason_codes == ["manual_selection"]:
            return row["id"]
    pytest.skip("the effective registry serves no plain manual route")


def _registry_hosts() -> set[str]:
    """Every upstream host the effective registry documents."""
    hosts: set[str] = set()
    for row in registry()["providers"].values():
        hosts.update(str(host) for host in (row.get("allowed_hosts") or ()))
        origin = str(row.get("base_origin") or "")
        if "//" in origin:
            hosts.add(origin.split("//", 1)[1].split("/", 1)[0])
    hosts.discard("")
    assert hosts, "the effective registry documents no upstream host"
    return hosts


def _binding_env_name() -> str:
    """The credential binding name of the first catalog route (name only)."""
    from app.pilot import platform_secrets as ps

    spec = ps.get_platform_provider(get_catalog_by_id(a_model_id()).platform_provider_id)
    return spec.credential_binding_name


_non_binding_row = next(
    (row for row in model_rows() if row["id"] != a_model_id()),
    None,
)
KILO_MODEL = a_model_id()
KILO_UPSTREAM = _route_values(KILO_MODEL)[1]
KILO_PROVIDER = _route_values(KILO_MODEL)[2]
KILO_PLATFORM_PROVIDER_ID = _route_values(KILO_MODEL)[3]
if _non_binding_row is not None:
    # A second catalog route exercises the live transport path without
    # touching the credential slot the shared fixtures bind.
    KILO_MODEL, KILO_UPSTREAM, KILO_PROVIDER, KILO_PLATFORM_PROVIDER_ID = _route_values(
        _non_binding_row["id"]
    )


# #3789: these named historical live-*transport* tests exercise protocol
# semantics, not the retired NVIDIA route's customer execution authority.
# A synthetic test-only identity preserves those assertions without bypassing
# the product's live owner-exclusion check or touching catalog source.
@pytest.fixture(autouse=True)
def _legacy_live_transport_synthetic_model(request, monkeypatch):
    cls=getattr(request.node.cls, "__name__", "")
    name=request.node.name.split("[")[0]
    migrate=(
        cls in {"TestLiveAdapter","TestStreamedResponseLimit","TestKeylessLiveSmoke"}
        or (cls=="TestFreeRouterExactRoute" and name=="test_free_router_request_body_exact_and_actual_model_preserved")
        or (cls=="TestFallbackFailClosed" and name=="test_client_errors_raise_and_policy_matches_status")
        or (cls=="TestManualRouteDefaultFallback" and name in {
            "test_manual_model_no_business14_chat_one_attempt",
            "test_manual_model_429_stays_single_attempt",
            "test_manual_model_explicit_true_401_no_fallback",
            "test_manual_model_explicit_true_404_no_fallback",
            "test_manual_model_explicit_true_malformed_without_roster_stops",
            "test_manual_model_explicit_true_unknown_error_no_fallback",
        })
    )
    if not migrate:
        yield
        return
    import sys
    from dataclasses import replace
    import app.pilot.catalog as cat
    from app.pilot import platform_secrets as ps
    # A synthetic protocol-only identity (registered from the real catalog row)
    # preserves wire semantics without pinning a deployment value in the test.
    source_row = CATALOG_BY_ID.get(KILO_MODEL) or next(iter(cat.CATALOG_BY_ID.values()))
    suffix = source_row.model_id.split("/", 1)[-1]
    synthetic_id = f"protocol-fixture/{suffix}"
    mock_id = synthetic_id.split("/", 1)[0] + "/requested"
    mock_upstream = synthetic_id.split("/", 1)[0] + "/response"
    mock_provider = synthetic_id.split("/", 1)[0]
    historical = source_row
    synthetic=replace(
        historical,model_id=mock_id,upstream_model=mock_upstream,
        display_name="Synthetic streaming protocol fixture",
        provider="Synthetic protocol fixture gateway",
        platform_provider_id=mock_provider,
        capabilities=frozenset({"chat","free"}),
        input_price_usd_per_1m=0.0,
        output_price_usd_per_1m=0.0,
    )
    spec=ps.PlatformProviderSpec(
        provider_id=mock_provider,
        credential_source=ps.CredentialSource.NONE,
        credential_binding_name="",
        base_origin="https://synthetic-protocol-fixture.example/v1",
        allowed_hosts=("synthetic-protocol-fixture.example",),
    )
    monkeypatch.setitem(cat.CATALOG_BY_ID,mock_id,synthetic)
    monkeypatch.setitem(ps._PLATFORM_PROVIDERS,mock_provider,spec)
    current=sys.modules[__name__]
    monkeypatch.setattr(current,"KILO_MODEL",mock_id)
    monkeypatch.setattr(current,"KILO_UPSTREAM",mock_upstream)
    monkeypatch.setattr(current,"KILO_PROVIDER","Synthetic protocol fixture gateway")
    monkeypatch.setattr(current,"KILO_PLATFORM_PROVIDER_ID",mock_provider)
    yield


@pytest.fixture()
def app():
    return create_app()


@pytest.fixture()
def client(app):
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture(autouse=True)
def _reset_config(monkeypatch):
    """Reset OpenRouter config + pilot settings between tests.

    The single catalog route is a ``platform_secret`` Kilo route, so the
    platform credential plane must be isolated too: ambient KILO_API_KEY and
    B14_PROVIDER_MODE overrides are cleared so fail-closed tests observe the
    documented keyless/mock defaults.
    """
    monkeypatch.delenv("KILO_API_KEY", raising=False)
    monkeypatch.setenv(_binding_env_name(), "sk-test-alpha1-route-0123456789")
    monkeypatch.delenv("B14_PROVIDER_MODE", raising=False)
    saved = {
        "provider_mode": rcfg.provider_mode,
    }
    from app.pilot.config import pilot_settings
    saved_pilot = {
        "pilot_base_url": pilot_settings.pilot_base_url,
        "pilot_model_id": pilot_settings.pilot_model_id,
        "provider_registry_json": pilot_settings.provider_registry_json,
        "pilot_provider_id": pilot_settings.pilot_provider_id,
        "pilot_upstream_model": pilot_settings.pilot_upstream_model,
    }
    rcfg.provider_mode = "mock"
    from app.pilot.registry import reset_registry
    reset_registry()
    yield
    rcfg.provider_mode = saved["provider_mode"]
    pilot_settings.pilot_base_url = saved_pilot["pilot_base_url"]
    pilot_settings.pilot_model_id = saved_pilot["pilot_model_id"]
    pilot_settings.provider_registry_json = saved_pilot["provider_registry_json"]
    pilot_settings.pilot_provider_id = saved_pilot["pilot_provider_id"]
    pilot_settings.pilot_upstream_model = saved_pilot["pilot_upstream_model"]
    reset_registry()


def _set_live(key: str = "sk-or-v1-real-key-1234567890abcdef") -> None:
    rcfg.provider_mode = "live"


# The catalog holds a single Kilo Gateway route under decision #1933. Tests that
# exercise multi-candidate semantics (fallback, provider_order, capability
# diversity) install one synthetic second route so those contracts stay
# genuinely validated instead of silently collapsing to a single candidate.
SECONDARY_MODEL_ID = "test/secondary-free"
SECONDARY_UPSTREAM_MODEL = "test/secondary-free"
SECONDARY_PROVIDER = "Test Secondary Provider"


def _secondary_catalog_model(
    model_id: str = SECONDARY_MODEL_ID,
    upstream_model: str = SECONDARY_UPSTREAM_MODEL,
    provider: str = SECONDARY_PROVIDER,
) -> CatalogModel:
    return CatalogModel(
        model_id=model_id,
        upstream_model=upstream_model,
        display_name="Secondary Free (test only)",
        provider=provider,
        provider_type="platform",
        input_price_usd_per_1m=0.0,
        output_price_usd_per_1m=0.0,
        currency="usd",
        context_window=1_000_000,
        korean_score=4,
        latency_ms=1500,
        capabilities=frozenset({"chat", "coding", "free"}),
        region="외부",
        sort_order=20,
        credential_source="platform_secret",
        platform_provider_id=get_catalog_by_id(a_model_id()).platform_provider_id,
        source="test_fixture_secondary_route",
        source_checked_at="2026-09-06",
    )


@pytest.fixture
def two_model_catalog(monkeypatch):
    """Install the real Kilo route plus one synthetic second route."""
    import app.pilot.catalog as cat

    original_models = cat.CATALOG_MODELS
    original_by_id = cat.CATALOG_BY_ID
    extra = _secondary_catalog_model()
    cat.CATALOG_MODELS = [*original_models, extra]
    cat.CATALOG_BY_ID = {**original_by_id, extra.model_id: extra}
    try:
        yield extra
    finally:
        cat.CATALOG_MODELS = original_models
        cat.CATALOG_BY_ID = original_by_id


async def _ok_platform_response(upstream_model: str) -> dict:
    return {
        "id": "cmpl-test",
        "object": "chat.completion",
        "model": upstream_model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": "OK"},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 5, "completion_tokens": 10, "total_tokens": 15},
        "_live": True,
        "_requested_upstream_model": upstream_model,
        "_actual_response_model": upstream_model,
    }


@pytest.fixture
def patch_platform_call(monkeypatch):
    """Patch the platform adapter call the alpha gateway actually dispatches.

    The single catalog route is a ``platform_secret`` route, so the gateway
    calls ``plat.call_platform_chat_completions`` (not the OpenRouter adapter).
    Tests must patch the adapter the gateway really invokes, otherwise a live
    test would perform a real upstream call.
    """
    def _patch(fake) -> None:
        monkeypatch.setattr(plat, "call_platform_chat_completions", fake)

    return _patch


# ============================================================================
# Key isolation / redaction
# ============================================================================

class TestKeyIsolation:
    def test_key_not_in_redacted_summary(self):
        _set_live("sk-or-v1-very-secret-key-abcdef1234567890")
        summary = rcfg.redacted_summary()
        assert "sk-or-v1-very-secret-key" not in summary
        assert "abcdef1234567890" not in summary


class TestKeyRedaction:
    def test_mock_response_has_no_key(self):
        _set_live()
        from app.pilot.gateway import _build_b14_mock_metadata
        resp = _build_b14_mock_metadata("b14req_test", KILO_MODEL, KILO_UPSTREAM, KILO_PROVIDER)
        assert "sk-or-v1" not in json.dumps(resp)

    def test_error_response_no_key(self, client):
        _set_live("sk-or-v1-super-secret-12345")
        # Configure legacy BYOK too, but force Alpha path with unknown model
        from app.pilot.config import pilot_settings
        pilot_settings.pilot_base_url = "https://api.example.com"
        pilot_settings.pilot_model_id = "test-model"
        resp = client.post(
            chat_surface(),
            json={"model": "not-a-real-model-xyz", "messages": [{"role": "user", "content": "hi"}]},
            headers={"X-Business14-Provider-Key": "sk-or-v1-super-secret-12345"},
        )
        assert "sk-or-v1-super-secret-12345" not in resp.text


# ============================================================================
# Manual route
# ============================================================================

class TestManualRoute:
    def test_manual_route_known_model(self):
        model = _catalog_route_id()
        cm = get_catalog_by_id(model)
        d = resolve_manual_route(model)
        assert d.route_mode == "manual"
        assert d.selected_model == model
        assert d.selected_upstream_model == cm.upstream_model
        assert d.selected_provider == cm.provider
        assert "manual_selection" in d.reason_codes
        # B5: no external-fallback knob exists, so no knob-derived reason code.
        assert "external_fallback_disabled" not in d.reason_codes
        # Owner-approved Agnes route: dummy secret is provided by _reset_config.
        assert d.credential_available is True

    def test_manual_route_unknown_model_no_safe_route(self):
        with pytest.raises(NoSafeRoute) as exc_info:
            resolve_manual_route("nonexistent/model")
        assert exc_info.value.reason_code == "model_not_in_catalog"
        assert exc_info.value.upstream_called is False

    def test_manual_route_no_upstream_call(self):
        d = resolve_manual_route(_catalog_route_id())
        assert d.evidence_status == "resolved_not_called"

    def test_manual_route_no_fallback_by_default(self):
        d = resolve_manual_route(_route_id_outside_the_free_default())
        assert d.fallback_allowed is False
        assert d.eligible_fallback == []
        # B5: there is no external-fallback knob at all; a manual route only
        # ever walks the owner-selected tier roster.
        assert "external_fallback_disabled" not in d.reason_codes
        assert d.reason_codes == ["manual_selection"]

    def test_manual_route_never_offers_catalog_alternatives(self, two_model_catalog):
        d = resolve_manual_route(_catalog_route_id())
        assert d.fallback_allowed is False
        assert d.eligible_fallback == []

    def test_manual_route_id_is_candidate_specific(self):
        model = _catalog_route_id()
        d = resolve_manual_route(model)
        assert d.selected_route_id == f"platform:{model}"


# ============================================================================
# Resolve endpoint
# ============================================================================

class TestResolveEndpoint:

    def test_resolve_endpoint_still_resolves_catalog_models(self, client):
        resp = client.post(
            "/api/pilot/router/resolve",
            json={"model": _catalog_route_id(), "messages": [{"role": "user", "content": "hi"}]},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["route_mode"] == "manual"
        assert data["selected_model"] == _catalog_route_id()
        assert data["evidence_status"] == "resolved_not_called"
        assert data["selected_route_id"].startswith("platform:")
        # Single keyless Kilo route: always credential-ready, never fails
        # closed on a missing platform secret.
        assert data["credential_available"] is True

    def test_resolve_manual_model(self, client):
        model = _catalog_route_id()
        response=client.post("/api/pilot/router/resolve",json={
            "model":model,
            "messages":[{"role":"user","content":"hi"}]})
        assert response.status_code == 200
        data=response.json()
        assert data["route_mode"] == "manual"
        assert data["selected_model"] == model
        assert data["selected_route_id"] == f"platform:{model}"
        assert data["fallback_allowed"] is False
        assert data["eligible_fallback"] == []
        assert data["attempt_candidates"] == 1

    def test_resolve_unknown_model_400(self, client):
        resp = client.post(
            "/api/pilot/router/resolve",
            json={"model": "unknown-model", "messages": [{"role": "user", "content": "hi"}]},
        )
        assert resp.status_code in (400, 503)


# ============================================================================
# Fallback logic
# ============================================================================

class TestFallbackLogic:
    def test_timeout_fallback_allowed(self):
        assert is_error_fallback_allowed("upstream_timeout") is True

    def test_rate_limited_fallback_allowed(self):
        assert is_error_fallback_allowed("upstream_rate_limited") is True

    def test_server_error_fallback_allowed(self):
        assert is_error_fallback_allowed("upstream_server_error") is True

    def test_401_falls_back_to_the_next_candidate(self):
        # #7389: a candidate-level auth rejection advances; a request-content
        # rejection still stops (see test_malformed_request_no_fallback).
        assert is_error_fallback_allowed("upstream_auth_failed") is True

    def test_403_falls_back_to_the_next_candidate(self):
        assert is_error_fallback_allowed("upstream_auth_failed") is True

    def test_missing_key_advances_to_the_next_candidate(self):
        # Owner decision 2026-12-22: a candidate's own provisioning problem is
        # that candidate's failure, so it advances. (Old name:
        # test_missing_key_no_fallback, pinned the pre-decision rule.)
        assert is_error_fallback_allowed("missing_provider_key") is True

    def test_malformed_request_no_fallback(self):
        assert is_error_fallback_allowed("invalid_body") is False
        assert is_error_fallback_allowed("invalid_request") is False

    def test_unsupported_model_advances_to_the_next_candidate(self):
        # Owner decision 2026-12-22: a model that cannot serve the request is
        # that candidate's failure, so it advances. (Old name:
        # test_unsupported_feature_no_fallback, pinned the pre-decision rule.)
        assert is_error_fallback_allowed("unsupported_model") is True

    def test_generic_4xx_no_fallback(self):
        assert is_error_fallback_allowed("invalid_request") is False


class TestLiveFailClosed:
    def _install_keyless_live_probe(self, monkeypatch):
        """Patch the platform adapter to capture the outbound live request.

        Decision #1933 makes the keyless Kilo Gateway route the single
        catalog route, so live mode without a key is allowed by contract.
        The security property under test becomes: no Authorization header
        is emitted and no key is leaked into the response. The adapter is
        patched to a MockTransport so the test never touches the network.
        """
        original = plat.call_platform_chat_completions
        captured = {}

        def handler(request):
            captured["authorization"] = request.headers.get("authorization")
            captured["body"] = json.loads(request.read())
            return httpx.Response(200, json=_ok_upstream_json(KILO_UPSTREAM))

        async def fake(*, model_id, upstream_model, provider, platform_provider_id,
                      messages, temperature=0.2, max_tokens=300, transport=None):
            return await original(
                model_id=model_id,
                upstream_model=upstream_model,
                provider=provider,
                platform_provider_id=platform_provider_id,
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
                transport=httpx.MockTransport(handler),
            )

        monkeypatch.setattr(plat, "call_platform_chat_completions", fake)
        return captured

    def test_missing_key_live_allows_keyless_route(self, client, monkeypatch):
        """Live mode without active chain credentials fails closed."""
        monkeypatch.delenv(_binding_env_name(), raising=False)
        rcfg.provider_mode = "live"
        rcfg.api_key = ""
        captured = self._install_keyless_live_probe(monkeypatch)
        resp = client.post(
            chat_surface(),
            json={"model": _catalog_route_id(), "messages": [{"role": "user", "content": "hi"}]},
        )
        assert resp.status_code == 503
        assert captured == {}

    def test_placeholder_key_live_not_forwarded(self, client, monkeypatch):
        """A stale OpenRouter placeholder key does not satisfy Agnes."""
        monkeypatch.delenv(_binding_env_name(), raising=False)
        rcfg.provider_mode = "live"
        rcfg.api_key = "sk-your-key-here"
        captured = self._install_keyless_live_probe(monkeypatch)
        resp = client.post(
            chat_surface(),
            json={"model": _catalog_route_id(), "messages": [{"role": "user", "content": "hi"}]},
        )
        assert resp.status_code == 503
        assert captured == {}
        assert "sk-your-key-here" not in resp.text


# ============================================================================
# Mock mode
# ============================================================================

class TestMockMode:
    def test_mock_mode_returns_mock_response(self, client):
        response=client.post(chat_surface(),json={
            "model":_catalog_route_id(),"messages":[{"role":"user","content":"hi"}]})
        assert response.status_code == 200
        data=response.json()
        assert data["business14"]["provider_mode"] == "mock"
        assert data["business14"]["route_evidence_status"] == "mock_no_upstream_call"
        assert data["choices"][0]["message"]["content"]

    def test_mock_mode_zero_upstream(self, client):
        """Mock mode must never reach an upstream transport."""
        _set_live()  # live key present
        rcfg.provider_mode = "mock"  # but mode is mock
        # Mock mode should NOT use live transport — verify no auth error
        resp = client.post(
            chat_surface(),
            json={"model": _catalog_route_id(), "messages": [{"role": "user", "content": "hi"}]},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["business14"]["provider_mode"] == "mock"


# ============================================================================
# Live mode adapter (MockTransport)
# ============================================================================

class TestLiveAdapter:
    @pytest.mark.asyncio
    async def test_live_call_success_usage_propagates(self):
        # Keyless Kilo Gateway route: no Authorization header, fixed origin.
        rcfg.provider_mode = "live"
        rcfg.api_key = ""
        dialled = []
        async def fake_upstream(request):
            from app.pilot import platform_secrets as ps
            spec = ps.get_platform_provider(KILO_PLATFORM_PROVIDER_ID)
            # The provider spec owns the origin; the adapter dials its own
            # completed-response endpoint under it (no path value written here).
            dialled.append(request)
            assert str(request.url).startswith(spec.base_origin.rstrip("/") + "/")
            assert request.headers.get("authorization") is None
            body = json.loads(request.content)
            assert body["model"] == KILO_UPSTREAM
            assert "provider" not in body
            return httpx.Response(200, json={
                "id": "cmpl-live", "object": "chat.completion",
                "model": KILO_UPSTREAM,
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "live OK"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30},
            })
        result = await plat.call_platform_chat_completions(
            messages=[{"role": "user", "content": "hi"}],
            temperature=0.2,
            max_tokens=32,
            model_id=KILO_MODEL,
            upstream_model=KILO_UPSTREAM,
            provider=KILO_PROVIDER,
            platform_provider_id=KILO_PLATFORM_PROVIDER_ID,
            transport=httpx.MockTransport(fake_upstream),
        )
        assert result["_live"] is True
        assert result["usage"]["total_tokens"] == 30
        # Exactly one physical call, and it went to a path under the origin.
        assert len(dialled) == 1

    @pytest.mark.asyncio
    async def test_live_call_malformed_json(self):
        rcfg.provider_mode = "live"
        rcfg.api_key = ""
        from app.pilot.errors import MalformedUpstreamResponse
        async def fake_bad(request):
            return httpx.Response(200, text="not-json{{{")
        with pytest.raises(MalformedUpstreamResponse):
            await plat.call_platform_chat_completions(
                messages=[{"role": "user", "content": "hi"}],
                temperature=0.2, max_tokens=32,
                model_id=KILO_MODEL,
                upstream_model=KILO_UPSTREAM,
                provider=KILO_PROVIDER,
                platform_provider_id=KILO_PLATFORM_PROVIDER_ID,
                transport=httpx.MockTransport(fake_bad),
            )

    @pytest.mark.asyncio
    async def test_live_call_401(self):
        rcfg.provider_mode = "live"
        rcfg.api_key = ""
        from app.pilot.errors import UpstreamAuthFailed
        async def fake_401(request):
            return httpx.Response(401, json={"error": {"message": "unauthorized"}})
        with pytest.raises(UpstreamAuthFailed):
            await plat.call_platform_chat_completions(
                messages=[{"role": "user", "content": "hi"}],
                temperature=0.2, max_tokens=32,
                model_id=KILO_MODEL,
                upstream_model=KILO_UPSTREAM,
                provider=KILO_PROVIDER,
                platform_provider_id=KILO_PLATFORM_PROVIDER_ID,
                transport=httpx.MockTransport(fake_401),
            )

    @pytest.mark.asyncio
    async def test_live_call_timeout(self):
        rcfg.provider_mode = "live"
        rcfg.api_key = ""
        async def fake_timeout(request):
            raise httpx.TimeoutException("timed out")
        with pytest.raises(UpstreamTimeout):
            await plat.call_platform_chat_completions(
                messages=[{"role": "user", "content": "hi"}],
                temperature=0.2, max_tokens=32,
                model_id=KILO_MODEL,
                upstream_model=KILO_UPSTREAM,
                provider=KILO_PROVIDER,
                platform_provider_id=KILO_PLATFORM_PROVIDER_ID,
                transport=httpx.MockTransport(fake_timeout),
            )

    @pytest.mark.asyncio
    async def test_live_call_429(self):
        rcfg.provider_mode = "live"
        rcfg.api_key = ""
        from app.pilot.errors import UpstreamRateLimited
        async def fake_429(request):
            return httpx.Response(429, json={"error": {"message": "slow down"}})
        with pytest.raises(UpstreamRateLimited):
            await plat.call_platform_chat_completions(
                messages=[{"role": "user", "content": "hi"}],
                temperature=0.2, max_tokens=32,
                model_id=KILO_MODEL,
                upstream_model=KILO_UPSTREAM,
                provider=KILO_PROVIDER,
                platform_provider_id=KILO_PLATFORM_PROVIDER_ID,
                transport=httpx.MockTransport(fake_429),
            )

    @pytest.mark.asyncio
    async def test_live_call_500(self):
        rcfg.provider_mode = "live"
        rcfg.api_key = ""
        from app.pilot.errors import UpstreamServerError
        async def fake_500(request):
            return httpx.Response(500, json={"error": {"message": "oops"}})
        with pytest.raises(UpstreamServerError):
            await plat.call_platform_chat_completions(
                messages=[{"role": "user", "content": "hi"}],
                temperature=0.2, max_tokens=32,
                model_id=KILO_MODEL,
                upstream_model=KILO_UPSTREAM,
                provider=KILO_PROVIDER,
                platform_provider_id=KILO_PLATFORM_PROVIDER_ID,
                transport=httpx.MockTransport(fake_500),
            )

    @pytest.mark.asyncio
    async def test_live_call_no_key(self):
        # Kilo free tier is keyless: live without a key is allowed (#1933 S2).
        rcfg.provider_mode = "live"
        rcfg.api_key = ""
        async def fake_ok(request):
            assert request.headers.get("authorization") is None
            return httpx.Response(200, json={
                "id": "cmpl-keyless", "object": "chat.completion",
                "model": KILO_UPSTREAM,
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            })
        result = await plat.call_platform_chat_completions(
            messages=[{"role": "user", "content": "hi"}],
            temperature=0.2, max_tokens=32,
            model_id=KILO_MODEL,
            upstream_model=KILO_UPSTREAM,
            provider=KILO_PROVIDER,
            platform_provider_id=KILO_PLATFORM_PROVIDER_ID,
            transport=httpx.MockTransport(fake_ok),
        )
        assert result["_live"] is True


# ============================================================================
# Cost estimates
# ============================================================================

def _priced_catalog_model() -> CatalogModel:
    """A catalog route with a priced snapshot, whatever document is effective."""
    for cm in sorted(CATALOG_BY_ID.values(), key=lambda m: m.model_id):
        if cm.price_is_known and (cm.input_price_usd_per_1m or cm.output_price_usd_per_1m):
            return cm
    pytest.skip("the effective registry prices no catalog route")


_fixture_prefix = "synthetic-fixture"


class TestCostEstimate:
    def test_price_known_estimate(self):
        cm = _priced_catalog_model()
        assert cm.price_is_known
        expected = cm.input_price_usd_per_1m + cm.output_price_usd_per_1m
        usd = cm.estimate_cost_usd(1_000_000, 1_000_000)
        assert usd is not None
        assert usd == pytest.approx(expected, rel=1e-9)

    def test_free_route_known_zero_estimate(self):
        """Validate zero-price math with data-only fixture, never retired catalog model."""
        cm=CatalogModel(
            model_id="test/zero-price",upstream_model="test/zero-price",
            display_name="Test zero",provider="Test",provider_type="platform",
            input_price_usd_per_1m=0.0,output_price_usd_per_1m=0.0,
            capabilities=frozenset({"chat","free"}))
        assert cm.price_is_known
        assert cm.estimate_cost_usd(1000,500) == 0.0
        assert cm.estimate_cost_krw(1000,500) == 0.0

    def test_price_unknown_null(self):
        cm = CatalogModel(
            model_id="test/unknown-price",
            upstream_model="test/unknown-price",
            display_name="Unknown Price",
            provider="Test",
            provider_type="external",
            input_price_usd_per_1m=None,
            output_price_usd_per_1m=None,
        )
        assert cm.price_is_known is False
        assert cm.estimate_cost_usd(1000, 500) is None
        assert cm.estimate_cost_krw(1000, 500) is None

    def test_krw_uses_configured_rate(self):
        cm = _priced_catalog_model()
        expected_usd = cm.input_price_usd_per_1m + cm.output_price_usd_per_1m
        krw = cm.estimate_cost_krw(1_000_000, 1_000_000)
        assert krw is not None
        assert krw == pytest.approx(expected_usd * 1380, rel=1e-9)

    def test_live_response_has_estimate(self):
        _set_live()
        from app.pilot.gateway import _build_b14_live_metadata as build_live_metadata
        cm=_priced_catalog_model()
        assert cm.price_is_known
        expected=cm.estimate_cost_usd(1_000_000,1_000_000)
        meta=build_live_metadata(
            request_id="b14req_test",model_id=cm.model_id,
            upstream_model=cm.upstream_model,provider=cm.provider,
            latency_ms=100,prompt_tokens=1_000_000,
            completion_tokens=1_000_000,total_tokens=2_000_000)
        assert meta["estimated_usd"] == pytest.approx(expected,rel=1e-9)
        assert meta["estimated_krw"] == pytest.approx(expected*1380,rel=1e-9)
        assert meta["cost_basis"] != "known_free"

    def test_free_route_live_metadata_known_free(self, monkeypatch):
        """Zero cost remains supported for synthetic evidenced-free catalog metadata."""
        import app.pilot.catalog as cat
        from app.pilot.gateway import _build_b14_live_metadata as build_live_metadata
        cm=CatalogModel(
            model_id=f"{_fixture_prefix}/known-free",upstream_model=f"{_fixture_prefix}/known-free",
            display_name="Test free",provider="Fixture",provider_type="platform",
            input_price_usd_per_1m=0.0,output_price_usd_per_1m=0.0,
            capabilities=frozenset({"chat","free"}))
        monkeypatch.setitem(cat.CATALOG_BY_ID,cm.model_id,cm)
        meta=build_live_metadata(
            request_id="b14req_test",model_id=cm.model_id,
            upstream_model=cm.upstream_model,provider=cm.provider,
            latency_ms=100,prompt_tokens=1000,completion_tokens=500,
            total_tokens=1500,actual_response_model=f"{_fixture_prefix}/actual")
        assert meta["estimated_usd"] == 0.0
        assert meta["estimated_krw"] == 0.0
        assert meta["cost_basis"] == "known_free"
        assert meta["actual_response_model"] == f"{_fixture_prefix}/actual"


# ============================================================================
# API metadata completeness
# ============================================================================

class TestMetadataCompleteness:
    _REQUIRED_FIELDS = {
        "route_mode",
        "selected_provider",
        "selected_model",
        "selected_upstream_model",
        "actual_response_model",
        "selected_route_id",
        "reason_codes",
        "fallback_allowed",
        "fallback_used",
        "attempt_count",
        "attempt_evidence",
        "route_evidence_status",
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "estimated_usd",
        "estimated_krw",
        "cost_basis",
        "request_id",
        "provider_mode",
    }

    def test_mock_chat_metadata_complete(self, client):
        resp = client.post(
            chat_surface(),
            json={"model": _catalog_route_id(), "messages": [{"role": "user", "content": "hi"}]},
        )
        assert resp.status_code == 200
        biz14 = resp.json()["business14"]
        assert self._REQUIRED_FIELDS.issubset(set(biz14))
        # B7: the retired auto-lane policy descriptor is no longer reported.
        assert "routing_policy" not in biz14
        assert biz14["provider_mode"] == "mock"

    def test_resolve_metadata_complete(self, client):
        resp = client.post(
            "/api/pilot/router/resolve",
            json={"model": _catalog_route_id(), "messages": [{"role": "user", "content": "hi"}]},
        )
        assert resp.status_code == 200
        data = resp.json()
        for field in ("route_mode", "selected_provider", "selected_model", "selected_route_id",
                      "reason_codes", "fallback_allowed", "eligible_fallback", "credential_available",
                      "evidence_status", "request_id", "provider_mode"):
            assert field in data, f"missing {field}"


# ============================================================================
# Health / Models endpoints
# ============================================================================

class TestEndpoints:
    def test_health_includes_b14_info(self, client):
        resp = client.get("/api/pilot/admin/health")
        assert resp.status_code == 200
        data = resp.json()
        assert "business14" in data
        assert data["business14"]["provider_mode"] == "mock"

    def test_models_includes_catalog(self, client):
        resp = client.get("/api/pilot/admin/models")
        assert resp.status_code == 200
        data = resp.json()
        catalog = data.get("catalog", [])
        assert len(catalog) >= len(CATALOG_MODELS)
        ids = {m["id"] for m in catalog}
        assert not (ids & retired_model_ids())
        assert ids == {mid for mid, item in CATALOG_BY_ID.items() if item.enabled}

    def test_legacy_models_still_work(self, client):
        from app.pilot.config import pilot_settings
        pilot_settings.pilot_base_url = "https://api.example.com"
        pilot_settings.pilot_model_id = "test-model-v1"
        resp = client.get("/api/pilot/admin/models")
        assert resp.status_code == 200
        assert "test-model-v1" in resp.text

    def test_health_legacy_still_works(self, client):
        from app.pilot.config import pilot_settings
        pilot_settings.pilot_base_url = "https://api.example.com"
        pilot_settings.pilot_model_id = "test-model-v1"
        resp = client.get("/api/pilot/admin/health")
        assert resp.status_code == 200
        assert "business14" in resp.json()


# ============================================================================
# Catalog / registry
# ============================================================================

class TestCatalog:
    def test_catalog_minimum_models(self):
        ids = {m.model_id for m in CATALOG_MODELS}
        # Historical public auto/free catalog has no route; live registry is JSON.
        assert ids == set()
        from app.pilot.model_registry_file import installed_model_ids
        from app.pilot.catalog import CATALOG_BY_ID
        assert installed_model_ids() == frozenset(CATALOG_BY_ID)

    def test_all_catalog_models_enabled(self):
        assert all(m.enabled for m in CATALOG_MODELS)

    def test_catalog_by_id_lookup(self):
        retired = retired_model_ids()
        assert retired, "the registry document must record its retired routes"
        for retired_id in retired:
            assert get_catalog_by_id(retired_id) is None
        assert get_catalog_by_id(a_model_id()) is not None
        assert get_catalog_by_id("nonexistent") is None




    def test_list_catalog_summaries_shape(self):
        summaries = list_catalog_summaries()
        assert len(summaries) == len(CATALOG_MODELS)
        assert summaries == []
        from app.pilot.model_registry_file import read_registry
        assert all("id" in m and "input_price_usd_per_1m" in m for m in read_registry()["models"])


# ============================================================================
# Legacy registry compatibility
# ============================================================================

class TestLegacyCompat:
    def test_legacy_registry_health(self, client):
        from app.pilot.config import pilot_settings
        from app.pilot.registry import reset_registry
        registry_data = [{
            "provider_id": "provider-a",
            "display_name": "Provider A",
            "base_url": "https://api.provider-a.example",
            "timeout_seconds": 30,
            "models": [{"model_id": "model-a-v1", "upstream_model": "upstream-a", "display_name": "Model A", "enabled": True}],
        }]
        pilot_settings.provider_registry_json = json.dumps(registry_data)
        reset_registry()
        resp = client.get("/api/pilot/admin/health")
        assert resp.status_code == 200
        assert resp.json()["mode"] == "byok-multi-provider-pilot"

    def test_legacy_chat_still_works(self, client):
        """Legacy BYOK chat must still work (model-a-v1 via X-Business14-Provider-Key)."""
        from app.pilot.config import pilot_settings
        from app.pilot.registry import reset_registry
        registry_data = [{
            "provider_id": "provider-a",
            "display_name": "Provider A",
            "base_url": "https://api.provider-a.example",
            "timeout_seconds": 30,
            "models": [{"model_id": "model-a-v1", "upstream_model": "upstream-a", "display_name": "Model A", "enabled": True}],
        }]
        pilot_settings.provider_registry_json = json.dumps(registry_data)
        reset_registry()
        from app.pilot import provider as prv
        original = prv.call_chat_completions
        async def fake_call(**kw):
            return {"id": "test", "object": "chat.completion", "model": "model-a-v1",
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": "Hello!"}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 5, "completion_tokens": 10, "total_tokens": 15},
                    "business14": {"mode": "byok-multi-provider-pilot", "provider": "provider-a", "latency_ms": 100, "estimated_krw": None, "request_id": "b14req_test"}}
        prv.call_chat_completions = fake_call
        try:
            resp = client.post(
                chat_surface(),
                json={"model": "model-a-v1", "messages": [{"role": "user", "content": "hi"}]},
                headers={"X-Business14-Provider-Key": "sk-real-key-12345abcdef"},
            )
        finally:
            prv.call_chat_completions = original
        assert resp.status_code == 200
        assert resp.json()["business14"]["mode"] == "byok-multi-provider-pilot"


# ============================================================================
# Korean UI journey
# ============================================================================

class TestKoreanUIJourney:
    def test_workspace_page_has_start_screen(self, client):
        resp = client.get("/workspace")
        assert resp.status_code == 200
        text = resp.text
        assert "start_prompt" in text
        assert "start_model" in text
        assert "start_send" in text
        assert "모의 응답" in text or "실제 Provider" in text

    def test_workspace_page_shows_mock_label(self, client):
        resp = client.get("/workspace")
        assert "모의 응답 · 실제 Provider 호출 없음" in resp.text

    def test_workspace_page_catalog_options(self, client):
        resp=client.get("/workspace")
        assert resp.status_code == 200
        for retired_id in retired_model_ids():
            assert retired_id not in resp.text

    def test_start_js_loaded(self, client):
        resp = client.get("/workspace")
        assert 'src="/start.js' in resp.text

    def test_start_css_loaded(self, client):
        resp = client.get("/workspace")
        assert 'href="/start.css' in resp.text

    def test_start_js_no_innerhtml_for_content(self):
        import os
        js_path = os.path.join(os.path.dirname(__file__), "..", "static", "start.js")
        with open(js_path, encoding="utf-8") as f:
            js = f.read()
        # innerHTML is only allowed in comments — content is rendered via textContent/replaceChildren
        import re
        code = re.sub(r"/\*.*?\*/", "", js, flags=re.DOTALL)
        code = re.sub(r"//.*?$", "", code, flags=re.MULTILINE)
        assert "innerHTML" not in code, "innerHTML must not be used for content rendering"
        assert "replaceChildren" in js or "textContent" in js

    def test_start_js_try_finally(self):
        import os
        js_path = os.path.join(os.path.dirname(__file__), "..", "static", "start.js")
        with open(js_path, encoding="utf-8") as f:
            js = f.read()
        assert "finally {" in js, "sendMessage must use try/finally"
        assert "state.isSending = false" in js

    def test_workspace_config_has_b14_fields(self, client):
        resp = client.get("/workspace")
        import re
        m = re.search(
            r'<script id="workspace-config" type="application/json">\s*(.*?)\s*</script>',
            resp.text, re.DOTALL,
        )
        assert m
        config = json.loads(m.group(1))
        assert "b14ProviderMode" in config
        assert "b14CatalogModels" in config
        assert config["b14ProviderMode"] == "mock"

    def test_keyboard_send_enter(self):
        """start.js must support Enter-to-send on the prompt."""
        import os
        js_path = os.path.join(os.path.dirname(__file__), "..", "static", "start.js")
        with open(js_path, encoding="utf-8") as f:
            js = f.read()
        assert "onPromptKeydown" in js
        assert "e.key === \"Enter\"" in js


# ============================================================================
# Mobile responsive
# ============================================================================

class TestMobileResponsive:
    def test_start_css_mobile_no_overflow(self):
        import os
        css_path = os.path.join(os.path.dirname(__file__), "..", "static", "start.css")
        with open(css_path, encoding="utf-8") as f:
            css = f.read()
        assert "@media (max-width: 768px)" in css
        assert "grid-template-columns: 1fr" in css  # single column on mobile

    def test_base_mobile_css_exists(self):
        import os
        css_path = os.path.join(os.path.dirname(__file__), "..", "static", "app.css")
        with open(css_path, encoding="utf-8") as f:
            css = f.read()
        assert "@media (max-width: 768px)" in css
        assert "overflow-x" in css or "max-width: 100%" in css


# ============================================================================
# External network: 0
# ============================================================================

class TestNoExternalNetwork:
    def test_mock_mode_zero_external_requests(self, client):
        """Mock mode must make zero upstream HTTP calls (verified via mock transport)."""
        original = plat.call_platform_chat_completions
        calls = []
        async def spy(*args, **kwargs):
            calls.append(kwargs.get("transport"))
            return await original(*args, **kwargs)
        plat.call_platform_chat_completions = spy
        try:
            resp = client.post(
                chat_surface(),
                json={"model": _catalog_route_id(), "messages": [{"role": "user", "content": "hi"}]},
            )
        finally:
            plat.call_platform_chat_completions = original
        assert resp.status_code == 200
        # In mock mode, no transport is passed (mock short-circuits before transport)
        assert all(t is None for t in calls), "mock mode should not use transport"

    def test_all_tests_use_mock_transport_only(self):
        """The test suite itself never creates a real network transport."""
        import re
        import os
        import glob
        test_dir = os.path.dirname(__file__)
        this_file = os.path.basename(__file__)
        for f in glob.glob(os.path.join(test_dir, "test_*.py")):
            basename = os.path.basename(f)
            if basename == this_file:
                continue  # self-references in this file's assertions are not network usage
            with open(f, encoding="utf-8") as fh:
                content = fh.read()
            if basename == "test_owner_startup_command.py":
                # This regression intentionally probes the subprocess over loopback only.
                # Keep the exception narrow so it can never become an upstream-network test.
                assert "http://127.0.0.1:" in content
                assert "https://" not in content
                # No provider host may appear: every host comes from the registry.
                for host in _registry_hosts():
                    assert host not in content
                assert "requests." not in content
                assert "httpx." not in content
                continue
            # All other tests remain transport-mocked/network-free.
            assert "urllib.request.urlopen(" not in content, f"{f} uses urllib"
            assert "requests.get(" not in content, f"{f} uses requests.get"
            assert "httpx.Client(" not in content, f"{f} uses httpx.Client"
            assert "http.client" not in content, f"{f} uses http.client"


# ============================================================================
# Error body / response limits
# ============================================================================

class TestResponseLimits:
    def test_malformed_upstream_json(self):
        from app.pilot.errors import MalformedUpstreamResponse
        assert MalformedUpstreamResponse().code == "malformed_upstream_response"

    def test_oversized_body_limit_configured(self):
        assert rcfg.max_response_bytes == 1024 * 1024

    def test_timeout_bounds_configured(self):
        timeout = rcfg.build_http_timeout()
        # Same single source as the live B14 completed and SSE adapters.
        # #9632: read bound is the stream idle limit (30 s, 12-09 결정).
        assert (timeout.connect, timeout.read, timeout.write, timeout.pool) == (
            15.0, 30.0, 120.0, 60.0
        )


# ============================================================================
# Route smoke — all existing routes preserved
# ============================================================================

class TestRouteSmoke:
    def test_all_routes(self, client):
        routes = ["/", "/models", "/playground", "/api-keys", "/docs", "/usage",
                  "/pricing", "/access", "/pilot", "/workspace",
                  "/api/pilot/health", "/api/pilot/models"]
        for route in routes:
            resp = client.get(route)
            assert resp.status_code == 200, f"{route} returned {resp.status_code}"


# ============================================================================
# Alpha 1 correction regressions (Web CTO review blockers)
# ============================================================================

def _ok_upstream_json(model: str) -> dict:
    return {
        "id": "cmpl-correction",
        "object": "chat.completion",
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": "OK"},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 1000, "completion_tokens": 1000, "total_tokens": 2000},
    }


class TestFreeRouterExactRoute:
    def test_free_router_catalog_exact_upstream_id(self):
        retired = retired_model_ids()
        assert retired, "the registry document must record its retired routes"
        for retired_id in retired:
            assert get_catalog_by_id(retired_id) is None
        # The exact-id lane answers only ids installed by the effective registry.
        installed = installed_model_ids()
        assert installed
        for installed_id in installed:
            assert get_catalog_by_id(installed_id) is not None

    @pytest.mark.asyncio
    async def test_free_router_request_body_exact_and_actual_model_preserved(self):
        _set_live()
        captured = []
        concrete_free_model = KILO_MODEL

        async def handler(request):
            captured.append(json.loads(request.read()))
            return httpx.Response(200, json=_ok_upstream_json(concrete_free_model))

        result = await plat.call_platform_chat_completions(
            messages=[{"role": "user", "content": "안녕"}],
            temperature=0.2,
            max_tokens=16,
            model_id=KILO_MODEL,
            upstream_model=KILO_MODEL,
            provider=KILO_PROVIDER,
            platform_provider_id=KILO_PLATFORM_PROVIDER_ID,
            transport=httpx.MockTransport(handler),
        )
        assert captured[0]["model"] == KILO_MODEL
        assert "provider" not in captured[0]
        assert result["_requested_upstream_model"] == KILO_MODEL
        assert result["_actual_response_model"] == concrete_free_model
        assert result["model"] == concrete_free_model


class TestCatalogSourceContract:
    def test_catalog_source_metadata(self):
        from app.pilot.model_registry_file import read_registry
        rows=read_registry()["models"]
        from app.pilot.catalog import CATALOG_BY_ID
        assert len(rows) == len(CATALOG_BY_ID)
        assert all(m["source"] and m["source_checked_at"] and m["upstream_model"] for m in rows)
        assert list_catalog_summaries() == []

    def test_kilo_route_price_snapshot(self):
        retired = retired_model_ids()
        assert retired, "the registry document must record its retired routes"
        for retired_id in retired:
            assert get_catalog_by_id(retired_id) is None
            assert retired_id not in CATALOG_BY_ID


class TestFallbackFailClosed:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("status,expected_code,allowed", [
        # Owner decision 2026-12-22: a 400 travels as an upstream_client_error
        # reason (upstream_http_400) the walk advances on, like the other 4xx.
        (400, "upstream_client_error", True),
        # #7389: 404 means this candidate cannot serve, so it advances; the
        # owner decision 2026-12-22 makes 422 advance too.
        (404, "upstream_client_error", True),
        (422, "upstream_client_error", True),
    ])
    async def test_client_errors_raise_and_policy_matches_status(self, status, expected_code, allowed):
        _set_live()
        from app.pilot.errors import PilotError

        async def handler(request):
            return httpx.Response(status, json={"error": {"message": "rejected"}})

        with pytest.raises(PilotError) as exc_info:
            await plat.call_platform_chat_completions(
                messages=[{"role": "user", "content": "hi"}],
                temperature=0.2,
                max_tokens=16,
                model_id=KILO_MODEL,
                upstream_model=KILO_MODEL,
                provider=KILO_PROVIDER,
                platform_provider_id=KILO_PLATFORM_PROVIDER_ID,
                transport=httpx.MockTransport(handler),
            )
        assert exc_info.value.code == expected_code
        assert is_error_fallback_allowed(
            exc_info.value.code, reason=getattr(exc_info.value, "reason", None)) is allowed

    def test_unknown_exception_no_fallback_in_gateway(self, client):
        _set_live()
        original = plat.call_platform_chat_completions
        calls = []

        async def fake(*, model_id, upstream_model, provider, platform_provider_id, messages, temperature=0.2, max_tokens=300, transport=None):
            calls.append(model_id)
            raise ValueError("unexpected")

        plat.call_platform_chat_completions = fake
        try:
            resp = client.post(
                chat_surface(),
                json={
                    "model": _catalog_route_id(),
                    "messages": [{"role": "user", "content": "hi"}],
                },
            )
        finally:
            plat.call_platform_chat_completions = original

        assert resp.status_code == 500
        data = resp.json()
        assert data["error"]["code"] == "internal_error"
        assert data["error"]["fallback_used"] is False
        assert data["error"]["attempt_count"] == 1
        assert len(calls) == 1


class TestOptionEnforcement:

    def test_allow_external_fallback_field_is_ignored_with_deprecation_log(
        self, client, caplog
    ):
        """B5 grace: the retired knob is accepted, logged, and dropped.

        The deployed callers still send it, so this release must not refuse it;
        the value never reaches routing, and the next release refuses it again.
        """
        import logging

        with caplog.at_level(logging.WARNING, logger="korean-ai-platform.pilot"):
            for value in (False, True):
                resp = client.post(
                    chat_surface(),
                    json={
                        "model": _catalog_route_id(),
                        "messages": [{"role": "user", "content": "hi"}],
                        "business14": {"allow_external_fallback": value},
                    },
                )
                assert resp.status_code == 200
                biz14 = resp.json()["business14"]
                assert "allow_external_fallback" not in biz14
        assert any(
            "b14_deprecated_business14_fields_ignored" in record.message
            and "allow_external_fallback" in record.getMessage()
            for record in caplog.records
        )

    def test_scorer_era_options_are_ignored_with_deprecation_log(
        self, client, caplog
    ):
        """B4 grace: scorer-era options are accepted, logged, and dropped."""
        import logging

        with caplog.at_level(logging.WARNING, logger="korean-ai-platform.pilot"):
            for option in (
                {"task_type": "coding"},
                {"optimize_for": "cost"},
                {"provider_order": [SECONDARY_PROVIDER]},
                {"allow_paid": True},
                {"max_attempts": 3},
            ):
                resp = client.post(
                    "/api/pilot/router/resolve",
                    json={
                        "model": _catalog_route_id(),
                        "messages": [{"role": "user", "content": "hi"}],
                        "business14": option,
                    },
                )
                assert resp.status_code == 200, option
                # The dropped value never reaches routing: the decision carries
                # no ignored_options recording for it.
                assert not any(
                    rc.startswith("ignored_options:")
                    for rc in resp.json()["reason_codes"]
                ), option
        assert any(
            "b14_deprecated_business14_fields_ignored" in record.message
            for record in caplog.records
        )

    def test_deprecated_options_ignore_even_invalid_values(self, client):
        """Grace drops the retired names whatever the value; only genuinely
        unknown fields are refused."""
        for option in (
            {"provider_order": "Anthropic"},
            {"task_type": "not-a-task"},
        ):
            resp = client.post(
                "/api/pilot/router/resolve",
                json={
                    "model": _catalog_route_id(),
                    "messages": [{"role": "user", "content": "hi"}],
                    "business14": option,
                },
            )
            assert resp.status_code == 200, option

    def test_unknown_business14_field_422(self, client):
        resp = client.post(
            "/api/pilot/router/resolve",
            json={
                "model": _catalog_route_id(),
                "messages": [{"role": "user", "content": "hi"}],
                "business14": {"unsupported_option": True},
            },
        )
        assert resp.status_code == 422


class TestProviderOwnedLimits:
    def test_no_b14_context_or_generation_shadow_ceiling(self):
        from app.pilot.gateway import _validate_body

        messages = [{"role": "user", "content": "x" * 32001}]
        messages.extend({"role": "user", "content": "ok"} for _ in range(100))
        result = _validate_body({
            "model": _catalog_route_id(),
            "messages": messages,
            "temperature": 3.25,
            "max_tokens": 2**31,
        })
        assert len(result["messages"]) == 101
        assert len(result["messages"][0]["content"]) == 32001
        assert result["temperature"] == 3.25
        assert result["max_tokens"] == 2**31

    @pytest.mark.parametrize("parameter,value", [
        ("max_tokens", -1),
        ("max_tokens", 0),
        ("temperature", float("inf")),
        ("temperature", float("nan")),
    ])
    def test_malformed_values_still_rejected(self, parameter, value):
        from app.pilot.gateway import _validate_body, _InvalidBody
        with pytest.raises(_InvalidBody):
            _validate_body({
                "model": _catalog_route_id(),
                "messages": [{"role": "user", "content": "ok"}],
                parameter: value,
            })


class TestStreamedResponseLimit:
    @pytest.mark.asyncio
    async def test_long_framed_stream_exceeds_the_frame_bound_without_rejection(self):
        """Healthy provider SSE may run past one frame's bound across many frames.

        The fixture is sized against the current guard, so it stays a stream that
        is bigger than the bound without being a runaway body.
        """
        rcfg.provider_mode = "live"
        event = b"data: " + json.dumps({
            "choices": [{"delta": {"content": "x" * 115_000}, "finish_reason": None}]
        }).encode() + b"\n\n"
        payload = event * 100 + b"data: [DONE]\n\n"
        assert len(payload) > plat.MAX_RESPONSE_BYTES

        def respond(request):
            return httpx.Response(200, content=payload)

        events = [
            part async for part in plat.stream_platform_chat_completions(
                model_id=KILO_MODEL,
                upstream_model=KILO_UPSTREAM,
                provider=KILO_PROVIDER,
                platform_provider_id=KILO_PLATFORM_PROVIDER_ID,
                messages=[{"role": "user", "content": "hi"}],
                transport=httpx.MockTransport(respond),
            )
        ]
        assert len([e for e in events if e.delta_content]) == 100
        assert events[-1].done is True

    @pytest.mark.asyncio
    async def test_oversize_response_aborts_before_full_body(self):
        # Platform streaming enforces MAX_RESPONSE_BYTES without buffering.
        rcfg.provider_mode = "live"
        rcfg.api_key = ""
        from app.pilot.errors import UpstreamResponseTooLarge

        # Half the guard per chunk, so the third one is what crosses it, whatever
        # number the guard carries today (#5734 stage 2 moved it to 10MiB).
        chunk = b"x" * (plat.MAX_RESPONSE_BYTES // 2 + 1)
        chunks = [chunk, chunk, chunk, b'{"never": "fully read"}']

        class CountingStream(httpx.AsyncByteStream):
            def __init__(self, parts):
                self.parts = parts
                self.consumed = 0

            async def __aiter__(self):
                for part in self.parts:
                    self.consumed += 1
                    yield part

            async def aclose(self) -> None:
                return None

        stream = CountingStream(chunks)

        async def handler(request):
            return httpx.Response(200, stream=stream)

        with pytest.raises(UpstreamResponseTooLarge):
            async for _ in plat.stream_platform_chat_completions(
                messages=[{"role": "user", "content": "hi"}],
                temperature=0.2,
                max_tokens=16,
                model_id=KILO_MODEL,
                upstream_model=KILO_UPSTREAM,
                provider=KILO_PROVIDER,
                platform_provider_id=KILO_PLATFORM_PROVIDER_ID,
                transport=httpx.MockTransport(handler),
            ):
                pass
        assert stream.consumed < len(chunks)
        # Owner decision 2026-12-22: an oversize response is that candidate's
        # failure, so it advances to the next-ranked candidate.
        assert is_error_fallback_allowed("upstream_response_too_large") is True


class TestOwnerEnvWorkflow:
    def test_env_bootstrap_loads_file(self, tmp_path, monkeypatch):
        from app.env_bootstrap import load_env_file

        key = "B14_TEST_ENV_BOOTSTRAP_KEY"
        export_key = "B14_TEST_ENV_BOOTSTRAP_EXPORT"
        monkeypatch.delenv(key, raising=False)
        monkeypatch.delenv(export_key, raising=False)

        env_file = tmp_path / ".env"
        env_file.write_text(
            "# comment\n"
            f"{key}=hello\n"
            f'export {export_key}="quoted value"\n',
            encoding="utf-8",
        )
        try:
            loaded = load_env_file(env_file)
            assert loaded == 2
            assert os.environ.get(key) == "hello"
            assert os.environ.get(export_key) == "quoted value"
        finally:
            monkeypatch.delenv(key, raising=False)
            monkeypatch.delenv(export_key, raising=False)

    def test_env_bootstrap_does_not_overwrite_existing(self, tmp_path, monkeypatch):
        from app.env_bootstrap import load_env_file

        key = "B14_TEST_ENV_BOOTSTRAP_EXISTING"
        monkeypatch.setenv(key, "existing")
        env_file = tmp_path / ".env"
        env_file.write_text(f"{key}=from_file\n", encoding="utf-8")
        loaded = load_env_file(env_file)
        assert loaded == 0
        assert os.environ.get(key) == "existing"

    def test_documented_startup_command_in_readme(self):
        from pathlib import Path
        readme = Path(__file__).resolve().parent.parent / "README.md"
        text = readme.read_text(encoding="utf-8")
        assert "python3 -m uvicorn app.main:app --host 127.0.0.1 --port 8000" in text
        assert "python3 -m uvicorn app.main:app --env-file .env" not in text
        assert "app.main` loads working-directory `.env`" in text

    @requires_owner_document
    def test_secret_not_exposed_when_key_configured(self, client, monkeypatch):
        openrouter_secret = "sk-or-v1-super-secret-abcdef1234567890"
        platform_secret = "sk-sensenova-super-secret-abcdef1234567890"
        _set_live(openrouter_secret)
        # A platform-owned slot the document declares: the health surface must
        # see the key without either value reaching a page.
        monkeypatch.setenv(sorted(credential_binding_names())[0], platform_secret)
        resp = client.get("/api/pilot/admin/health")
        assert resp.status_code == 200
        assert resp.json()["business14"]["has_key"] is True
        for path in ("/api/pilot/health", "/api/pilot/models", "/workspace"):
            page = client.get(path)
            assert page.status_code == 200
            assert openrouter_secret not in page.text
            assert platform_secret not in page.text


# ============================================================================
# Issue 2: Manual route default fallback separation
# ============================================================================


class TestManualRouteDefaultFallback:
    """Manual model ID: there is no fallback knob anymore (B5).

    The retired allow_external_fallback option is rejected as an unknown
    business14 field; a manual route walks only the owner-pinned tier roster.
    """

    def test_manual_model_no_business14_resolve(self, client):
        """manual model, no business14 → no fallback, one attempt."""
        resp = client.post(
            "/api/pilot/router/resolve",
            json={"model": _catalog_route_id(), "messages": [{"role": "user", "content": "hi"}]},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["route_mode"] == "manual"
        assert data["fallback_allowed"] is False
        assert data["eligible_fallback"] == []
        assert data["attempt_candidates"] == 1
        assert data["selected_route_id"] == f"platform:{_catalog_route_id()}"

    def test_manual_model_empty_business14_resolve(self, client):
        """manual model, empty business14 → no fallback, one attempt."""
        resp = client.post(
            "/api/pilot/router/resolve",
            json={
                "model": _catalog_route_id(),
                "messages": [{"role": "user", "content": "hi"}],
                "business14": {},
            },
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["fallback_allowed"] is False
        assert data["eligible_fallback"] == []
        assert data["attempt_candidates"] == 1
        assert data["selected_route_id"] == f"platform:{_catalog_route_id()}"

    def test_manual_model_explicit_false_resolve(self, client):
        """manual model, allow_external_fallback=false → accepted-and-dropped
        during the B5 grace release; the resolve still offers no candidates."""
        resp = client.post(
            "/api/pilot/router/resolve",
            json={
                "model": _catalog_route_id(),
                "messages": [{"role": "user", "content": "hi"}],
                "business14": {"allow_external_fallback": False},
            },
        )
        assert resp.status_code == 200
        assert resp.json()["fallback_allowed"] is False
        assert resp.json()["eligible_fallback"] == []
        assert resp.json()["attempt_candidates"] == 1

    def test_manual_model_explicit_true_resolve(self, client, two_model_catalog):
        """manual model, allow_external_fallback=true → the value is dropped, so
        no catalog substitution appears even in the grace release (B5)."""
        resp = client.post(
            "/api/pilot/router/resolve",
            json={
                "model": _catalog_route_id(),
                "messages": [{"role": "user", "content": "hi"}],
                "business14": {"allow_external_fallback": True},
            },
        )
        assert resp.status_code == 200
        assert resp.json()["fallback_allowed"] is False
        assert resp.json()["eligible_fallback"] == []
        assert resp.json()["attempt_candidates"] == 1

    def test_manual_model_no_business14_chat_one_attempt(self, client):
        """manual model, no business14 → only 1 upstream call, no fallback."""
        _set_live()
        pass  # OpenRouter retired (#1933 S2): platform adapter is patched directly
        original = plat.call_platform_chat_completions
        calls = []

        async def fake(*, model_id, upstream_model, provider, platform_provider_id, messages, temperature=0.2, max_tokens=300, transport=None):
            calls.append(model_id)
            return {
                "id": "cmpl-test", "object": "chat.completion",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "OK"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 10, "total_tokens": 15},
                "_live": True,
                "_requested_upstream_model": upstream_model,
                "_actual_response_model": upstream_model,
            }

        plat.call_platform_chat_completions = fake
        try:
            resp = client.post(
                chat_surface(),
                json={"model": KILO_MODEL, "messages": [{"role": "user", "content": "hi"}]},
            )
        finally:
            plat.call_platform_chat_completions = original

        assert resp.status_code == 200
        biz14 = resp.json()["business14"]
        assert biz14["fallback_allowed"] is False
        assert biz14["attempt_count"] == 1
        assert biz14["fallback_used"] is False
        assert len(calls) == 1

    def test_manual_model_429_stays_single_attempt(self, client, two_model_catalog):
        """A manual route without the owner roster never advances on 429 (B5)."""
        _set_live()
        pass  # OpenRouter retired (#1933 S2): platform adapter is patched directly
        from app.pilot.errors import UpstreamRateLimited
        original = plat.call_platform_chat_completions
        calls = []

        async def fake(*, model_id, upstream_model, provider, platform_provider_id, messages, temperature=0.2, max_tokens=300, transport=None):
            calls.append(model_id)
            raise UpstreamRateLimited()

        plat.call_platform_chat_completions = fake
        try:
            resp = client.post(
                chat_surface(),
                json={
                    "model": KILO_MODEL,
                    "messages": [{"role": "user", "content": "hi"}],
                },
            )
        finally:
            plat.call_platform_chat_completions = original

        assert resp.status_code == 429
        assert resp.json()["error"]["code"] == "upstream_rate_limited"
        assert resp.json()["error"]["fallback_used"] is False
        assert resp.json()["error"]["attempt_count"] == 1
        assert len(calls) == 1

    def test_manual_model_explicit_true_401_no_fallback(self, client):
        """manual model, allow_external_fallback=true → 401 NO fallback (fail closed)."""
        _set_live()
        pass  # OpenRouter retired (#1933 S2): platform adapter is patched directly
        from app.pilot.errors import UpstreamAuthFailed
        original = plat.call_platform_chat_completions
        calls = []

        async def fake(*, model_id, upstream_model, provider, platform_provider_id, messages, temperature=0.2, max_tokens=300, transport=None):
            calls.append(model_id)
            raise UpstreamAuthFailed()

        plat.call_platform_chat_completions = fake
        try:
            resp = client.post(
                chat_surface(),
                json={
                    "model": KILO_MODEL,
                    "messages": [{"role": "user", "content": "hi"}],
                },
            )
        finally:
            plat.call_platform_chat_completions = original

        assert resp.status_code == 401
        assert resp.json()["error"]["code"] == "upstream_auth_failed"
        assert resp.json()["error"]["fallback_used"] is False
        assert len(calls) == 1

    def test_manual_model_explicit_true_404_no_fallback(self, client):
        """manual model, allow_external_fallback=true → 404 NO fallback."""
        _set_live()
        pass  # OpenRouter retired (#1933 S2): platform adapter is patched directly
        from app.pilot.errors import UpstreamClientError
        original = plat.call_platform_chat_completions
        calls = []

        async def fake(*, model_id, upstream_model, provider, platform_provider_id, messages, temperature=0.2, max_tokens=300, transport=None):
            calls.append(model_id)
            raise UpstreamClientError(404)

        plat.call_platform_chat_completions = fake
        try:
            resp = client.post(
                chat_surface(),
                json={
                    "model": KILO_MODEL,
                    "messages": [{"role": "user", "content": "hi"}],
                },
            )
        finally:
            plat.call_platform_chat_completions = original

        assert resp.status_code == 502
        assert resp.json()["error"]["code"] == "upstream_client_error"
        assert resp.json()["error"]["fallback_used"] is False
        assert len(calls) == 1

    def test_manual_model_explicit_true_malformed_without_roster_stops(self, client):
        """Malformed is recoverable, but no eligible roster still means one attempt."""
        _set_live()
        pass  # OpenRouter retired (#1933 S2): platform adapter is patched directly
        from app.pilot.errors import MalformedUpstreamResponse
        original = plat.call_platform_chat_completions
        calls = []

        async def fake(*, model_id, upstream_model, provider, platform_provider_id, messages, temperature=0.2, max_tokens=300, transport=None):
            calls.append(model_id)
            raise MalformedUpstreamResponse()

        plat.call_platform_chat_completions = fake
        try:
            resp = client.post(
                chat_surface(),
                json={
                    "model": KILO_MODEL,
                    "messages": [{"role": "user", "content": "hi"}],
                },
            )
        finally:
            plat.call_platform_chat_completions = original

        assert resp.status_code == 502
        assert resp.json()["error"]["code"] == "malformed_upstream_response"
        assert resp.json()["error"]["fallback_used"] is False
        assert len(calls) == 1

    def test_manual_model_explicit_true_unknown_error_no_fallback(self, client):
        """manual model, allow_external_fallback=true → unknown error NO fallback."""
        _set_live()
        pass  # OpenRouter retired (#1933 S2): platform adapter is patched directly
        original = plat.call_platform_chat_completions
        calls = []

        async def fake(*, model_id, upstream_model, provider, platform_provider_id, messages, temperature=0.2, max_tokens=300, transport=None):
            calls.append(model_id)
            raise ValueError("unexpected internal failure")

        plat.call_platform_chat_completions = fake
        try:
            resp = client.post(
                chat_surface(),
                json={
                    "model": KILO_MODEL,
                    "messages": [{"role": "user", "content": "hi"}],
                },
            )
        finally:
            plat.call_platform_chat_completions = original

        assert resp.status_code == 500
        assert resp.json()["error"]["code"] == "internal_error"
        assert resp.json()["error"]["fallback_used"] is False
        assert len(calls) == 1


# ============================================================================
# Issue 3: Actual candidate-specific selected_route_id
# ============================================================================


class TestActualRouteId:
    """selected_route_id must be the actual candidate's route ID, never a random ID."""

    def test_resolve_route_id_is_platform_prefixed(self, client):
        """Resolve endpoint must return platform:<model_id> route IDs."""
        resp = client.post(
            "/api/pilot/router/resolve",
            json={"model": _catalog_route_id(), "messages": [{"role": "user", "content": "hi"}]},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["selected_route_id"].startswith("platform:")
        assert data["selected_route_id"] == f"platform:{data['selected_model']}"

    def test_manual_resolve_route_id(self, client):
        resp = client.post(
            "/api/pilot/router/resolve",
            json={"model": _catalog_route_id(), "messages": [{"role": "user", "content": "hi"}]},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["selected_route_id"] == f"platform:{_catalog_route_id()}"

    def test_primary_success_route_id(self, client):
        """Primary candidate success: selected_route_id = primary candidate route_id."""
        _set_live()
        pass  # OpenRouter retired (#1933 S2): platform adapter is patched directly
        original = plat.call_platform_chat_completions

        async def fake(*, model_id, upstream_model, provider, platform_provider_id, messages, temperature=0.2, max_tokens=300, transport=None):
            return {
                "id": "cmpl-pk", "object": "chat.completion",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "OK"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 10, "total_tokens": 15},
                "_live": True,
                "_requested_upstream_model": upstream_model,
                "_actual_response_model": upstream_model,
            }

        plat.call_platform_chat_completions = fake
        try:
            resp = client.post(
                chat_surface(),
                json={"model": _catalog_route_id(), "messages": [{"role": "user", "content": "hi"}]},
            )
        finally:
            plat.call_platform_chat_completions = original

        assert resp.status_code == 200
        biz14 = resp.json()["business14"]
        assert biz14["selected_route_id"] == f"platform:{biz14['selected_model']}"
        assert not biz14["fallback_used"]

    @requires_owner_document
    def test_fallback_success_route_id_differs_from_primary(self, client, monkeypatch):
        """Fallback success: selected_route_id = actual fallback success candidate route_id.

        The surviving multi-candidate walk is the owner-pinned free-tier roster.
        """
        from app.pilot.tier_fallback import effective_tier_default
        from app.pilot import router_core
        _set_live()
        rcfg.provider_mode = "live"
        monkeypatch.setenv(credential_binding_slot(3), "sk-free-route-0123456789abcdef")
        monkeypatch.setattr(router_core, "_credential_status_for",
                            lambda cm: (True, "present", "platform_secret", cm.platform_provider_id))
        monkeypatch.setattr(router_core, "_platform_secret_present", lambda cm: True)
        from app.pilot.errors import UpstreamRateLimited
        original = plat.call_platform_chat_completions
        calls = []

        async def fake(*, model_id, upstream_model, provider, platform_provider_id, messages, temperature=0.2, max_tokens=300, transport=None):
            calls.append({"model_id": model_id, "upstream_model": upstream_model, "provider": provider})
            if len(calls) == 1:
                raise UpstreamRateLimited()
            return {
                "id": "cmpl-fb", "object": "chat.completion",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "OK"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 10, "total_tokens": 15},
                "_live": True,
                "_requested_upstream_model": upstream_model,
                "_actual_response_model": upstream_model,
            }

        plat.call_platform_chat_completions = fake
        try:
            resp = client.post(
                chat_surface(),
                json={
                    "model": effective_tier_default(),
                    "messages": [{"role": "user", "content": "hi"}],
                    "business14": {"product_tier": "free"},
                },
            )
        finally:
            plat.call_platform_chat_completions = original

        assert resp.status_code == 200
        biz14 = resp.json()["business14"]
        primary_route_id = f"platform:{calls[0]['model_id']}"
        fallback_route_id = f"platform:{calls[1]['model_id']}"
        assert biz14["selected_route_id"] == fallback_route_id
        assert biz14["selected_route_id"] != primary_route_id
        assert biz14["selected_model"] == calls[1]["model_id"]
        assert biz14["selected_provider"] == calls[1]["provider"]
        assert biz14["selected_upstream_model"] == calls[1]["upstream_model"]
        assert biz14["attempt_evidence"][1]["route_id"] == fallback_route_id

    def test_route_id_no_api_key_or_url(self, client):
        """selected_route_id must not contain API keys or user-supplied URLs."""
        _set_live()
        secret = "sk-or-v1-super-secret-key-12345"
        pass  # OpenRouter retired (#1933 S2): platform adapter is patched directly
        original = plat.call_platform_chat_completions

        async def fake(*, model_id, upstream_model, provider, platform_provider_id, messages, temperature=0.2, max_tokens=300, transport=None):
            assert secret not in model_id
            assert secret not in upstream_model
            return {
                "id": "cmpl-test", "object": "chat.completion",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "OK"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 10, "total_tokens": 15},
                "_live": True,
                "_requested_upstream_model": upstream_model,
                "_actual_response_model": upstream_model,
            }

        plat.call_platform_chat_completions = fake
        try:
            resp = client.post(
                chat_surface(),
                json={"model": _catalog_route_id(), "messages": [{"role": "user", "content": "hi"}]},
            )
        finally:
            plat.call_platform_chat_completions = original

        assert resp.status_code == 200
        biz14 = resp.json()["business14"]
        route_id = biz14["selected_route_id"]
        assert secret not in route_id
        assert "http" not in route_id
        assert "@" not in route_id
        assert route_id.startswith("platform:")


# ============================================================================
# Keyless live smoke evidence (zero chat API calls without a key)
# ============================================================================


class TestKeylessLiveSmoke:
    def test_openrouter_module_retired(self):
        """OpenRouter call path and live smoke are retired (#1933 S2-b)."""
        import importlib.util
        assert importlib.util.find_spec("app.pilot.openrouter") is None
        assert importlib.util.find_spec("app.pilot.smoke_live") is None

    def test_keyless_platform_live_allowed_without_key(self, monkeypatch):
        """Keyless Kilo route stays callable in live mode with zero secret."""
        import asyncio
        monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
        monkeypatch.setenv("B14_PROVIDER_MODE", "live")
        rcfg.provider_mode = "live"
        rcfg.api_key = ""

        async def handler(request):
            assert request.headers.get("authorization") is None
            return httpx.Response(200, json=_ok_upstream_json(KILO_UPSTREAM))

        async def _run():
            return await plat.call_platform_chat_completions(
                messages=[{"role": "user", "content": "hi"}],
                temperature=0.2,
                max_tokens=16,
                model_id=KILO_MODEL,
                upstream_model=KILO_UPSTREAM,
                provider=KILO_PROVIDER,
                platform_provider_id=KILO_PLATFORM_PROVIDER_ID,
                transport=httpx.MockTransport(handler),
            )

        result = asyncio.run(_run())
        assert result["_live"] is True
        assert result["_requested_upstream_model"] == KILO_UPSTREAM

"""Registration-to-execution integration against synthetic files and HTTP only."""
from __future__ import annotations

import json
import os
import socket
import time
from pathlib import Path

import httpx
import pytest
from starlette.testclient import TestClient

from app.factory import create_app
from app.local_runtime import LocalRequestScopeMiddleware
from app.pilot import catalog, model_registry_file as registry, platform, platform_secrets, provider_register
from app.pilot.b14_runtime_config import runtime_config
from app.pilot.service_proof import PROOF_HEADER, PROOF_TIME_HEADER, compute_service_proof
from app.pilot.tier_fallback import effective_tier_fallback, selectable_tier_fallback
from _pilot_lane_paths import by_tail, chat_surface

PROOF = "synthetic-proof-0123456789-abcdef"
KEY = "synthetic-credential-1a2b3c4d"
NEW_ID = "synthetic-new/new-model"
REGISTER = "/api/pilot/v1/admin/model-ops/provider-register"
RETIRE = "/api/pilot/v1/admin/model-ops/model-retire"


def signed_post(client, path, body):
    raw = json.dumps(body).encode("utf-8")
    stamp = str(int(time.time()))
    return client.post(path, content=raw, headers={
        "content-type": "application/json",
        PROOF_HEADER: compute_service_proof(PROOF, stamp, raw),
        PROOF_TIME_HEADER: stamp,
    })


@pytest.fixture
def synthetic(tmp_path, monkeypatch):
    # No registry lookup until every registry path points inside tmp_path.
    document = json.loads((Path(__file__).parent / "fixtures" / "models_private_fixture.json").read_text(encoding="utf-8"))
    rows = document["models"]
    primary, first, second = (rows[i]["id"] for i in (0, 1, 4))
    for tier in document["tiers"].values():
        tier.update(primary=primary, fallback=[first, second])
    assert NEW_ID not in {row["id"] for row in rows}
    base = tmp_path / "synthetic.json"
    base.write_text(json.dumps(document), encoding="utf-8")
    base.chmod(0o600)
    secret_dir = tmp_path / "secrets"
    secret_dir.mkdir()
    for name in list(os.environ):
        if name.startswith("PADIEM_B14_CREDENTIAL_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("PADIEM_MODELS_REGISTRY", str(base))
    monkeypatch.delenv("PADIEM_MODELS_REGISTRY_OVERRIDE", raising=False)
    monkeypatch.setenv("B14_REGISTRY_PATH", str(base))
    monkeypatch.setenv("B14_REGISTRY_OVERLAY_PATH", str(tmp_path / "overlay.json"))
    monkeypatch.setenv("B14_SECRET_DIR", str(secret_dir))
    monkeypatch.delenv("B14_CREDENTIAL_ENV_FILE", raising=False)
    monkeypatch.delenv("B14_CALL_LEDGER_PATH", raising=False)
    monkeypatch.setenv("PADIEM_B14_SERVICE_PROOF_SECRET", PROOF)
    monkeypatch.setenv("B14_PROVIDER_MODE", "live")
    monkeypatch.setattr(runtime_config, "provider_mode", "live")
    # If any code escapes the mock transports it cannot use the network.
    original_connect = socket.socket.connect
    def no_connect(sock, address):
        # Windows asyncio implements its own socketpair using loopback TCP.
        if isinstance(address, tuple) and address[0] == "127.0.0.1":
            return original_connect(sock, address)
        raise AssertionError("unexpected network connection")
    monkeypatch.setattr(socket.socket, "connect", no_connect)
    def no_dns(*args, **kwargs):
        raise AssertionError("unexpected DNS lookup")
    monkeypatch.setattr(socket, "getaddrinfo", no_dns)
    saved_snapshot = registry._PRIVATE_SNAPSHOT
    saved_models, saved_by_id = list(catalog.CATALOG_MODELS), dict(catalog.CATALOG_BY_ID)
    saved_providers = dict(platform_secrets._PLATFORM_PROVIDERS)
    saved_selection = dict(registry.CONVERSATION_MODEL_SELECTION)
    try:
        registry._PRIVATE_SNAPSHOT = None
        registry.install_models()
        assert registry.private_registry_snapshot() is not None
        for provider in document["providers"].values():
            (secret_dir / provider["credential_binding"]).write_text("synthetic-existing-credential", encoding="utf-8")
            (secret_dir / provider["credential_binding"]).chmod(0o600)
        yield {"base": base, "secret_dir": secret_dir, "primary": primary,
               "ids": [primary, first, second],
               "upstreams": {row["id"]: row["upstream_model"] for row in rows}}
    finally:
        registry._PRIVATE_SNAPSHOT = saved_snapshot
        catalog.CATALOG_MODELS[:] = saved_models
        catalog.CATALOG_BY_ID.clear()
        catalog.CATALOG_BY_ID.update(saved_by_id)
        platform_secrets._PLATFORM_PROVIDERS.clear()
        platform_secrets._PLATFORM_PROVIDERS.update(saved_providers)
        registry.CONVERSATION_MODEL_SELECTION.clear()
        registry.CONVERSATION_MODEL_SELECTION.update(saved_selection)


def test_registered_overlay_model_serves_then_retirement_removes_it(synthetic, monkeypatch):
    r = synthetic
    original = r["base"].read_bytes()
    probes, attempts = [], []

    def probe(request):
        probes.append((request.method, request.url.path, request.headers.get("authorization")))
        return httpx.Response(200, json={"object": "list", "data": [{"id": "new-model"}]})

    def upstream(request):
        model = json.loads(request.content)["model"]
        attempts.append((request.url.host, model, request.headers.get("authorization")))
        if model != "new-model":
            return httpx.Response(404, json={"error": {"message": "synthetic unavailable"}})
        assert request.headers.get("authorization") == "Bearer " + KEY
        if json.loads(request.content).get("stream"):
            frame = {"id": "synthetic", "model": model, "choices": [
                {"index": 0, "delta": {"content": "OVERLAY_OK"}, "finish_reason": None}]}
            done = {"id": "synthetic", "model": model, "choices": [
                {"index": 0, "delta": {}, "finish_reason": "stop"}]}
            wire = f"data: {json.dumps(frame)}\n\ndata: {json.dumps(done)}\n\ndata: [DONE]\n\n"
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=wire.encode())
        return httpx.Response(200, json={"id": "synthetic", "object": "chat.completion", "model": model,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "OVERLAY_OK"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}})

    transport = httpx.MockTransport(upstream)
    monkeypatch.setattr(provider_register, "_TRANSPORT", httpx.MockTransport(probe))
    # Completed routing does not expose a transport hook; retain the real adapter
    # and inject only its HTTP transport at the boundary.
    real_completed = platform.call_platform_chat_completions
    async def completed_with_transport(**kwargs):
        return await real_completed(**kwargs, transport=transport)
    monkeypatch.setattr(platform, "call_platform_chat_completions", completed_with_transport)
    app = create_app()
    app.add_middleware(LocalRequestScopeMiddleware)
    app.state.stream_transport = transport
    with TestClient(app) as client:
        before_selection = selectable_tier_fallback()
        response = signed_post(client, REGISTER, {
            "provider": {"provider_id": "synthetic-new", "base_origin": "https://synthetic-new.example.net/v1"},
            "api_key": KEY, "fallback": {"tiers": ["free"], "upstream_model": "new-model"},
        })
        assert response.status_code == 200, response.text
        assert response.json()["registered"] is True
        assert response.json()["fallback"]["model_id"] == NEW_ID
        assert probes == [("GET", "/v1/models", "Bearer " + KEY)]
        slot = response.json()["slot"]
        assert (r["secret_dir"] / slot).read_text(encoding="utf-8").strip() == KEY
        assert registry.read_overlay()["tier_fallback_append"]["free"] == [NEW_ID]
        assert r["base"].read_bytes() == original
        assert effective_tier_fallback()["free"] == tuple(r["ids"][1:]) + (NEW_ID,)
        assert selectable_tier_fallback() == before_selection
        assert catalog.get_catalog_by_id(NEW_ID) is not None

        body = {"model": r["primary"], "messages": [{"role": "user", "content": "hello"}],
                "business14": {"product_tier": "free"}}
        response = signed_post(client, chat_surface(), body)
        expected = [r["upstreams"][model_id] for model_id in r["ids"]] + ["new-model"]
        assert response.status_code == 200, response.text
        assert [item[1] for item in attempts] == expected
        assert response.json()["business14"]["selected_model"] == NEW_ID
        assert response.json()["business14"]["attempt_count"] == 4
        assert response.json()["choices"][0]["message"]["content"] == "OVERLAY_OK"

        # Reload from the synthetic base and persisted overlay, not process state.
        registry._PRIVATE_SNAPSHOT = None
        registry.install_models()
        attempts.clear()
        response = signed_post(client, by_tail(("completions", "stream-preview")), {**body, "stream": True})
        assert [item[1] for item in attempts] == expected
        assert response.status_code == 200, response.text
        assert "OVERLAY_OK" in response.text and "data: [DONE]" in response.text

        # Disabling the provider keeps the stored ranking but blocks dispatch.
        provider = {"provider_id": "synthetic-new", **registry.read_registry()["providers"]["synthetic-new"]}
        provider["enabled"] = False
        disabled = signed_post(client, "/api/pilot/v1/admin/model-ops/provider-apply", {"provider": provider})
        assert disabled.status_code == 200, disabled.text
        assert NEW_ID in registry.read_overlay()["tier_fallback_append"]["free"]
        registry._PRIVATE_SNAPSHOT = None
        registry.install_models()
        attempts.clear()
        response = signed_post(client, chat_surface(), body)
        assert [item[1] for item in attempts] == expected[:-1]
        assert response.status_code == 502, response.text
        assert response.json()["error"]["attempt_count"] == 3

        # Re-enable and observe the candidate again, so the retirement check is
        # independent of the disabled-provider guard.
        provider["enabled"] = True
        enabled = signed_post(client, "/api/pilot/v1/admin/model-ops/provider-apply", {"provider": provider})
        assert enabled.status_code == 200, enabled.text
        registry._PRIVATE_SNAPSHOT = None
        registry.install_models()
        attempts.clear()
        response = signed_post(client, chat_surface(), body)
        assert response.status_code == 200, response.text
        assert [item[1] for item in attempts] == expected
        assert response.json()["business14"]["selected_model"] == NEW_ID

        retired = signed_post(client, RETIRE, {"model_id": NEW_ID})
        assert retired.status_code == 200, retired.text
        assert retired.json()["retired"] is True
        assert NEW_ID not in registry.read_overlay()["tier_fallback_append"]["free"]
        registry._PRIVATE_SNAPSHOT = None
        registry.install_models()
        attempts.clear()
        response = signed_post(client, chat_surface(), body)
        assert [item[1] for item in attempts] == expected[:-1]
        assert response.status_code == 502
        assert response.json()["error"]["attempt_count"] == 3
        assert r["base"].read_bytes() == original

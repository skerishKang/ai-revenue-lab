"""Synthetic registry and fake-provider coverage for owner-ranked fallback."""
from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from starlette.testclient import TestClient

from app.factory import create_app
from app.pilot import model_registry_file, platform, router_core
from app.pilot.b14_runtime_config import runtime_config
from app.pilot.errors import UpstreamClientError
from app.pilot import tier_fallback
from app.pilot.tier_fallback import effective_tier_fallback
from _pilot_lane_paths import by_tail, chat_surface
from _registry_values import process_catalog_restored


@pytest.fixture
def synthetic_registry(tmp_path, monkeypatch):
    fixture = Path(__file__).parent / "fixtures" / "models_private_fixture.json"
    document = json.loads(fixture.read_text(encoding="utf-8"))
    models = document["models"]
    ids = [row["id"] for row in models]
    primary, first, second, appended, disabled = ids[0], ids[1], ids[4], ids[7], ids[11]
    models[11]["enabled"] = False
    for tier in document["tiers"].values():
        tier.update(primary=primary, fallback=[first, second])
    base = tmp_path / "registry.json"
    overlay = tmp_path / "owner.json"
    base.write_text(json.dumps(document), encoding="utf-8")
    base.chmod(0o600)
    with process_catalog_restored():
        with monkeypatch.context() as m:
            m.setenv("PADIEM_MODELS_REGISTRY", str(base))
            m.delenv("PADIEM_MODELS_REGISTRY_OVERRIDE", raising=False)
            m.setenv("B14_REGISTRY_OVERLAY_PATH", str(overlay))
            m.setattr(model_registry_file, "_PRIVATE_SNAPSHOT", None)
            model_registry_file.install_models()
            assert model_registry_file.private_registry_snapshot() is not None
            yield {"primary": primary, "first": first, "second": second,
                   "appended": appended, "disabled": disabled, "overlay": overlay,
                   "upstreams": {row["id"]: row["upstream_model"] for row in models},
                   "bindings": [row["credential_binding"] for row in document["providers"].values()]}


def test_gateway_retries_in_order_through_owner_append(synthetic_registry, monkeypatch):
    r = synthetic_registry
    r["overlay"].write_text(json.dumps({"tier_fallback_append": {
        "free": [r["primary"], r["first"], r["disabled"], r["appended"], r["appended"]]
    }}), encoding="utf-8")
    monkeypatch.setattr(runtime_config, "provider_mode", "live")
    monkeypatch.setattr(router_core, "_credential_status_for", lambda cm: (True, "present", "platform_secret", cm.platform_provider_id))
    monkeypatch.setattr(router_core, "_platform_secret_present", lambda cm: True)
    calls = []

    async def fake_provider(*, model_id, upstream_model, **kwargs):
        calls.append(model_id)
        if model_id != r["appended"]:
            raise UpstreamClientError(404)
        return {"id": "synthetic", "object": "chat.completion", "model": upstream_model,
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "OK"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                "_live": True, "_requested_upstream_model": upstream_model,
                "_actual_response_model": upstream_model}

    monkeypatch.setattr(platform, "call_platform_chat_completions", fake_provider)
    with TestClient(create_app()) as client:
        response = client.post(chat_surface(), json={"model": r["primary"],
            "messages": [{"role": "user", "content": "hi"}], "business14": {"product_tier": "free"}})
    assert calls == [r["primary"], r["first"], r["second"], r["appended"]]
    assert response.status_code == 200, response.text
    assert response.json()["business14"]["selected_model"] == r["appended"]
    assert response.json()["business14"]["attempt_count"] == 4


def test_stream_gateway_retries_through_append_with_fake_transport(synthetic_registry, monkeypatch):
    r = synthetic_registry
    r["overlay"].write_text(json.dumps({"tier_fallback_append": {
        "free": [r["disabled"], r["appended"]]
    }}), encoding="utf-8")
    monkeypatch.setattr(runtime_config, "provider_mode", "live")
    monkeypatch.setenv("B14_PROVIDER_MODE", "live")
    for binding in r["bindings"]:
        monkeypatch.setenv(binding, "synthetic-test-value-not-a-credential")
    calls = []

    def respond(request):
        model = json.loads(request.content)["model"]
        calls.append(model)
        if model != r["upstreams"][r["appended"]]:
            return httpx.Response(404, json={"error": {"message": "unavailable"}})
        frame = {"id": "synthetic", "model": model, "choices": [
            {"index": 0, "delta": {"content": "OK"}, "finish_reason": None}]}
        done = {"id": "synthetic", "model": model, "choices": [
            {"index": 0, "delta": {}, "finish_reason": "stop"}]}
        wire = f"data: {json.dumps(frame)}\n\ndata: {json.dumps(done)}\n\ndata: [DONE]\n\n"
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=wire.encode())

    app = create_app()
    app.state.stream_transport = httpx.MockTransport(respond)
    with TestClient(app) as client:
        response = client.post(by_tail(("completions", "stream-preview")), json={
            "model": r["primary"], "messages": [{"role": "user", "content": "hi"}],
            "stream": True, "business14": {"product_tier": "free"}})
    assert calls == [r["upstreams"][r[key]] for key in ("primary", "first", "second", "appended")]
    assert response.status_code == 200, response.text
    frames = [json.loads(line[6:]) for line in response.text.splitlines()
              if line.startswith("data: ") and line != "data: [DONE]"]
    assert any(choice.get("delta", {}).get("content") == "OK"
               for frame in frames for choice in frame.get("choices", []))
    assert "data: [DONE]" in response.text


def test_gateway_without_overlay_stops_after_existing_chain(synthetic_registry, monkeypatch):
    r = synthetic_registry
    monkeypatch.setattr(runtime_config, "provider_mode", "live")
    monkeypatch.setattr(router_core, "_credential_status_for", lambda cm: (True, "present", "platform_secret", cm.platform_provider_id))
    monkeypatch.setattr(router_core, "_platform_secret_present", lambda cm: True)
    calls = []

    async def fake_provider(*, model_id, **kwargs):
        calls.append(model_id)
        raise UpstreamClientError(404)

    monkeypatch.setattr(platform, "call_platform_chat_completions", fake_provider)
    with TestClient(create_app()) as client:
        response = client.post(chat_surface(), json={"model": r["primary"],
            "messages": [{"role": "user", "content": "hi"}], "business14": {"product_tier": "free"}})
    assert calls == [r["primary"], r["first"], r["second"]]
    assert response.status_code == 502
    assert response.json()["error"]["attempt_count"] == 3


def test_no_registry_never_creates_rosters_from_overlay(synthetic_registry, monkeypatch):
    r = synthetic_registry
    r["overlay"].write_text(json.dumps({"tier_fallback_append": {"free": [r["appended"]]}}), encoding="utf-8")
    monkeypatch.setattr(model_registry_file, "private_registry_enabled", lambda: False)
    assert effective_tier_fallback() == {}
    assert tier_fallback.selectable_tier_fallback() == {}


def test_no_overlay_keeps_all_original_rosters(synthetic_registry):
    r = synthetic_registry
    rosters = effective_tier_fallback()
    assert rosters["free"] == (r["first"], r["second"])
    for grade in ("plus", "pro", "max", "admin"):
        assert rosters[grade] == (r["primary"], r["first"], r["second"])
    assert rosters == tier_fallback.selectable_tier_fallback()


def test_append_deduplicates_primary_base_and_repeated_additions(synthetic_registry):
    r = synthetic_registry
    values = [r["first"], r["primary"], r["appended"], r["second"], r["appended"], r["disabled"]]
    r["overlay"].write_text(json.dumps({"tier_fallback_append": {"free": values, "plus": values}}), encoding="utf-8")
    rosters = effective_tier_fallback()
    assert rosters["free"] == (r["first"], r["second"], r["appended"], r["disabled"])
    assert rosters["plus"] == (r["primary"], r["first"], r["second"], r["appended"], r["disabled"])
    assert rosters["pro"] == (r["primary"], r["first"], r["second"])


def test_selectable_roster_excludes_append_but_preserves_base(synthetic_registry):
    r = synthetic_registry
    r["overlay"].write_text(json.dumps({"tier_fallback_append": {
        "free": [r["appended"]], "plus": [r["appended"]]
    }}), encoding="utf-8")
    selectable = tier_fallback.selectable_tier_fallback()
    assert selectable["free"] == (r["first"], r["second"])
    assert selectable["plus"] == (r["primary"], r["first"], r["second"])
    assert effective_tier_fallback()["free"] == (*selectable["free"], r["appended"])
    assert effective_tier_fallback()["plus"] == (*selectable["plus"], r["appended"])

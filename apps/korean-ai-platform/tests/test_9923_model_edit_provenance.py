"""Fallback-only provenance survives real admin edits on synthetic files."""
import json
import socket
import time
from pathlib import Path

import pytest
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from app.pilot import catalog, conversation_policy, gateway, model_admin_ops as ops, model_registry_file as registry, platform_secrets
from app.pilot.errors import PilotError
from padiem_ai_core.conversation_bounds import ConversationTurnOptions
from app.pilot.service_proof import PROOF_HEADER, PROOF_TIME_HEADER, compute_service_proof
from app.pilot.tier_fallback import fallback_only_model_ids, selectable_tier_fallback

PROOF = "synthetic-edit-proof-0123456789abcdef"


@pytest.fixture
def synthetic(tmp_path, monkeypatch):
    base = tmp_path / "synthetic.json"
    fixture = Path(__file__).parent / "fixtures" / "models_private_fixture.json"
    document = json.loads(fixture.read_text(encoding="utf-8"))
    base.write_text(json.dumps(document), encoding="utf-8")
    base.chmod(0o600)
    monkeypatch.setenv("PADIEM_MODELS_REGISTRY", str(base))
    monkeypatch.delenv("PADIEM_MODELS_REGISTRY_OVERRIDE", raising=False)
    monkeypatch.setenv("B14_REGISTRY_PATH", str(base))
    monkeypatch.setenv("B14_REGISTRY_OVERLAY_PATH", str(tmp_path / "overlay.json"))
    monkeypatch.setenv("PADIEM_B14_SERVICE_PROOF_SECRET", PROOF)
    original_connect = socket.socket.connect

    def no_connect(sock, address):
        # Windows asyncio uses loopback for its socketpair.
        if isinstance(address, tuple) and address[0] == "127.0.0.1":
            return original_connect(sock, address)
        raise AssertionError("unexpected network connection")

    def no_dns(*args, **kwargs):
        raise AssertionError("unexpected DNS lookup")

    monkeypatch.setattr(socket.socket, "connect", no_connect)
    monkeypatch.setattr(socket, "getaddrinfo", no_dns)
    saved_snapshot = registry._PRIVATE_SNAPSHOT
    saved_models, saved_by_id = list(catalog.CATALOG_MODELS), dict(catalog.CATALOG_BY_ID)
    saved_providers = dict(platform_secrets._PLATFORM_PROVIDERS)
    saved_selection = dict(registry.CONVERSATION_MODEL_SELECTION)
    try:
        registry._PRIVATE_SNAPSHOT = None
        registry.install_models()
        provider_id = next(iter(document["providers"]))
        row = {
            "id": provider_id + "/synthetic-fallback-edit", "provider_id": provider_id,
            "upstream_model": "synthetic-fallback-edit", "display_name": "Fallback",
            "provider_name": "Synthetic", "capabilities": ["chat"], "context_window": 8192,
            "input_price_usd_per_1m": 0, "output_price_usd_per_1m": 0,
            "source": "https://example.invalid/pricing", "source_checked_at": "2026-01-01",
            "enabled": True, "default_candidate": False,
        }
        registry.write_overlay({"models": [row]}, fallback_append={"pro": [row["id"]]})
        registry.install_models()
        yield row
    finally:
        registry._PRIVATE_SNAPSHOT = saved_snapshot
        catalog.CATALOG_MODELS[:] = saved_models
        catalog.CATALOG_BY_ID.clear()
        catalog.CATALOG_BY_ID.update(saved_by_id)
        platform_secrets._PLATFORM_PROVIDERS.clear()
        platform_secrets._PLATFORM_PROVIDERS.update(saved_providers)
        registry.CONVERSATION_MODEL_SELECTION.clear()
        registry.CONVERSATION_MODEL_SELECTION.update(saved_selection)
        ops._RECEIPTS.clear()


def post(client, path, payload):
    raw = json.dumps(payload).encode("utf-8")
    stamp = str(int(time.time()))
    return client.post(path, content=raw, headers={
        "content-type": "application/json", PROOF_HEADER: compute_service_proof(PROOF, stamp, raw),
        PROOF_TIME_HEADER: stamp,
    })


def test_full_model_edit_and_lifecycle_preserve_fallback_only_provenance(synthetic, monkeypatch):
    model_id = synthetic["id"]
    before_selection = selectable_tier_fallback()
    assert model_id in fallback_only_model_ids()

    async def successful_probe(model, provider):
        return {"status": "PASS"}

    monkeypatch.setattr(ops, "_probe", successful_probe)
    app = Starlette(routes=[
        Route(ops.PROBE_PATH, ops.model_ops_probe, methods=["POST"]),
        Route(ops.MODEL_APPLY_PATH, ops.model_ops_model_apply, methods=["POST"]),
        Route(ops.MODEL_RETIRE_PATH, ops.model_ops_model_retire, methods=["POST"]),
    ])
    full_edit = {key: value for key, value in synthetic.items() if key != "default_candidate"}
    full_edit["display_name"] = "Edited fallback"

    def assert_provenance():
        row = next(row for row in registry.read_registry()["models"] if row["id"] == model_id)
        assert row["default_candidate"] is False
        assert "visible_tiers" not in row
        assert model_id in fallback_only_model_ids()
        assert selectable_tier_fallback() == before_selection
        if row["enabled"]:
            route = next(route for route in gateway._registered_route_dicts() if route["id"] == model_id)
            assert route["fallback_only"] is True
            monkeypatch.setitem(registry.CONVERSATION_MODEL_SELECTION, "pro", True)
            turn = ConversationTurnOptions("pro", False, 1, model_override=True)
            with pytest.raises(PilotError) as exc:
                conversation_policy.turn_depth(model_id, turn, selected_model=model_id)
            assert exc.value.code == "conversation_options_changed"

    with TestClient(app) as client:
        probe = post(client, ops.PROBE_PATH, {"model": full_edit})
        assert probe.status_code == 200, probe.text
        edit = post(client, ops.MODEL_APPLY_PATH, {"model": full_edit, "probe_id": probe.json()["probe_id"]})
        assert edit.status_code == 200, edit.text
        assert_provenance()
        assert next(row for row in registry.read_registry()["models"] if row["id"] == model_id)["display_name"] == "Edited fallback"

        for enabled in (False, True):
            toggle = post(client, ops.MODEL_APPLY_PATH, {"model_id": model_id, "enabled": enabled})
            assert toggle.status_code == 200, toggle.text
            assert_provenance()

        retired = post(client, ops.MODEL_RETIRE_PATH, {"model_id": model_id, "retire": True})
        assert retired.status_code == 200, retired.text
        assert model_id not in registry.read_overlay()["tier_fallback_append"]["pro"]
        assert next(row for row in registry.read_overlay()["models"] if row["id"] == model_id)["default_candidate"] is False
        restored = post(client, ops.MODEL_RETIRE_PATH, {"model_id": model_id, "retire": False})
        assert restored.status_code == 200, restored.text
        assert_provenance()
        assert model_id not in registry.read_overlay()["tier_fallback_append"]["pro"]


@pytest.mark.parametrize("restore_first", [False, True])
def test_compact_edit_cannot_make_fallback_only_model_visible(synthetic, restore_first):
    model_id = synthetic["id"]
    app = Starlette(routes=[
        Route(ops.MODEL_APPLY_PATH, ops.model_ops_model_apply, methods=["POST"]),
        Route(ops.MODEL_RETIRE_PATH, ops.model_ops_model_retire, methods=["POST"]),
    ])
    with TestClient(app) as client:
        if restore_first:
            for retire in (True, False):
                response = post(client, ops.MODEL_RETIRE_PATH, {"model_id": model_id, "retire": retire})
                assert response.status_code == 200, response.text
        before = registry.read_registry()
        response = post(client, ops.MODEL_APPLY_PATH, {"model": {
            "id": model_id, "provider_id": synthetic["provider_id"],
            "upstream_model": synthetic["upstream_model"], "display_name": "Edited fallback",
            "visible_tiers": ["pro"], "default_candidate": False, "enabled": True,
        }})
    assert response.status_code in (400, 409), response.text
    assert registry.read_registry() == before
    assert model_id in fallback_only_model_ids()

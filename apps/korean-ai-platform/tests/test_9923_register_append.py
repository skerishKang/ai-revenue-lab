"""Synthetic provider registration exercises the fallback append boundary."""
from copy import deepcopy

import pytest

from app.pilot import model_admin_ops as ops
from test_9346_provider_register import (
    KEY, REGISTER, _body, _stored_slots, post, register, registry, secret_dir,
)


class RecordingRegistry:
    def __init__(self, registry):
        self.overlay_path = registry.overlay_path
        self.document = deepcopy(registry.read_registry())
        self.fallbacks = {
            "free": ["existing/free"], "plus": ["existing/plus"],
            "pro": ["existing/pro", "existing/pro-second"], "max": ["existing/max"],
        }

    def read_registry(self):
        return deepcopy(self.document)

    def write_overlay(self, update, *, fallback_append=None):
        self.document["providers"].update(deepcopy(update["providers"]))
        self.document["models"].extend(deepcopy(update.get("models", [])))
        for tier, ids in (fallback_append or {}).items():
            for model_id in ids:
                if model_id not in self.fallbacks[tier]:
                    self.fallbacks[tier].append(model_id)
        return self.read_registry()


def test_snapshot_model_collision_rejected_before_probe_or_key_write(register, registry, secret_dir):
    from app.pilot.model_registry_file import read_overlay, read_registry

    client, upstream, installed = register
    before = deepcopy(read_registry())
    private_before = registry.read_bytes()
    response = post(client, REGISTER, _body(provider_id="example-a", fallback={
        "tiers": ["pro"], "upstream_model": "m1",
    }))
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "model_already_registered"
    assert upstream.requests == [] and _stored_slots(secret_dir) == []
    assert read_registry() == before and read_overlay() == {}
    assert registry.read_bytes() == private_before and installed == []


def test_snapshot_collision_is_rejected_even_if_overlay_shadows_it(register, secret_dir):
    from app.pilot.model_registry_file import read_overlay, read_registry, write_overlay

    client, upstream, _installed = register
    base_row = next(row for row in read_registry()["models"] if row["id"] == "example-a/m1")
    shadow = {**base_row, "default_candidate": False}
    shadow.pop("visible_tiers", None)
    write_overlay({"models": [shadow]}, fallback_append={"pro": ["example-a/m1"]})
    before = deepcopy(read_overlay())
    response = post(client, REGISTER, _body(provider_id="example-a", fallback={
        "tiers": ["max"], "upstream_model": "m1",
    }))
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "model_already_registered"
    assert read_overlay() == before and _stored_slots(secret_dir) == []
    assert upstream.requests == []


def test_registration_appends_selected_fallbacks_last(register, registry, monkeypatch):
    client, _upstream, installed = register
    fake = RecordingRegistry(ops._registry())
    monkeypatch.setattr(ops, "_registry", lambda: fake)
    before = deepcopy(fake.fallbacks)
    private_before = registry.read_bytes()

    response = post(client, REGISTER, _body(fallback={
        "tiers": ["pro", "max"], "upstream_model": "m-a",
    }))

    assert response.status_code == 200, response.text
    assert response.json()["registered"] is True
    model_id = "new-provider/m-a"
    for tier in ("pro", "max"):
        assert fake.fallbacks[tier] == before[tier] + [model_id]
    for tier in ("free", "plus"):
        assert fake.fallbacks[tier] == before[tier]
    row = next(row for row in fake.document["models"] if row["id"] == model_id)
    assert row["default_candidate"] is False
    assert installed and registry.read_bytes() == private_before
    assert KEY not in response.text


def test_registered_fallback_is_not_selectable_by_member_tiers(register, monkeypatch):
    client, _upstream, _installed = register
    fake = RecordingRegistry(ops._registry())
    monkeypatch.setattr(ops, "_registry", lambda: fake)

    response = post(client, REGISTER, _body(fallback={
        "tiers": ["pro", "max"], "upstream_model": "m-a",
    }))
    assert response.status_code == 200, response.text
    row = next(row for row in fake.document["models"] if row["id"] == "new-provider/m-a")
    assert "visible_tiers" not in row
    assert row["default_candidate"] is False


@pytest.mark.parametrize("change", ["visible", "no_append"])
def test_existing_nonfallback_overlay_model_rejected_without_rotating_key(register, secret_dir, change):
    from app.pilot.model_registry_file import read_overlay, read_registry, write_overlay

    client, upstream, _installed = register
    body = _body(fallback={"tiers": ["pro"], "upstream_model": "m-a"})
    first = post(client, REGISTER, body)
    assert first.status_code == 200, first.text
    model_id = "new-provider/m-a"
    if change == "visible":
        row = deepcopy(read_overlay()["models"][0])
        row.update(visible_tiers=["pro"], default_candidate=True)
        write_overlay({"models": [row]})
    else:
        row = deepcopy(read_overlay()["models"][0])
        row.pop("default_candidate")
        write_overlay({"models": [row]}, fallback_remove=[model_id])
    before_overlay, before_registry = deepcopy(read_overlay()), deepcopy(read_registry())
    slot = secret_dir / first.json()["slot"]
    before_key = slot.read_bytes()
    requests_before = len(upstream.requests)
    response = post(client, REGISTER, _body(api_key="new-synthetic-key-1234", fallback={
        "tiers": ["max"], "upstream_model": "m-a",
    }))
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "model_already_registered"
    assert read_overlay() == before_overlay and read_registry() == before_registry
    assert slot.read_bytes() == before_key and len(upstream.requests) == requests_before


def test_repeat_existing_overlay_fallback_preserves_row_and_deduplicates(register):
    from app.pilot.model_registry_file import read_overlay, write_overlay

    client, _upstream, _installed = register
    body = _body(fallback={"tiers": ["pro"], "upstream_model": "m-a"})
    first = post(client, REGISTER, body)
    assert first.status_code == 200, first.text
    existing = deepcopy(read_overlay()["models"][0])
    existing.update(display_name="Keep me", context_window=1234, enabled=False)
    write_overlay({"models": [existing]})
    repeated = post(client, REGISTER, _body(fallback={
        "tiers": ["pro", "max"], "upstream_model": "m-a", "display_name": "Replace me",
    }))
    assert repeated.status_code == 200, repeated.text
    overlay = read_overlay()
    assert overlay["models"] == [existing]
    assert overlay["tier_fallback_append"] == {
        "pro": ["new-provider/m-a"], "max": ["new-provider/m-a"],
    }
    assert repeated.json()["slot"] == first.json()["slot"]


def test_restored_fallback_can_be_reregistered_without_replacing_metadata(register, registry):
    from app.pilot.model_registry_file import read_overlay, write_overlay

    client, _upstream, _installed = register
    before_private = registry.read_bytes()
    body = _body(fallback={"tiers": ["pro"], "upstream_model": "m-a"})
    first = post(client, REGISTER, body)
    assert first.status_code == 200, first.text
    model_id = "new-provider/m-a"
    existing = deepcopy(read_overlay()["models"][0])
    existing.update(display_name="Preserved fallback", context_window=4321, enabled=False)
    write_overlay({"models": [existing]})
    retire_path = "/api/pilot" + ops.MODEL_RETIRE_PATH
    retired = post(client, retire_path, {"model_id": model_id})
    assert retired.status_code == 200, retired.text
    assert model_id in read_overlay()["retired_models"]
    assert all(model_id not in ids for ids in read_overlay().get("tier_fallback_append", {}).values())
    restored = post(client, retire_path, {"model_id": model_id, "retire": False})
    assert restored.status_code == 200, restored.text
    assert model_id not in read_overlay().get("retired_models", [])
    assert all(model_id not in ids for ids in read_overlay().get("tier_fallback_append", {}).values())

    repeated = post(client, REGISTER, _body(fallback={
        "tiers": ["pro"], "upstream_model": "m-a", "display_name": "Not the saved name",
    }))
    assert repeated.status_code == 200, repeated.text
    overlay = read_overlay()
    assert overlay["models"] == [existing]
    assert overlay["tier_fallback_append"]["pro"] == [model_id]
    assert registry.read_bytes() == before_private


def test_collision_created_during_probe_is_refused_before_key_write(register, secret_dir, monkeypatch):
    from app.pilot import provider_register
    from app.pilot.model_registry_file import read_overlay, read_registry, write_overlay

    client, _upstream, _installed = register
    real_check = provider_register.check_connection
    async def add_model_after_probe(*args, **kwargs):
        result = await real_check(*args, **kwargs)
        base = next(row for row in read_registry()["models"] if row["id"] == "example-a/m1")
        with ops._write_lock:
            write_overlay({"models": [{**base, "id": "example-a/m2", "upstream_model": "m2",
                                       "visible_tiers": ["pro"], "default_candidate": True}]})
        return result

    monkeypatch.setattr(provider_register, "check_connection", add_model_after_probe)
    response = post(client, REGISTER, _body(provider_id="example-a", fallback={
        "tiers": ["pro"], "upstream_model": "m2",
    }))
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "model_already_registered"
    assert _stored_slots(secret_dir) == []
    assert read_overlay()["models"][0]["visible_tiers"] == ["pro"]
    assert not read_overlay().get("tier_fallback_append")


def test_retire_after_probe_is_detected_before_key_write(register, secret_dir, monkeypatch):
    import asyncio
    from app.pilot import provider_register
    from app.pilot.model_registry_file import read_overlay

    client, _upstream, _installed = register
    body = _body(fallback={"tiers": ["pro"], "upstream_model": "m-a"})
    first = post(client, REGISTER, body)
    assert first.status_code == 200, first.text
    slot = secret_dir / first.json()["slot"]
    key_before = slot.read_bytes()
    real_check = provider_register.check_connection
    retire_responses = []

    async def retire_after_probe(*args, **kwargs):
        result = await real_check(*args, **kwargs)
        retire_responses.append(await asyncio.to_thread(
            post, client, "/api/pilot" + ops.MODEL_RETIRE_PATH, {"model_id": "new-provider/m-a"},
        ))
        return result

    monkeypatch.setattr(provider_register, "check_connection", retire_after_probe)
    response = post(client, REGISTER, _body(api_key="new-synthetic-key-1234", fallback={
        "tiers": ["max"], "upstream_model": "m-a",
    }))
    assert retire_responses[0].status_code == 200, retire_responses[0].text
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "model_is_retired"
    assert slot.read_bytes() == key_before
    overlay = read_overlay()
    assert "new-provider/m-a" in overlay["retired_models"]
    assert all("new-provider/m-a" not in ids for ids in overlay.get("tier_fallback_append", {}).values())


def test_retire_between_slot_write_and_overlay_is_rechecked_under_lock(register, secret_dir, monkeypatch):
    from app.pilot.model_registry_file import read_overlay, write_overlay

    client, _upstream, _installed = register
    first = post(client, REGISTER, _body(fallback={"tiers": ["pro"], "upstream_model": "m-a"}))
    assert first.status_code == 200, first.text
    model_id = "new-provider/m-a"
    real_write_slot = ops._write_slot

    def write_then_retire(*args, **kwargs):
        result = real_write_slot(*args, **kwargs)
        with ops._write_lock:
            write_overlay({"retired_models": [model_id]}, fallback_remove=[model_id])
        return result

    monkeypatch.setattr(ops, "_write_slot", write_then_retire)
    response = post(client, REGISTER, _body(api_key="new-synthetic-key-1234", fallback={
        "tiers": ["max"], "upstream_model": "m-a",
    }))
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "model_is_retired"
    assert first.json()["slot"] in response.json()["error"]["message"]
    assert (secret_dir / first.json()["slot"]).read_text(encoding="utf-8").strip() == "new-synthetic-key-1234"
    audit = ops._overlay_audit_path().read_text(encoding="utf-8")
    assert '"reason": "model_is_retired"' in audit
    assert "new-synthetic-key-1234" not in audit and "new-synthetic-key-1234" not in response.text
    overlay = read_overlay()
    assert model_id in overlay["retired_models"]
    assert all(model_id not in ids for ids in overlay.get("tier_fallback_append", {}).values())


def test_real_overlay_registration_keeps_private_snapshot_and_selection_unchanged(register, registry):
    from app.pilot.model_registry_file import read_overlay
    from app.pilot.tier_fallback import effective_tier_fallback, selectable_tier_fallback

    client, _upstream, _installed = register
    before_private = registry.read_bytes()
    before_effective = effective_tier_fallback()
    before_selectable = selectable_tier_fallback()
    response = post(client, REGISTER, _body(fallback={
        "tiers": ["pro", "max"], "upstream_model": "m-a",
    }))
    assert response.status_code == 200, response.text
    model_id = "new-provider/m-a"
    assert read_overlay()["tier_fallback_append"] == {"pro": [model_id], "max": [model_id]}
    after = effective_tier_fallback()
    for tier in ("pro", "max"):
        assert after[tier] == before_effective[tier] + (model_id,)
    for tier in ("free", "plus"):
        assert after[tier] == before_effective[tier]
    assert selectable_tier_fallback() == before_selectable
    assert registry.read_bytes() == before_private


def test_registration_without_fallback_supports_legacy_registry(register, monkeypatch):
    client, _upstream, _installed = register
    fake = RecordingRegistry(ops._registry())
    legacy_write = fake.write_overlay
    # This older contract deliberately rejects every keyword argument.
    monkeypatch.setattr(fake, "write_overlay", lambda update: legacy_write(update))
    monkeypatch.setattr(ops, "_registry", lambda: fake)
    response = post(client, REGISTER, _body())
    assert response.status_code == 200, response.text
    assert response.json()["registered"] is True
    assert "fallback" not in response.json()


def test_failed_fallback_overlay_preserves_slot_and_audits_failure(register, registry, secret_dir, monkeypatch):
    client, _upstream, installed = register
    fake = RecordingRegistry(ops._registry())
    monkeypatch.setattr(ops, "_registry", lambda: fake)
    before = deepcopy(fake.document)
    private_before = registry.read_bytes()

    def fail_write(update, *, fallback_append):
        raise OSError("synthetic failure")

    monkeypatch.setattr(fake, "write_overlay", fail_write)
    response = post(client, REGISTER, _body(fallback={
        "tiers": ["pro"], "upstream_model": "m-a",
    }))
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "provider_save_failed"
    assert fake.document == before and installed == []
    assert registry.read_bytes() == private_before
    assert len(_stored_slots(secret_dir)) == 1
    assert (secret_dir / _stored_slots(secret_dir)[0]).read_text(encoding="utf-8").strip() == KEY
    audit = ops._overlay_audit_path().read_text(encoding="utf-8")
    assert '"reason": "provider_save_failed"' in audit
    assert KEY not in audit and KEY not in response.text

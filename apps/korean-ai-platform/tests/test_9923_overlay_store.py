"""Fallback overlay storage, exercised only against synthetic documents."""
import json

import pytest

from app.pilot import model_registry_file as registry


@pytest.fixture
def base(tmp_path, monkeypatch):
    monkeypatch.delenv(registry.REGISTRY_OVERLAY_PATH_ENV, raising=False)
    path = tmp_path / "base.json"
    doc = {
        "schema_version": 1,
        "comment": "synthetic",
        "providers": {"dummy": {
            "base_origin": "https://dummy.example.invalid/v1",
            "allowed_hosts": ["dummy.example.invalid"],
            "credential_source": "platform_secret",
            "credential_binding_name": "DUMMY_KEY",
            "enabled": True,
        }},
        "models": [{
            "id": "dummy/one", "provider_id": "dummy", "upstream_model": "one",
            "display_name": "One", "provider_name": "Dummy", "capabilities": ["chat"],
            "context_window": 1000, "input_price_usd_per_1m": 0,
            "output_price_usd_per_1m": 0, "source": "synthetic",
            "source_checked_at": "2026-01-01", "enabled": True,
        }],
        "groups": {"plus": [], "pro": [], "max": []},
    }
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


def test_append_deduplicates_and_normal_write_preserves_order(base):
    effective = registry.write_overlay({}, base, fallback_append={
        "free": ["dummy/one", "dummy/two", "dummy/one"],
        "plus": ["dummy/one"],
    })
    assert "tier_fallback_append" not in effective
    registry.write_overlay({}, base, fallback_append={"free": ["dummy/two", "dummy/three"]})
    registry.write_overlay({"conversation_model_selection": {"free": True}}, base)
    assert registry.read_overlay(base)["tier_fallback_append"] == {
        "free": ["dummy/one", "dummy/two", "dummy/three"],
        "plus": ["dummy/one"],
    }


def test_retirement_removes_id_in_all_tiers_and_restore_does_not_reappend(base, monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from app.pilot import model_admin_ops as ops

    doc = json.loads(base.read_text(encoding="utf-8"))
    doc["models"].append({**doc["models"][0], "id": "dummy/two", "upstream_model": "two"})
    base.write_text(json.dumps(doc), encoding="utf-8")
    registry.write_overlay({}, base, fallback_append={
        "free": ["dummy/one", "dummy/two"], "max": ["dummy/one"]})

    async def guard(_request):
        return None

    payload = {"model_id": "dummy/one"}
    async def body(_request):
        return payload, None

    store = SimpleNamespace(
        read_overlay=lambda: registry.read_overlay(base),
        read_registry=lambda: registry.merge_overlay(doc, registry.read_overlay(base)),
        write_overlay=lambda update, **kwargs: registry.write_overlay(update, base, **kwargs),
    )
    monkeypatch.setattr(ops, "_guard", guard)
    monkeypatch.setattr(ops, "_json_body", body)
    monkeypatch.setattr(ops, "_registry", lambda: store)
    monkeypatch.setattr(ops, "_append_audit", lambda _: None)
    monkeypatch.setattr(ops, "_install", lambda _: None)
    assert asyncio.run(ops.model_ops_model_retire(None)).status_code == 200
    assert registry.read_overlay(base)["tier_fallback_append"] == {
        "free": ["dummy/two"], "max": []}
    payload["retire"] = False
    assert asyncio.run(ops.model_ops_model_retire(None)).status_code == 200
    assert registry.read_overlay(base)["tier_fallback_append"] == {
        "free": ["dummy/two"], "max": []}


def test_default_candidate_false_allows_omitted_visibility_only(base):
    doc = json.loads(base.read_text(encoding="utf-8"))
    doc["models"][0]["default_candidate"] = False
    assert registry.validate_registry(doc) == doc
    doc["models"][0]["default_candidate"] = True
    with pytest.raises(registry.ModelRegistryError):
        registry.validate_registry(doc)
    doc["models"][0]["default_candidate"] = False
    doc["models"][0]["visible_tiers"] = []
    with pytest.raises(registry.ModelRegistryError):
        registry.validate_registry(doc)


@pytest.mark.parametrize("update", [
    {"tiers": {}}, {"tier_fallback_append": {"free": ["dummy/other"]}},
])
def test_rejects_raw_tier_or_append_replacement_without_writing(base, update):
    registry.write_overlay({}, base, fallback_append={"free": ["dummy/one"]})
    before = registry.overlay_path(base).read_bytes()
    with pytest.raises(registry.ModelRegistryError):
        registry.write_overlay(update, base)
    assert registry.overlay_path(base).read_bytes() == before


@pytest.mark.parametrize("bad", [None, [], {"admin": ["dummy/one"]},
                                 {"free": "dummy/one"}, {"free": [""]},
                                 {"pro": ["bad id"]}, {"max": [1]}])
def test_merge_rejects_invalid_persisted_append(base, bad):
    doc = json.loads(base.read_text(encoding="utf-8"))
    with pytest.raises(registry.ModelRegistryError):
        registry.merge_overlay(doc, {"tier_fallback_append": bad})


@pytest.mark.parametrize("bad", [[], {"admin": ["dummy/one"]},
                                 {"plus": "dummy/one"}, {"free": ["bad id"]}])
def test_invalid_append_rejected_without_writing(base, bad):
    with pytest.raises(registry.ModelRegistryError):
        registry.write_overlay({}, base, fallback_append=bad)
    assert not registry.overlay_path(base).exists()


@pytest.mark.parametrize("bad", ["dummy/one", [""], [None], ["bad id"]])
def test_invalid_removal_rejected_without_writing(base, bad):
    with pytest.raises(registry.ModelRegistryError):
        registry.write_overlay({}, base, fallback_remove=bad)
    assert not registry.overlay_path(base).exists()


def test_overlay_cannot_overwrite_selected_private_document(base, tmp_path, monkeypatch):
    private = tmp_path / "synthetic-private.json"
    private.write_text('{"synthetic": true}', encoding="utf-8")
    monkeypatch.setenv(registry.REGISTRY_SWITCH_ENV, str(private))
    monkeypatch.setenv(registry.REGISTRY_OVERLAY_PATH_ENV, str(private))
    before = private.read_bytes()
    with pytest.raises(registry.ModelRegistryError):
        registry.write_overlay({}, base, fallback_append={"free": ["dummy/one"]})
    assert private.read_bytes() == before


def test_invalid_persisted_append_blocks_normal_write_without_data_loss(base):
    target = registry.overlay_path(base)
    target.write_text('{"tier_fallback_append":{"admin":["dummy/one"]}}', encoding="utf-8")
    before = target.read_bytes()
    with pytest.raises(registry.ModelRegistryError):
        registry.write_overlay({}, base)
    assert target.read_bytes() == before


def test_removal_wins_over_simultaneous_append(base):
    registry.write_overlay({}, base, fallback_append={"pro": ["dummy/one", "dummy/two"]})
    registry.write_overlay({}, base, fallback_append={"pro": ["dummy/one", "dummy/three"]},
                           fallback_remove=["dummy/one"])
    assert registry.read_overlay(base)["tier_fallback_append"] == {
        "pro": ["dummy/two", "dummy/three"]}


@pytest.mark.parametrize("existing", [{}, {"free": ["dummy/one", "dummy/one"]}])
def test_normal_write_preserves_valid_existing_append_verbatim(base, existing):
    target = registry.overlay_path(base)
    target.write_text(json.dumps({"tier_fallback_append": existing}), encoding="utf-8")
    registry.write_overlay({}, base)
    assert registry.read_overlay(base)["tier_fallback_append"] == existing


@pytest.mark.parametrize("forbidden", ["tiers", "unexpected_field"])
def test_invalid_persisted_root_rejects_normal_write_without_data_loss(base, forbidden):
    target = registry.overlay_path(base)
    target.write_text(json.dumps({forbidden: {"free": {"fallback": []}}}), encoding="utf-8")
    before = target.read_bytes()
    with pytest.raises(registry.ModelRegistryError):
        registry.write_overlay({}, base)
    assert target.read_bytes() == before

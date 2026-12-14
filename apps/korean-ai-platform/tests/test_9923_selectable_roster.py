"""Appended fallback routes are not member model selections."""
from types import SimpleNamespace

import pytest

from app.pilot import catalog, conversation_policy, gateway, model_registry_file, tier_fallback
from app.pilot.errors import PilotError
from padiem_ai_core.conversation_bounds import ConversationTurnOptions


@pytest.fixture
def appended_roster(monkeypatch):
    snapshot = SimpleNamespace(tiers={"pro": {"primary": "fake/primary", "fallback": ["fake/existing"]}})
    monkeypatch.setattr(tier_fallback, "_private_registry", lambda: snapshot)
    monkeypatch.setattr(tier_fallback, "effective_tier_fallback", lambda: {
        "pro": ("fake/primary", "fake/existing", "fake/appended"),
    })
    return snapshot


def test_catalog_selection_roster_excludes_appended_only(appended_roster):
    rosters = gateway._conversation_model_detail()["conversation_tier_rosters"]
    assert rosters["pro"] == ("fake/primary", "fake/existing")


def test_explicit_selection_rejects_appended_only(monkeypatch, appended_roster):
    model = SimpleNamespace(visible_tiers=None, conversation_policy={})
    monkeypatch.setattr(catalog, "get_catalog_by_id", lambda _model_id: model)
    monkeypatch.setitem(model_registry_file.CONVERSATION_MODEL_SELECTION, "pro", True)
    turn = ConversationTurnOptions("pro", False, 1, model_override=True)
    with pytest.raises(PilotError) as exc:
        conversation_policy.turn_depth("fake/appended", turn, selected_model="fake/appended")
    assert exc.value.code == "conversation_options_changed"


def test_registered_routes_mark_only_new_appended_models(monkeypatch):
    snapshot = SimpleNamespace(
        tiers={"pro": {"primary": "fake/primary", "fallback": ["fake/existing"]}},
        models=[{"id": "fake/primary"}, {"id": "fake/existing"}],
    )
    monkeypatch.setattr(tier_fallback, "_private_registry", lambda: snapshot)
    monkeypatch.setattr(model_registry_file, "read_overlay", lambda: {
        "tier_fallback_append": {"pro": ["fake/existing", "fake/appended"]},
        "models": [{"id": "fake/appended", "default_candidate": False}],
    })
    def model(model_id):
        return SimpleNamespace(model_id=model_id, platform_provider_id="fake", upstream_model=model_id,
                               capabilities={"chat"}, conversation_policy=None, visible_tiers=None)

    entries = {mid: model(mid) for mid in ("fake/primary", "fake/existing", "fake/appended")}
    monkeypatch.setattr(gateway, "CATALOG_BY_ID", entries)
    monkeypatch.setattr(gateway, "CATALOG_MODELS", [])
    monkeypatch.setattr(gateway, "is_evidenced_free", lambda _: False)
    monkeypatch.setattr(gateway, "excluded_from_owner_customer_selection", lambda _: False)
    routes = {row["id"]: row for row in gateway._registered_route_dicts()}
    assert routes["fake/appended"]["fallback_only"] is True
    assert "fallback_only" not in routes["fake/existing"]
    assert "fallback_only" not in routes["fake/primary"]


def test_restored_model_remains_fallback_only_after_roster_removal(monkeypatch):
    snapshot = SimpleNamespace(tiers={}, models=[{"id": "fake/existing"}])
    monkeypatch.setattr(tier_fallback, "_private_registry", lambda: snapshot)
    monkeypatch.setattr(model_registry_file, "read_overlay", lambda: {
        "models": [{"id": "fake/appended", "default_candidate": False}],
        "tier_fallback_append": {"pro": []},
    })
    assert tier_fallback.fallback_only_model_ids() == {"fake/appended"}

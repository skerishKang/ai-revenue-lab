"""Synthetic B14 projection: appended fallback must not become a member choice.

The transport is in-memory; the real B14-response parser and Chat selection
logic are exercised. No private registry, service, or network is accessed.
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from app import conversation_model_options as options
from app.b66_b14_free_first_resolver import B14FreeFirstQuoteModelResolver
from app.b66_registered_model_boundary import B66ModelRouteError

PRIMARY = "fixture/primary"
LEGACY = "fixture/legacy"
FALLBACK = "fixture/appended"
SECRET = "synthetic-session-secret-0123456789"
ROUTE = SimpleNamespace(ok=True, model_id=PRIMARY, fallback_model_id=LEGACY)


def _wire_catalog(*, empty_visibility=False):
    ids = (PRIMARY, LEGACY, FALLBACK)
    routes = [
        {"id": mid, "provider_id": "fixture", "capabilities": ["chat"],
         "owner_excluded": False}
        for mid in ids
    ]
    routes[-1]["fallback_only"] = True
    if empty_visibility:
        routes[-1].update(visible_tiers=[], default_candidate=False)
    return {
        "registered_routes": routes,
        "catalog": [{"id": mid, "provider_id": "fixture", "name": mid} for mid in ids],
        "conversation_model_selection": {},
        # B14 exports the unchanged selectable snapshot, not appended recovery.
        "conversation_tier_rosters": {"max": [PRIMARY, LEGACY]},
    }


class _Transport:
    def __init__(self, catalog):
        self.catalog = catalog

    async def get_json(self, path):
        assert path == "/api/pilot/admin/models"
        return 200, json.dumps(self.catalog).encode()


def _request(catalog):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        b14_model_choice_resolver=B14FreeFirstQuoteModelResolver(_Transport(catalog)),
        central_model_policy_store=None,
        settings=SimpleNamespace(session_secret=SECRET),
    )))


def _identity(monkeypatch, admin=False):
    async def is_admin(request, uid):
        return admin

    async def member_grade(request, uid):
        return "max"

    monkeypatch.setattr(options, "is_model_admin", is_admin)
    monkeypatch.setattr(options, "verified_member_grade", member_grade)
    monkeypatch.setattr(options, "ADMIN_B14_MODEL_ID", PRIMARY)
    monkeypatch.delenv("PADIEM_CHAT_MODEL_ALLOWLIST_PATH", raising=False)


def _load(request, grade="max"):
    return asyncio.run(options.load_grade_options(request, "synthetic-user", grade, route=ROUTE))


def _turn(request, grade, model_id):
    ref = options._opaque_ref(SECRET, grade, model_id)
    return asyncio.run(options.prepare_conversation_turn(
        request, "synthetic-user",
        {"tier": grade, "conversation_options": {"tier": grade, "model": ref}},
        "hello", None, route=ROUTE,
    ))


@pytest.mark.parametrize("configured_allowlist", [False, True])
def test_appended_recovery_model_is_not_member_visible(monkeypatch, configured_allowlist):
    _identity(monkeypatch)
    if configured_allowlist:
        monkeypatch.setattr(options, "_max_model_allowlist", lambda request: (LEGACY, FALLBACK))
    request = _request(_wire_catalog())
    loaded = _load(request)
    assert set(loaded.models) == {PRIMARY, LEGACY}
    assert len(loaded.public({})["models"]) == 2


@pytest.mark.parametrize("configured_allowlist", [False, True])
def test_appended_recovery_model_ref_is_refused_for_member(monkeypatch, configured_allowlist):
    _identity(monkeypatch)
    if configured_allowlist:
        monkeypatch.setattr(options, "_max_model_allowlist", lambda request: (LEGACY, FALLBACK))
    request = _request(_wire_catalog())
    refusal, plan = _turn(request, "max", FALLBACK)
    assert plan is None
    assert refusal.status_code == 403
    assert json.loads(refusal.body)["error"]["code"] == "model_not_selectable"


def test_unannotated_existing_roster_model_retains_member_selection(monkeypatch):
    _identity(monkeypatch)
    request = _request(_wire_catalog())
    assert LEGACY in _load(request).models
    refusal, plan = _turn(request, "max", LEGACY)
    assert refusal is None
    assert plan.model_id == LEGACY


def test_existing_last_roster_model_remains_selectable_without_new_append(monkeypatch):
    _identity(monkeypatch)
    catalog = _wire_catalog()
    catalog["registered_routes"].pop()
    catalog["catalog"].pop()

    request = _request(catalog)
    assert set(_load(request).models) == {PRIMARY, LEGACY}
    refusal, plan = _turn(request, "max", LEGACY)
    assert refusal is None
    assert plan.model_id == LEGACY


def test_admin_retains_access_to_appended_model(monkeypatch):
    _identity(monkeypatch, admin=True)
    request = _request(_wire_catalog())
    assert set(_load(request, "admin").models) == {PRIMARY, LEGACY, FALLBACK}
    refusal, plan = _turn(request, "admin", FALLBACK)
    assert refusal is None
    assert plan.model_id == FALLBACK


def test_admin_selecting_max_retains_operator_allowlist_behavior(monkeypatch):
    _identity(monkeypatch, admin=True)
    monkeypatch.setattr(options, "_max_model_allowlist", lambda request: (LEGACY, FALLBACK))
    request = _request(_wire_catalog())
    assert set(_load(request, "max").models) == {PRIMARY, LEGACY, FALLBACK}
    refusal, plan = _turn(request, "max", FALLBACK)
    assert refusal is None
    assert plan.model_id == FALLBACK


def test_explicit_empty_visibility_is_rejected_by_real_projection():
    resolver = B14FreeFirstQuoteModelResolver(_Transport(_wire_catalog(empty_visibility=True)))
    with pytest.raises(B66ModelRouteError):
        asyncio.run(resolver.conversation_catalog())


@pytest.mark.parametrize("invalid", [None, 0, 1, "true", [], {}])
def test_projection_rejects_non_boolean_fallback_only(invalid):
    catalog = _wire_catalog()
    catalog["registered_routes"][-1]["fallback_only"] = invalid
    resolver = B14FreeFirstQuoteModelResolver(_Transport(catalog))
    with pytest.raises(B66ModelRouteError):
        asyncio.run(resolver.conversation_catalog())


@pytest.mark.parametrize("marker", [True, False])
def test_projection_preserves_boolean_fallback_only_and_omits_legacy(marker):
    catalog = _wire_catalog()
    catalog["registered_routes"][-1]["fallback_only"] = marker
    resolver = B14FreeFirstQuoteModelResolver(_Transport(catalog))
    rows, _, _ = asyncio.run(resolver.conversation_catalog())
    by_id = {row["model_id"]: row for row in rows}
    assert by_id[FALLBACK]["fallback_only"] is marker
    assert "fallback_only" not in by_id[LEGACY]


def test_explicit_false_marker_remains_selectable(monkeypatch):
    _identity(monkeypatch)
    monkeypatch.setattr(options, "_max_model_allowlist", lambda request: (LEGACY, FALLBACK))
    catalog = _wire_catalog()
    catalog["registered_routes"][-1]["fallback_only"] = False
    request = _request(catalog)
    assert set(_load(request).models) == {PRIMARY, LEGACY, FALLBACK}
    refusal, plan = _turn(request, "max", FALLBACK)
    assert refusal is None
    assert plan.model_id == FALLBACK


@pytest.mark.parametrize("grade", ["free", "plus", "pro", "max"])
def test_recovery_only_remains_hidden_even_if_roster_contains_it(monkeypatch, grade):
    _identity(monkeypatch)

    async def member_grade(request, uid):
        return grade

    monkeypatch.setattr(options, "verified_member_grade", member_grade)
    catalog = _wire_catalog()
    catalog["conversation_model_selection"][grade] = True
    catalog["conversation_tier_rosters"][grade] = [PRIMARY, LEGACY, FALLBACK]
    request = _request(catalog)
    assert set(_load(request, grade).models) == {PRIMARY, LEGACY}
    refusal, plan = _turn(request, grade, FALLBACK)
    assert plan is None
    assert refusal.status_code == 403
    assert json.loads(refusal.body)["error"]["code"] == "model_not_selectable"


def test_member_refuses_recovery_only_configured_default(monkeypatch):
    _identity(monkeypatch)
    request = _request(_wire_catalog())
    route = SimpleNamespace(ok=True, model_id=FALLBACK, fallback_model_id=LEGACY)
    with pytest.raises(options.OptionsUnavailable):
        asyncio.run(options.load_grade_options(request, "synthetic-user", "max", route=route))

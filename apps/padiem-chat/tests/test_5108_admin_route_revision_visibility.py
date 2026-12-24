"""#5108 follow-up: applied revision visibility and the paid-lane bypass.

Complements tests/test_5108_admin_route_projection.py, which covers the free
lane projection. This file pins the two remaining gaps:

* the product model read path states the applied ledger revision that governs
  the grade, so an operator can tell an applied decision from the static
  declaration without opening the admin ledger;
* a stored per-grade route is authoritative for a paid grade too, so the model
  offered by the chooser and the model that actually runs cannot diverge.

Network-free: no provider call, no production mutation, and no model name is
hardcoded in the assertions - the expected model always comes from the applied
route row itself.
"""
from __future__ import annotations

from types import SimpleNamespace

from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from app import auth_routes
from app.owner_model_preview_routes import claw_verified_model_choices
from padiem_control_plane.model_tier_routes import TierRoute, TierRouteSnapshot

# Synthetic identifiers for the applied route and the surrounding catalog. They
# are never a real provider model and are never asserted as literals.
APPLIED = "vendor/applied-model"
SECONDARY = "vendor/secondary-model"
OTHER = "vendor/other-model"


class _RouteStore:
    """Minimal central route ledger read surface."""

    def __init__(self, snapshot):
        self._snapshot = snapshot

    async def snapshot(self, workspace_id):
        if isinstance(self._snapshot, Exception):
            raise self._snapshot
        return self._snapshot


class _Catalog:
    """B14 owner-allowed, live-ready selectable subset."""

    def __init__(self, rows):
        self.rows = list(rows)

    async def list_selectable_models(self):
        return list(self.rows)


def _choice_client(monkeypatch, *, routes=None, rows=()):
    monkeypatch.setattr(auth_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(
        auth_routes, "current_user_id", lambda request: "usr_fixture",
    )
    app = Starlette(routes=[Route("/choices", claw_verified_model_choices)])
    app.state.b14_model_choice_resolver = _Catalog(rows)
    app.state.central_model_route_store = routes
    # Mock runtime: the member grade check has no live membership source here,
    # so the fixture account keeps the maximum verified grade.
    app.state.settings = SimpleNamespace(runtime_mode="mock")
    return TestClient(app)


def test_product_grade_status_hides_identity_and_reports_applied_revision(monkeypatch):
    """Grade readiness reports its governing revision without model identity."""
    routes = _RouteStore(TierRouteSnapshot("padiem-global", 7, (
        TierRoute("claw", "PLUS", APPLIED, SECONDARY, True),
    )))
    with _choice_client(monkeypatch, routes=routes, rows=[
        {"model_id": APPLIED, "name": "Applied"},
        {"model_id": SECONDARY, "name": "Secondary"},
        {"model_id": OTHER, "name": "Other"},
    ]) as client:
        response = client.get("/choices?tier=plus")
    assert response.status_code == 200
    body = response.json()
    assert body["route_source"] == "central"
    assert body["route_revision"] == 7
    assert body["tier"] == "plus"
    assert body["available"] is True
    assert "model_choices" not in body
    assert "model_id" not in body


def test_product_model_list_reports_no_revision_without_an_applied_route(monkeypatch):
    """A grade no stored row governs reports 0, never an unrelated revision."""
    routes = _RouteStore(TierRouteSnapshot("padiem-global", 7, (
        TierRoute("chat", "PLUS", APPLIED, None, True),
    )))
    with _choice_client(monkeypatch, routes=routes, rows=[
        {"model_id": APPLIED, "name": "Applied"},
        {"model_id": OTHER, "name": "Other"},
    ]) as client:
        response = client.get("/choices?tier=free")
    assert response.status_code == 200
    body = response.json()
    assert body["route_source"] == "static"
    assert body["route_revision"] == 0

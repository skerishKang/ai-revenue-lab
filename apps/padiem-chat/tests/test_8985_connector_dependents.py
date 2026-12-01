"""#8985 connector dependency lookup — read-only, owner-scoped, tolerant.

Observation surface: the API answer for four states (has usage / none / lookup
failure / someone else's rows) and the confirm line the browser helper writes.
No connection is edited, revoked or posted.
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

import locale_bundle
import app.connector_dependents_routes as routes
from app.connector_dependents_routes import connector_dependents
from _support.connector_management_source import script_srcs, sheet_has, sheet_text


def run(coro):
    return asyncio.run(coro)


class FakeQuery:
    def __init__(self, mapping=None):
        self._mapping = dict(mapping or {})

    def keys(self):
        return self._mapping.keys()


class FakeRequest:
    def __init__(self, *, connector_id="google-drive", query=None, state=None):
        self.path_params = {"connector_id": connector_id}
        self.query_params = FakeQuery(query)
        self.app = SimpleNamespace(state=state if state is not None else SimpleNamespace())


class FakeHistory:
    def __init__(self, projects=None, *, broken=False):
        self.projects = projects or []
        self.broken = broken

    async def list_projects_page(self, user_id, *, limit=50, cursor=None):
        assert user_id == "user-1"
        if self.broken:
            raise RuntimeError("store down")
        return self.projects, None


class FakeShadow:
    auth_session_id = "sess_1"

    async def load_projection(self, user_id):
        return self


class FakeIdentity:
    async def resolve_connector_workspace(self, *, session_id):
        return "ws_user_1"


class FakeEngine:
    def __init__(self, configured: set[str]):
        self.configured = configured
        self.calls = []

    async def status(self, *, workspace_ref, project_id):
        self.calls.append((workspace_ref, project_id))
        return {"configured": project_id in self.configured}


class FakeAutomationStore:
    def __init__(self, rules):
        self.rules = rules
        self.tenants = []

    def list_rules(self, tenant_id):
        self.tenants.append(tenant_id)
        return self.rules


class TenantSeam:
    """The canonical-tenant seam this route consumes; None means a read failure."""

    def __init__(self, tenant="tenant_user_1", *, broken=False):
        self.tenant = tenant
        self.broken = broken

    async def __call__(self, request):
        if self.broken:
            raise RuntimeError("identity down")
        return self.tenant


def _state(*, projects, configured, rules, tenant="tenant_user_1",
           tenant_broken=False, history_broken=False):
    return SimpleNamespace(
        history_store=FakeHistory(projects, broken=history_broken),
        identity_shadow_store=FakeShadow(),
        control_plane_identity_authority=FakeIdentity(),
        drive_case_folder_engine_client=FakeEngine(configured),
        claw_automation_store=FakeAutomationStore(rules),
        connector_dependents_tenant=TenantSeam(tenant, broken=tenant_broken),
    )


def _rules(*targets):
    return [SimpleNamespace(name=f"자동화 {i}", target_source=target)
            for i, target in enumerate(targets)]


@pytest.fixture(autouse=True)
def _signed_in(monkeypatch):
    monkeypatch.setattr(routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(routes, "current_user_id", lambda request: "user-1")


def test_dependents_report_counts_and_a_few_own_names():
    projects = [SimpleNamespace(project_id="proj_a", name="사건 A"),
                SimpleNamespace(project_id="proj_b", name="사건 B"),
                SimpleNamespace(project_id="proj_c", name="사건 C")]
    state = _state(projects=projects, configured={"proj_a", "proj_b"},
                   rules=_rules("connectors", "connectors", "tasks"))
    payload = json.loads(run(connector_dependents(FakeRequest(state=state))).body)
    assert payload["ok"] is True and payload["available"] is True
    assert payload["kinds"]["automations"]["count"] == 2
    assert payload["kinds"]["automations"]["names"] == ["자동화 0", "자동화 1"]
    assert payload["kinds"]["projects"]["count"] == 2
    assert payload["kinds"]["projects"]["names"] == ["사건 A", "사건 B"]
    assert payload["total"] == 4


def test_no_dependents_is_an_available_empty_answer():
    state = _state(projects=[SimpleNamespace(project_id="proj_a", name="사건 A")],
                   configured=set(), rules=_rules("memory"))
    payload = json.loads(run(connector_dependents(FakeRequest(state=state))).body)
    assert payload["available"] is True and payload["total"] == 0
    assert payload["kinds"]["automations"]["count"] == 0
    assert payload["kinds"]["projects"]["count"] == 0


def test_lookup_failure_is_reported_without_blocking():
    state = _state(projects=[], configured=set(), rules=[],
                   tenant_broken=True, history_broken=True)
    payload = json.loads(run(connector_dependents(FakeRequest(state=state))).body)
    assert payload["ok"] is True
    assert payload["available"] is False
    assert payload["kinds"]["automations"]["availability"] == "unavailable"
    assert payload["kinds"]["projects"]["availability"] == "unavailable"
    assert payload["total"] == 0


def test_foreign_rows_are_unreachable_by_construction():
    """Only the caller's own tenant and own project page are ever read."""
    state = _state(projects=[SimpleNamespace(project_id="proj_own", name="내 사건")],
                   configured={"proj_own", "proj_foreign"}, rules=_rules("connectors"))
    payload = json.loads(run(connector_dependents(FakeRequest(state=state))).body)
    assert [pid for _ws, pid in state.drive_case_folder_engine_client.calls] == ["proj_own"]
    assert state.claw_automation_store.tenants == ["tenant_user_1"]
    assert payload["kinds"]["projects"]["names"] == ["내 사건"]
    assert payload["kinds"]["automations"]["count"] == 1


def test_unsupported_connector_is_refused():
    response = run(connector_dependents(FakeRequest(connector_id="unknown-app")))
    assert response.status_code == 400
    assert json.loads(response.body)["error"]["code"] == "unsupported_connector"


def test_unexpected_query_is_refused():
    response = run(connector_dependents(FakeRequest(query={"tenant": "other"})))
    assert response.status_code == 400


def test_unsigned_caller_is_refused_before_any_read(monkeypatch):
    monkeypatch.setattr(routes, "current_user_id", lambda request: None)
    response = run(connector_dependents(FakeRequest()))
    assert response.status_code == 401


# --- browser helper: the confirm line ---------------------------------------

def test_browser_helper_sentence_covers_usage_none_and_failure():
    """The helper is read-only and carries the four copy keys plus the chip style."""
    helper = sheet_text("connector-dependents.js")
    assert "/dependents" in helper
    assert "connectors-dependents-usage" in helper
    assert "connectors-dependents-automations-only" in helper
    assert "connectors-dependents-projects-only" in helper
    assert "connectors-dependents-unknown" in helper
    assert "connectors-dependents-loading" in helper
    assert "styleNotice" in helper
    # The helper is read-only: it must not call a disconnect route.
    assert "disconnect" not in helper


def test_locale_declares_every_dependency_key_in_ko_and_en():
    ko, en = locale_bundle.keys("ko"), locale_bundle.keys("en")
    for key in ("connectors-dependents-loading", "connectors-dependents-usage",
                "connectors-dependents-automations-only",
                "connectors-dependents-projects-only", "connectors-dependents-unknown"):
        assert key in ko, key
        assert key in en, key


def test_removal_flows_call_the_helper_before_the_second_click():
    for name in ("claw-gmail-account-management.js",
                 "claw-drive-account-management.js",
                 "claw-connector-management.js"):
        assert sheet_has(name, "PadiemConnectorDependents"), name
    srcs = script_srcs()
    assert srcs.index("./connector-dependents.js") < srcs.index(
        "./claw-gmail-account-management.js")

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
    def __init__(self, projects=None, *, broken=False, pages=None):
        self.projects = projects or []
        self.broken = broken
        self.pages = pages
        self.calls = []

    async def list_projects_page(self, user_id, *, limit=50, cursor=None):
        assert user_id == "user-1"
        self.calls.append((limit, cursor))
        if self.broken:
            raise RuntimeError("store down")
        if self.pages is not None:
            return self.pages[cursor]
        return self.projects, None


class FakeShadow:
    auth_session_id = "sess_1"

    async def load_projection(self, user_id):
        return self


class FakeIdentity:
    async def resolve_connector_workspace(self, *, session_id):
        return "ws_user_1"


class FakeEngine:
    def __init__(self, configured: set[str], *, broken: set[str] | None = None):
        self.configured = configured
        self.broken = broken or set()
        self.calls = []

    async def status(self, *, workspace_ref, project_id):
        self.calls.append((workspace_ref, project_id))
        if project_id in self.broken:
            raise RuntimeError("engine unavailable")
        return {"configured": project_id in self.configured}


class FakeAutomationStore:
    def __init__(self, rules):
        self.rules = rules
        self.tenants = []

    def list_rules(self, tenant_id):
        self.tenants.append(tenant_id)
        return self.rules


class IdentitySeam:
    def __init__(self, identity=("tenant_user_1", "subject_user_1"), *, broken=False):
        self.identity = identity
        self.broken = broken

    async def __call__(self, request):
        if self.broken:
            raise RuntimeError("identity down")
        return self.identity


def _state(*, projects, configured, rules, identity=("tenant_user_1", "subject_user_1"),
           identity_broken=False, history_broken=False, engine_broken=None, pages=None):
    return SimpleNamespace(
        history_store=FakeHistory(projects, broken=history_broken, pages=pages),
        identity_shadow_store=FakeShadow(),
        control_plane_identity_authority=FakeIdentity(),
        drive_case_folder_engine_client=FakeEngine(configured, broken=engine_broken),
        claw_automation_store=FakeAutomationStore(rules),
        connector_dependents_identity=IdentitySeam(identity, broken=identity_broken),
    )


def _rules(*targets, subject="subject_user_1"):
    return [SimpleNamespace(name=f"자동화 {i}", target_source=target,
                            canonical_subject_id=subject)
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
                   identity_broken=True, history_broken=True)
    payload = json.loads(run(connector_dependents(FakeRequest(state=state))).body)
    assert payload["ok"] is True
    assert payload["available"] is False
    assert payload["kinds"]["automations"]["availability"] == "unavailable"
    assert payload["kinds"]["projects"]["availability"] == "unavailable"
    assert payload["total"] is None
    assert payload["kinds"]["automations"]["count"] is None
    assert payload["kinds"]["projects"]["count"] is None


def test_foreign_rows_are_unreachable_by_construction():
    """Project ids are user-scoped and rules are subject-filtered."""
    projects = [SimpleNamespace(project_id="proj_own", name="내 사건")]
    rules = _rules("connectors") + _rules("connectors", subject="subject_foreign")
    state = _state(projects=projects, configured={"proj_own", "proj_foreign"}, rules=rules)
    payload = json.loads(run(connector_dependents(FakeRequest(state=state))).body)
    assert [pid for _ws, pid in state.drive_case_folder_engine_client.calls] == ["proj_own"]
    assert state.claw_automation_store.tenants == ["tenant_user_1"]
    assert payload["kinds"]["projects"]["names"] == ["내 사건"]
    assert payload["kinds"]["automations"]["count"] == 1


@pytest.mark.parametrize(
    "legacy_subject", [None, "", 123], ids=["null", "empty", "non_string"]
)
def test_unattributable_connector_rules_make_automation_count_unavailable(legacy_subject):
    state = _state(projects=[], configured=set(),
                   rules=_rules("connectors") + [SimpleNamespace(
                       name="legacy", target_source="connectors",
                       canonical_subject_id=legacy_subject)])
    payload = json.loads(run(connector_dependents(FakeRequest(state=state))).body)
    assert payload["available"] is False
    assert payload["total"] is None
    assert payload["kinds"]["automations"]["availability"] == "unavailable"


def test_project_cursor_pages_are_traversed_within_the_bound():
    pages = {
        None: ([SimpleNamespace(project_id="proj_a", name="사건 A")], "cursor-1"),
        "cursor-1": ([SimpleNamespace(project_id="proj_b", name="사건 B")], None),
    }
    state = _state(projects=[], configured={"proj_a", "proj_b"}, rules=[], pages=pages)
    payload = json.loads(run(connector_dependents(FakeRequest(state=state))).body)
    assert payload["available"] is True
    assert payload["kinds"]["projects"]["count"] == 2
    assert [cursor for _limit, cursor in state.history_store.calls] == [None, "cursor-1"]


def test_project_scan_cap_and_engine_failure_are_unavailable():
    pages = {
        None: ([], "cursor-1"),
        "cursor-1": ([], "cursor-2"),
        "cursor-2": ([], "cursor-3"),
        "cursor-3": ([], "cursor-4"),
    }
    capped = _state(projects=[], configured=set(), rules=[], pages=pages)
    cap_payload = json.loads(run(connector_dependents(FakeRequest(state=capped))).body)
    assert cap_payload["available"] is False
    assert cap_payload["total"] is None
    assert cap_payload["kinds"]["projects"]["availability"] == "unavailable"

    failed = _state(projects=[SimpleNamespace(project_id="proj_a", name="사건 A")],
                    configured=set(), rules=[], engine_broken={"proj_a"})
    failure_payload = json.loads(run(connector_dependents(FakeRequest(state=failed))).body)
    assert failure_payload["available"] is False
    assert failure_payload["kinds"]["projects"]["count"] is None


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

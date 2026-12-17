"""#10034 — a block policy that cannot be read refuses the turn instead of blocking nothing.

Three answers are kept apart. No store is "nothing configured" and blocks nothing. A store
that answers gives its block rows, which may be none. A read that raises leaves the blocks
unknown: the grade then resolves to nothing, and a chat turn is refused with the existing
"try again shortly" answer before any provider request. The failure leaves its kind and
place in one log line, never its message.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.requests import Request
from starlette.testclient import TestClient

from app import central_model_route_runtime as route_runtime
from app import chat_continue_routes as continue_routes
from app import conversation_model_options as options_module
from app import orchestration_routes
from app.auth import SESSION_COOKIE, create_session_token
from app.config import Settings
from app.history import D1HistoryStore
from app.main import create_app
from app.model_policy import current_request_route_model
from padiem_control_plane.model_assignment_policy import ModelChange, ModelPolicySnapshot
from padiem_control_plane.model_tier_routes import TierRoute, TierRouteSnapshot
from padiem_control_plane.product_tier_routes import (
    ProductCredentialMode, ProductRouteStatus, ProductTierRoute,
)

from _support.b66_conversation_isolation import D1Sqlite, OTHER_OWNER, OWNER, setup_database

SECRET = "acct-secret-9 S-1-5-21-9999999999-8888888888-7777777777-1001"
WORKSPACE = route_runtime.WORKSPACE
ORIGIN = "https://chat.test"
PRIMARY = "fixture/first"
SECOND = "fixture/second"
REFUSAL = options_module.options_unavailable()
REFUSAL_BODY = json.loads(REFUSAL.body)


class _Store:
    """One ledger: answers with a value, or raises it when it is an exception."""

    def __init__(self, answer):
        self.answer = answer

    async def snapshot(self, workspace_id):
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def _policy(*blocked, tier="FREE"):
    return _Store(ModelPolicySnapshot(
        WORKSPACE, 2, tuple(ModelChange("chat", tier, model_id, "block") for model_id in blocked)))


def _unreadable():
    return _Store(RuntimeError(SECRET))


def _records(caplog):
    return [record for record in caplog.records if record.name == route_runtime.__name__]


def _only_entry(caplog, *, exception):
    records = _records(caplog)
    assert len(records) == 1
    message = records[0].getMessage()
    for leaked in (SECRET, "acct-secret", "S-1-5-21"):
        assert leaked not in message
    entry = json.loads(message)
    assert set(entry) == {"event", "stage", "exception", "at"}
    assert (entry["event"], entry["stage"], entry["exception"]) == (
        "central_model_route_runtime", "blocked_models", exception)
    return entry


# --- the read itself: three answers ------------------------------------------------------


async def test_a_read_that_raises_is_not_an_empty_block_list(caplog):
    with caplog.at_level(logging.WARNING, logger=route_runtime.__name__):
        with pytest.raises(route_runtime.PolicyBlocksUnreadable):
            await route_runtime._blocked_models_from_store(_unreadable(), "chat", "FREE")
    assert _only_entry(caplog, exception="RuntimeError")["at"].endswith(":snapshot")


async def test_an_argument_mismatch_is_unreadable_too(caplog):
    store = SimpleNamespace(snapshot=lambda: None)
    with caplog.at_level(logging.WARNING, logger=route_runtime.__name__):
        with pytest.raises(route_runtime.PolicyBlocksUnreadable):
            await route_runtime._blocked_models_from_store(store, "chat", "FREE")
    assert _only_entry(caplog, exception="TypeError")["at"].endswith(":_blocked_models_from_store")


@pytest.mark.parametrize("store", [None, object(), _policy(), _Store(object())])
async def test_nothing_configured_and_an_empty_answer_still_block_nothing(caplog, store):
    with caplog.at_level(logging.WARNING, logger=route_runtime.__name__):
        assert await route_runtime._blocked_models_from_store(store, "chat", "FREE") == frozenset()
    assert _records(caplog) == []


async def test_a_readable_policy_still_gives_its_blocks(caplog):
    with caplog.at_level(logging.WARNING, logger=route_runtime.__name__):
        blocked = await route_runtime._blocked_models_from_store(_policy(SECOND), "chat", "FREE")
    assert blocked == frozenset({SECOND})
    assert _records(caplog) == []


# --- route resolution: unknown blocks resolve to nothing ---------------------------------


def _central_route():
    return _Store(TierRouteSnapshot(WORKSPACE, 4, (TierRoute("chat", "FREE", PRIMARY, SECOND, True),)))


async def _resolve(route_store, policy_store):
    return await route_runtime.resolve_tier_route_view_from_stores(
        route_store, policy_store, product="chat", tier="FREE",
        static_primary=PRIMARY, static_fallback=SECOND)


@pytest.mark.parametrize("route_store", [None, _central_route()], ids=["static", "central"])
async def test_unreadable_blocks_resolve_the_grade_to_nothing(route_store):
    resolution, revision = await _resolve(route_store, _unreadable())
    assert (resolution.ok, resolution.model_id, resolution.fallback_model_id) == (False, None, None)
    assert resolution.reason == route_runtime.POLICY_UNREADABLE
    assert revision == 0


@pytest.mark.parametrize("policy_store", [None, _policy()], ids=["no-store", "no-blocks"])
async def test_no_blocks_keeps_the_route(policy_store):
    resolution, _revision = await _resolve(_central_route(), policy_store)
    assert (resolution.ok, resolution.model_id, resolution.fallback_model_id) == (True, PRIMARY, SECOND)


async def test_a_readable_block_still_moves_the_route_to_the_fallback():
    resolution, _revision = await _resolve(_central_route(), _policy(PRIMARY))
    assert (resolution.ok, resolution.model_id, resolution.fallback_model_id) == (True, SECOND, None)


async def test_the_scheduled_resolver_gets_no_route_from_unreadable_blocks():
    route_store = _Store(TierRouteSnapshot(
        WORKSPACE, 1, (TierRoute("claw", "PLUS", PRIMARY, SECOND, True),)))
    resolution = await route_runtime.resolve_claw_tier_model_from_stores(
        route_store, _unreadable(), "plus")
    assert resolution.ok is False and resolution.model_id is None
    readable = await route_runtime.resolve_claw_tier_model_from_stores(route_store, _policy(), "plus")
    assert (readable.ok, readable.model_id) == (True, PRIMARY)


# --- the chat tier binding ---------------------------------------------------------------


def _bare_request(policy_store):
    return SimpleNamespace(state=SimpleNamespace(), app=SimpleNamespace(state=SimpleNamespace(
        central_model_route_store=_central_route(), central_model_policy_store=policy_store)))


async def test_the_chat_tier_binding_refuses_unreadable_blocks():
    with pytest.raises(route_runtime.CentralRouteUnavailable):
        async with route_runtime.chat_request_tier_context(_bare_request(_unreadable()), "free"):
            raise AssertionError("the turn must not start")


async def test_the_chat_tier_binding_still_resolves_a_readable_policy():
    async with route_runtime.chat_request_tier_context(_bare_request(_policy()), "free") as binding:
        assert binding == ("free", PRIMARY)
    async with route_runtime.chat_request_tier_context(_bare_request(_policy(PRIMARY)), "free") as binding:
        assert binding == ("free", SECOND)


# --- the chat routes: refused before the provider ----------------------------------------


def _conversation_policy(**change):
    return {"depth_supported": True, "depth_default": "normal",
            "allowed_depths": ["off", "normal", "deep"],
            "input_default": 80, "input_max": 140, **change}


class _Catalog:
    async def conversation_catalog(self):
        rows = [{
            "model_id": model_id, "name": label, "visible_tiers": ["max", "free"],
            "b14_enabled": True, "owner_excluded": False,
            "conversation_policy": {grade: _conversation_policy() for grade in ("free", "max", "admin")},
        } for model_id, label in [(PRIMARY, "one"), (SECOND, "two")]]
        return rows, {}, {}


class _Routes:
    async def snapshot(self, workspace_id):
        return TierRouteSnapshot(workspace_id, 1, tuple(
            TierRoute("chat", tier, PRIMARY, SECOND, True) for tier in ("FREE", "MAX")))


class _Reply:
    def __init__(self):
        self.calls = []

    async def complete(self, messages, **_kwargs):
        self.calls.append(current_request_route_model())
        return {"answer": "answer"}


@pytest.fixture
def scene(monkeypatch):
    from app import member_grade_access

    monkeypatch.setattr(member_grade_access, "_PC_TOOL_LIMITS_CACHE", {})

    async def admin(*, user_id):
        return user_id == OWNER

    async def verified(user_id):
        return user_id == OWNER

    db = setup_database()
    migration = Path(__file__).resolve().parents[1] / "migrations/159_conversation_model_options.sql"
    db.executescript(migration.read_bytes().decode("utf-8"))
    settings = Settings.from_values(
        runtime_mode="mock", auth_mode="password", public_base_url=ORIGIN,
        session_secret="test-conversation-session-signing-key",
    )
    app = create_app(settings=settings, history_store=D1HistoryStore(D1Sqlite(db)))
    app.state.central_model_route_store = _Routes()
    app.state.central_model_admin_authorizer = SimpleNamespace(is_global_model_admin=admin)
    app.state.b14_model_choice_resolver = _Catalog()
    app.state.b14_client = _Reply()
    app.state.b66_member_admin_store = SimpleNamespace(is_google_admin=verified)
    monkeypatch.setattr(options_module, "ADMIN_B14_MODEL_ID", PRIMARY)
    with TestClient(app, base_url=ORIGIN) as client:
        client.cookies.set(SESSION_COOKIE, create_session_token(
            settings, OTHER_OWNER, canonical_session_id="session_fixture_member"))
        yield client, app.state
    db.close()


def _chat(client, route="/api/chat"):
    payload = {"tier": "max", "messages": [{"role": "user", "content": "hello"}]}
    return client.post(route, json=payload, headers={"Origin": ORIGIN})


def _is_the_existing_refusal(response):
    assert response.status_code == REFUSAL.status_code
    assert response.json() == REFUSAL_BODY
    assert response.json()["error"]["code"] == "conversation_options_unavailable"


@pytest.mark.parametrize("route", ["/api/chat", "/api/chat/stream"])
@pytest.mark.parametrize("catalog", [True, False], ids=["with-options", "without-options"])
def test_unreadable_blocks_refuse_the_turn_before_the_provider(scene, caplog, route, catalog):
    client, state = scene
    if not catalog:
        # A deployment without the conversation catalog resolves the grade in the
        # tier binding instead; the route answers the same refusal.
        state.b14_model_choice_resolver = None
    state.central_model_policy_store = _unreadable()
    with caplog.at_level(logging.WARNING, logger=route_runtime.__name__):
        _is_the_existing_refusal(_chat(client, route))
    assert state.b14_client.calls == []
    assert _only_entry(caplog, exception="RuntimeError")["at"].endswith(":snapshot")


@pytest.mark.parametrize("catalog", [True, False], ids=["with-options", "without-options"])
def test_no_store_and_no_blocks_answer_as_before(scene, catalog):
    client, state = scene
    if not catalog:
        state.b14_model_choice_resolver = None
    state.central_model_policy_store = None
    baseline = _chat(client)
    state.central_model_policy_store = _policy(tier="MAX")
    unblocked = _chat(client)
    assert baseline.status_code == unblocked.status_code
    assert baseline.json()["answer"] == unblocked.json()["answer"] == "answer"
    assert state.b14_client.calls == [PRIMARY, PRIMARY]


@pytest.mark.parametrize("catalog", [True, False], ids=["with-options", "without-options"])
def test_a_readable_block_still_routes_around_the_blocked_model(scene, catalog):
    client, state = scene
    if not catalog:
        state.b14_model_choice_resolver = None
    state.central_model_policy_store = _policy(PRIMARY, tier="MAX")
    assert _chat(client).json()["answer"] == "answer"
    assert state.b14_client.calls == [SECOND]


async def test_the_continue_route_answers_the_same_refusal(monkeypatch):
    async def body(request):
        raise route_runtime.CentralRouteUnavailable(route_runtime.POLICY_UNREADABLE, "unread")

    monkeypatch.setattr(continue_routes, "_api_chat_continue_body", body)
    response = await continue_routes.api_chat_continue(SimpleNamespace())
    assert response.status_code == REFUSAL.status_code
    assert json.loads(response.body) == REFUSAL_BODY


async def test_the_orchestration_route_answers_the_same_refusal(monkeypatch, caplog):
    async def grade_is_max(request, uid, access=None):
        return "max"

    async def no_denial(request, uid, tier):
        return None

    monkeypatch.setattr(options_module, "verified_member_grade", grade_is_max)
    monkeypatch.setattr(orchestration_routes, "_bridge", lambda request: SimpleNamespace(ready=True))
    monkeypatch.setattr(orchestration_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(orchestration_routes, "current_user_id", lambda request: "usr_" + "c" * 32)
    monkeypatch.setattr(orchestration_routes, "selected_grade_denial", no_denial)
    monkeypatch.setattr(route_runtime, "effective_active_route_for", lambda label: ProductTierRoute(
        route_id="max.test.v1", status=ProductRouteStatus.EXECUTABLE, model_family="google",
        provider_id="google", model_id=PRIMARY, upstream_model="fixture",
        credential_mode=ProductCredentialMode.PLATFORM_SECRET_BINDING,
        credential_binding="FIXTURE_KEY", evidence="test",
    ))
    monkeypatch.setattr(route_runtime, "tier_fallback_rosters", lambda: {"max": (PRIMARY, SECOND)})
    provider = SimpleNamespace(calls=[])
    request = Request({"type": "http", "method": "POST", "path": "/api/orchestration",
                       "headers": [(b"content-type", b"application/json")]})
    request.scope["app"] = SimpleNamespace(state=SimpleNamespace(
        orchestration_bridge=SimpleNamespace(ready=True), orchestration_stream_enabled=False,
        model_first_enabled=True, history_store=None, usage_gate_enforced=False, usage_gate=None,
        b14_client=provider, auto_grounding=None, central_model_policy_store=_unreadable(),
        b14_catalog_source="catalog-source", settings=SimpleNamespace(runtime_mode="b14"),
    ))
    request._body = json.dumps(
        {"messages": [{"role": "user", "content": "hello"}], "tier": "max"}).encode("utf-8")
    with caplog.at_level(logging.WARNING, logger=route_runtime.__name__):
        response = await orchestration_routes.api_orchestration(request)
    assert response.status_code == REFUSAL.status_code
    assert json.loads(response.body) == REFUSAL_BODY
    assert provider.calls == []
    assert _only_entry(caplog, exception="RuntimeError")["at"].endswith(":snapshot")

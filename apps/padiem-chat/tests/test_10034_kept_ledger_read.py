"""#10034 — a policy ledger that stops answering stands on its last answer for a short time.

Four reads decide what a request may dispatch: the block policy, the policy revision the
final dispatch guard is built on, the route ledger, and the final dispatch guard's own
policy read at the provider boundary. Each one has four outcomes:

* the store answers: the answer is used;
* the read raises and the same store answered inside the keep time: that answer is used;
* the read raises and the kept answer is too old: refused;
* the read raises and nothing is kept: refused.

A ledger that answers with no row is none of the failures and keeps today's behaviour. The
kept answers belong to one store object in one process, and one HTTP request reads a store
once. Everything here is synthetic: no network, no provider request, no real database.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from app import central_model_pre_dispatch_advice as advice
from app import central_model_route_runtime as route_runtime
from app import final_dispatch_guard_wiring as wiring
from app import kept_ledger_read as kept
from app import owner_model_preview_routes
from app.auth_routes import create_session_token
from app.central_model_final_dispatch_guard import FinalDispatchGuard
from app.request_telemetry import RequestTelemetryMiddleware
from padiem_control_plane.model_assignment_policy import ModelChange, ModelPolicySnapshot
from padiem_control_plane.model_tier_routes import TierRoute, TierRouteSnapshot

SECRET = "acct-secret-9 S-1-5-21-9999999999-8888888888-7777777777-1001"
WORKSPACE = route_runtime.WORKSPACE
USER = "usr_" + "a" * 32
PRIMARY = "fixture/first"
SECOND = "fixture/second"
STATIC = "fixture/static"
MODEL = "test-provider/model-a"
ARMED = (
    ModelChange("central", "MAX", MODEL, "allow"),
    ModelChange("chat", "MAX", MODEL, "allow"),
)
KEEP = kept.KEPT_READ_SECONDS
REFUSED = "refused"
CLOSED = (False, None, "central", route_runtime.POLICY_UNREADABLE, 0)

_REPO_ROOT = Path(__file__).resolve().parents[3]
_SUBPROCESS_SOURCE_PATHS = (
    _REPO_ROOT / "apps" / "padiem-chat",
    _REPO_ROOT / "apps" / "korean-ai-code-agent" / "src",
    _REPO_ROOT / "packages" / "padiem-ai-core",
    _REPO_ROOT / "packages" / "padiem-control-plane",
    _REPO_ROOT / "apps" / "padiem-ai-engine" / "clients" / "python",
)


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    """This process's clock, moved by hand. Every test starts with nothing kept."""
    kept.forget_kept_reads()
    now = [1000.0]
    monkeypatch.setattr(kept, "_now", lambda: now[0])
    yield now
    kept.forget_kept_reads()


class _Ledger:
    """One ledger: gives its answer, or raises while it is stopped. Counts every read."""

    def __init__(self, answer=None):
        self.answer = answer
        self.error = None
        self.reads = 0

    async def snapshot(self, workspace_id):
        self.reads += 1
        if self.error is not None:
            raise self.error
        return self.answer

    def stop(self):
        self.error = RuntimeError(SECRET)

    def resume(self):
        self.error = None


def _policy(*blocked, revision=2):
    return ModelPolicySnapshot(
        WORKSPACE, revision, tuple(ModelChange("chat", "FREE", model_id, "block") for model_id in blocked))


def _routes(*rows, revision=4):
    return TierRouteSnapshot(WORKSPACE, revision, rows)


def _entries(caplog, logger_name):
    """The lines one module left: four fixed fields each, and nothing of the message."""
    entries = []
    for record in caplog.records:
        if record.name != logger_name:
            continue
        message = record.getMessage()
        for leaked in (SECRET, "acct-secret", "S-1-5-21", USER):
            assert leaked not in message
        entry = json.loads(message)
        assert set(entry) == {"event", "stage", "exception", "at"}
        entries.append(entry)
    return entries


async def _blocks(store):
    try:
        return sorted(await route_runtime._blocked_models_from_store(store, "chat", "FREE"))
    except route_runtime.PolicyBlocksUnreadable:
        return REFUSED


async def _route(route_store, policy_store=None):
    resolution, revision = await route_runtime.resolve_tier_route_view_from_stores(
        route_store, policy_store, product="chat", tier="FREE",
        static_primary=STATIC, static_fallback=None)
    return resolution.ok, resolution.model_id, resolution.source, resolution.reason, revision


class _Request:
    """Signed-session request, the same shape the #4483 wiring tests use."""

    def __init__(self):
        class _Settings:
            runtime_mode = "mock"
            auth_mode = "mock"
            session_secret = "x" * 32
            session_max_age_seconds = 7 * 24 * 3600

        class _MemberStore:
            async def runtime_access(self, uid):
                return {"status": "approved", "tier": "max"}

        self.app = SimpleNamespace(state=SimpleNamespace(
            settings=_Settings(), history_store=object(),
            b66_member_admin_store=_MemberStore(),
        ))
        self.cookies = {"padiem_session": create_session_token(
            _Settings(), USER, canonical_session_id="session_test_a")}


class _Catalog:
    async def list_registered_models(self):
        return [{"model_id": MODEL, "b14_enabled": True, "owner_excluded": False,
                 "capabilities": ["chat"]}]

    async def list_selectable_models(self):
        return [{"model_id": MODEL, "name": "Test"}]


async def _guard(store, request=None):
    return await wiring.create_guard_from_request(
        _Request() if request is None else request, MODEL, store, _Catalog(), requested_tier="max")


def test_the_keep_time_is_the_existing_roster_window_and_no_new_number():
    assert kept.KEPT_READ_SECONDS is owner_model_preview_routes._ROSTER_CACHE_TTL_DEFAULT
    assert kept.KEPT_READ_SECONDS <= owner_model_preview_routes._ROSTER_MAX_STALE_SECONDS


# --- the block policy ---------------------------------------------------------------------


async def test_blocks_come_from_the_store_while_it_answers(caplog):
    store = _Ledger(_policy(SECOND))
    with caplog.at_level(logging.WARNING, logger=route_runtime.__name__):
        assert await _blocks(store) == [SECOND]
        store.answer = _policy(PRIMARY, SECOND, revision=3)
        assert await _blocks(store) == [PRIMARY, SECOND]
    assert store.reads == 2
    assert _entries(caplog, route_runtime.__name__) == []


@pytest.mark.parametrize("age", [0.0, KEEP / 2, KEEP - 0.001])
async def test_blocks_stand_on_the_kept_answer_inside_the_keep_time(caplog, clock, age):
    store = _Ledger(_policy(SECOND))
    assert await _blocks(store) == [SECOND]
    store.stop()
    clock[0] += age
    with caplog.at_level(logging.WARNING, logger=route_runtime.__name__):
        assert await _blocks(store) == [SECOND]
    (entry,) = _entries(caplog, route_runtime.__name__)
    assert (entry["event"], entry["stage"], entry["exception"]) == (
        "central_model_route_runtime", "blocked_models_kept", "RuntimeError")
    assert entry["at"].endswith(":snapshot")


@pytest.mark.parametrize("age", [KEEP, KEEP + 0.001, KEEP * 100])
async def test_blocks_are_refused_when_the_kept_answer_is_too_old(caplog, clock, age):
    store = _Ledger(_policy(SECOND))
    assert await _blocks(store) == [SECOND]
    store.stop()
    clock[0] += age
    with caplog.at_level(logging.WARNING, logger=route_runtime.__name__):
        assert await _blocks(store) == REFUSED
    (entry,) = _entries(caplog, route_runtime.__name__)
    assert (entry["stage"], entry["exception"]) == ("blocked_models", "RuntimeError")


async def test_blocks_are_refused_when_nothing_is_kept(caplog):
    store = _Ledger(_policy(SECOND))
    store.stop()
    with caplog.at_level(logging.WARNING, logger=route_runtime.__name__):
        assert await _blocks(store) == REFUSED
    (entry,) = _entries(caplog, route_runtime.__name__)
    assert (entry["stage"], entry["exception"]) == ("blocked_models", "RuntimeError")


async def test_a_store_that_answers_again_replaces_the_kept_answer(clock):
    store = _Ledger(_policy())
    assert await _blocks(store) == []
    store.stop()
    assert await _blocks(store) == []
    store.resume()
    store.answer = _policy(SECOND, revision=3)
    clock[0] += KEEP * 10
    assert await _blocks(store) == [SECOND]
    store.stop()
    clock[0] += KEEP - 0.001
    # The keep time runs from the newest answer, not from the first one.
    assert await _blocks(store) == [SECOND]


async def test_an_answer_that_is_not_a_ledger_is_never_kept():
    store = _Ledger(object())
    assert await _blocks(store) == []
    store.stop()
    assert await _blocks(store) == REFUSED

    store = _Ledger(_policy(SECOND))
    assert await _blocks(store) == [SECOND]
    store.answer = object()
    assert await _blocks(store) == []
    store.stop()
    # The store's last answer was no ledger, so the older ledger answer is gone too.
    assert await _blocks(store) == REFUSED


# --- what a kept answer can get wrong -----------------------------------------------------


async def test_a_block_added_after_the_last_read_is_late_by_less_than_the_keep_time(clock):
    store = _Ledger(_policy())
    assert await _blocks(store) == []
    # The operator adds a block, and the store stops answering before this process reads it.
    store.answer = _policy(SECOND, revision=3)
    store.stop()
    clock[0] += KEEP - 0.001
    assert await _blocks(store) == []          # the kept answer is looser than the ledger
    clock[0] += 0.001
    assert await _blocks(store) == REFUSED     # and stops standing in at the keep time
    store.resume()
    assert await _blocks(store) == [SECOND]


async def test_a_process_that_read_the_block_keeps_applying_it():
    store = _Ledger(_policy(SECOND, revision=3))
    assert await _blocks(store) == [SECOND]
    store.stop()
    assert await _blocks(store) == [SECOND]


async def test_two_stores_in_one_process_never_share_a_kept_answer():
    with_block, without_block, never_read = (
        _Ledger(_policy(SECOND)), _Ledger(_policy()), _Ledger(_policy()))
    assert await _blocks(with_block) == [SECOND]
    assert await _blocks(without_block) == []
    for store in (with_block, without_block, never_read):
        store.stop()
    assert await _blocks(with_block) == [SECOND]
    assert await _blocks(without_block) == []
    assert await _blocks(never_read) == REFUSED


# --- the route ledger ---------------------------------------------------------------------


async def test_the_route_comes_from_the_ledger_while_it_answers(caplog):
    store = _Ledger(_routes(TierRoute("chat", "FREE", PRIMARY, SECOND, True)))
    with caplog.at_level(logging.WARNING, logger=route_runtime.__name__):
        assert await _route(store) == (True, PRIMARY, "central", "allowed", 4)
    assert _entries(caplog, route_runtime.__name__) == []


async def test_a_disabled_grade_stays_disabled_when_the_ledger_stops_answering(caplog, clock):
    store = _Ledger(_routes(TierRoute("chat", "FREE", PRIMARY, None, False), revision=5))
    disabled = (False, None, "central", "central_route_disabled", 5)
    assert await _route(store) == disabled
    store.stop()
    clock[0] += KEEP - 0.001
    with caplog.at_level(logging.WARNING, logger=route_runtime.__name__):
        # Before #10034 this read answered with the static contract: the grade came back on.
        assert await _route(store) == disabled
    (entry,) = _entries(caplog, route_runtime.__name__)
    assert (entry["stage"], entry["exception"]) == ("route_snapshot_kept", "RuntimeError")
    assert entry["at"].endswith(":snapshot")


@pytest.mark.parametrize("age", [KEEP, KEEP * 100])
async def test_the_grade_closes_when_the_kept_route_ledger_is_too_old(caplog, clock, age):
    store = _Ledger(_routes(TierRoute("chat", "FREE", PRIMARY, SECOND, True)))
    assert await _route(store) == (True, PRIMARY, "central", "allowed", 4)
    store.stop()
    clock[0] += age
    with caplog.at_level(logging.WARNING, logger=route_runtime.__name__):
        assert await _route(store) == CLOSED
    (entry,) = _entries(caplog, route_runtime.__name__)
    assert (entry["stage"], entry["exception"]) == ("route_snapshot", "RuntimeError")


async def test_the_grade_closes_when_no_route_ledger_is_kept(caplog):
    store = _Ledger(_routes())
    store.stop()
    with caplog.at_level(logging.WARNING, logger=route_runtime.__name__):
        assert await _route(store) == CLOSED
    (entry,) = _entries(caplog, route_runtime.__name__)
    assert (entry["stage"], entry["exception"]) == ("route_snapshot", "RuntimeError")


async def test_an_argument_mismatch_on_the_route_ledger_closes_the_grade_too(caplog):
    store = SimpleNamespace(snapshot=lambda: None)
    with caplog.at_level(logging.WARNING, logger=route_runtime.__name__):
        assert await _route(store) == CLOSED
    (entry,) = _entries(caplog, route_runtime.__name__)
    assert (entry["stage"], entry["exception"]) == ("route_snapshot", "TypeError")
    assert entry["at"].endswith(":_read_route_snapshot")


@pytest.mark.parametrize("store", [
    None, object(), _Ledger(_routes()),
    _Ledger(_routes(TierRoute("claw", "PRO", PRIMARY, None, False))),
], ids=["no-store", "no-reader", "empty-ledger", "no-row-for-this-grade"])
async def test_a_ledger_with_no_row_still_answers_with_the_static_contract(caplog, store):
    with caplog.at_level(logging.WARNING, logger=route_runtime.__name__):
        assert await _route(store) == (True, STATIC, "static", "allowed", 0)
    assert _entries(caplog, route_runtime.__name__) == []


async def test_no_row_is_an_answer_and_is_kept_like_any_other(clock):
    store = _Ledger(_routes())
    static = (True, STATIC, "static", "allowed", 0)
    assert await _route(store) == static
    store.stop()
    clock[0] += KEEP - 0.001
    assert await _route(store) == static
    clock[0] += 0.001
    assert await _route(store) == CLOSED


async def test_a_readable_block_still_applies_on_a_kept_route_ledger():
    routes = _Ledger(_routes(TierRoute("chat", "FREE", PRIMARY, SECOND, True)))
    policy = _Ledger(_policy(PRIMARY))
    assert await _route(routes, policy) == (True, SECOND, "central", "allowed", 4)
    routes.stop()
    assert await _route(routes, policy) == (True, SECOND, "central", "allowed", 4)


async def test_the_chat_tier_binding_refuses_an_unread_route_ledger():
    routes = _Ledger(_routes())
    routes.stop()
    request = SimpleNamespace(state=SimpleNamespace(), app=SimpleNamespace(state=SimpleNamespace(
        central_model_route_store=routes, central_model_policy_store=None)))
    with pytest.raises(route_runtime.CentralRouteUnavailable):
        async with route_runtime.chat_request_tier_context(request, "free"):
            raise AssertionError("the turn must not start")


# --- the final dispatch guard's policy read -----------------------------------------------


async def test_the_guard_is_built_on_the_revision_the_store_gives(caplog):
    store = _Ledger(ModelPolicySnapshot(WORKSPACE, 3, ARMED))
    with caplog.at_level(logging.WARNING, logger=wiring.__name__):
        guard = await _guard(store)
    assert isinstance(guard, FinalDispatchGuard)
    assert guard._authorized_revision == 3
    assert (await guard.authorize()).allowed is True
    assert _entries(caplog, wiring.__name__) == []


async def test_the_guard_is_built_on_the_kept_revision_inside_the_keep_time(caplog, clock):
    store = _Ledger(ModelPolicySnapshot(WORKSPACE, 3, ARMED))
    assert (await _guard(store))._authorized_revision == 3
    store.stop()
    clock[0] += KEEP - 0.001
    with caplog.at_level(logging.WARNING, logger=wiring.__name__):
        guard = await _guard(store)
    assert isinstance(guard, FinalDispatchGuard)
    assert guard._authorized_revision == 3
    (entry,) = _entries(caplog, wiring.__name__)
    assert (entry["event"], entry["stage"], entry["exception"]) == (
        "final_dispatch_guard_wiring", "policy_snapshot_kept", "RuntimeError")
    # The guard's own read at the provider boundary uses the same kept answer
    # while it is recent, so the dispatch still passes on that revision.
    decision = await guard.authorize()
    assert (decision.allowed, decision.reason, decision.revision) == (True, "allowed", 3)
    (kept_entry,) = _entries(caplog, advice.__name__)
    assert (kept_entry["event"], kept_entry["stage"], kept_entry["exception"]) == (
        "central_model_pre_dispatch_advice", "policy_snapshot_kept", "RuntimeError")


async def test_a_kept_answer_with_no_rule_for_the_product_still_builds_no_guard(clock):
    store = _Ledger(ModelPolicySnapshot(WORKSPACE, 3, ()))
    assert await _guard(store) is None
    store.stop()
    clock[0] += KEEP - 0.001
    assert await _guard(store) is None


@pytest.mark.parametrize("age", [KEEP, KEEP * 100])
async def test_the_guard_denies_when_the_kept_policy_is_too_old(caplog, clock, age):
    store = _Ledger(ModelPolicySnapshot(WORKSPACE, 3, ()))
    assert await _guard(store) is None
    store.stop()
    clock[0] += age
    with caplog.at_level(logging.WARNING, logger=wiring.__name__):
        guard = await _guard(store)
    assert isinstance(guard, FinalDispatchGuard)
    assert guard._authorized_revision is None
    decision = await guard.authorize()
    assert (decision.allowed, decision.reason) == (False, "missing_authorized_revision")
    (entry,) = _entries(caplog, wiring.__name__)
    assert (entry["stage"], entry["exception"]) == ("policy_snapshot", "RuntimeError")


async def test_the_guard_denies_when_no_policy_is_kept(caplog):
    store = _Ledger(ModelPolicySnapshot(WORKSPACE, 3, ARMED))
    store.stop()
    with caplog.at_level(logging.WARNING, logger=wiring.__name__):
        guard = await _guard(store)
    assert guard._authorized_revision is None
    decision = await guard.authorize()
    assert (decision.allowed, decision.reason) == (False, "missing_authorized_revision")
    (entry,) = _entries(caplog, wiring.__name__)
    assert (entry["stage"], entry["exception"]) == ("policy_snapshot", "RuntimeError")


async def test_the_blocks_read_and_the_guard_read_share_one_kept_answer():
    # Both read the same store for the same workspace: an answer one of them got
    # stands in for the other when the store stops.
    store = _Ledger(ModelPolicySnapshot(WORKSPACE, 3, ARMED))
    assert await _blocks(store) == []
    store.stop()
    assert (await _guard(store))._authorized_revision == 3


# --- the final dispatch guard's own policy read at the provider boundary -------------------


async def test_the_dispatch_guard_reads_the_policy_from_the_store_while_it_answers(caplog):
    store = _Ledger(ModelPolicySnapshot(WORKSPACE, 3, ARMED))
    with caplog.at_level(logging.WARNING, logger=advice.__name__):
        guard = await _guard(store)
        decision = await guard.authorize()
    assert (decision.allowed, decision.reason, decision.revision) == (True, "allowed", 3)
    assert store.reads == 2
    assert _entries(caplog, advice.__name__) == []


async def test_the_dispatch_guard_stands_on_the_kept_policy_inside_the_keep_time(caplog, clock):
    store = _Ledger(ModelPolicySnapshot(WORKSPACE, 3, ARMED))
    guard = await _guard(store)
    store.stop()
    clock[0] += KEEP - 0.001
    with caplog.at_level(logging.WARNING, logger=advice.__name__):
        decision = await guard.authorize()
    assert (decision.allowed, decision.reason, decision.revision) == (True, "allowed", 3)
    assert store.reads == 2
    (entry,) = _entries(caplog, advice.__name__)
    assert (entry["event"], entry["stage"], entry["exception"]) == (
        "central_model_pre_dispatch_advice", "policy_snapshot_kept", "RuntimeError")
    assert entry["at"].endswith(":snapshot")


@pytest.mark.parametrize("age", [KEEP, KEEP * 100])
async def test_the_dispatch_guard_denies_when_the_kept_policy_is_too_old(caplog, clock, age):
    store = _Ledger(ModelPolicySnapshot(WORKSPACE, 3, ARMED))
    guard = await _guard(store)
    store.stop()
    clock[0] += age
    with caplog.at_level(logging.WARNING, logger=advice.__name__):
        decision = await guard.authorize()
    assert (decision.allowed, decision.reason) == (False, "model_policy_evaluation_unavailable")
    (entry,) = _entries(caplog, advice.__name__)
    assert (entry["stage"], entry["exception"]) == ("policy_snapshot", "RuntimeError")


async def test_the_dispatch_guard_denies_when_no_policy_is_kept(caplog):
    store = _Ledger(ModelPolicySnapshot(WORKSPACE, 3, ARMED))
    guard = await _guard(store)
    kept.forget_kept_reads()
    store.stop()
    with caplog.at_level(logging.WARNING, logger=advice.__name__):
        decision = await guard.authorize()
    assert (decision.allowed, decision.reason) == (False, "model_policy_evaluation_unavailable")
    (entry,) = _entries(caplog, advice.__name__)
    assert (entry["stage"], entry["exception"]) == ("policy_snapshot", "RuntimeError")


async def test_the_dispatch_guard_reuses_one_policy_read_inside_a_request(caplog):
    store = _Ledger(ModelPolicySnapshot(WORKSPACE, 3, ARMED))
    guard = await _guard(store)
    seen = []

    async def turn(request):
        before = await guard.authorize()
        store.stop()
        after = await guard.authorize()
        seen.append((before.allowed, after.allowed, store.reads))
        return JSONResponse({})

    async def next_turn(request):
        decision = await guard.authorize()
        seen.append((decision.allowed, decision.reason, store.reads))
        return JSONResponse({})

    app = Starlette(
        routes=[Route("/turn", turn), Route("/again", next_turn)],
        middleware=[Middleware(RequestTelemetryMiddleware)],
    )
    with caplog.at_level(logging.WARNING, logger=advice.__name__):
        with TestClient(app) as client:
            assert client.get("/turn").status_code == 200
            assert _entries(caplog, advice.__name__) == []
            assert client.get("/again").status_code == 200
    assert seen == [(True, True, 2), (True, "allowed", 3)]
    (entry,) = _entries(caplog, advice.__name__)
    assert (entry["stage"], entry["exception"]) == ("policy_snapshot_kept", "RuntimeError")


async def test_a_block_added_after_the_dispatch_guard_read_is_late_by_less_than_the_keep_time(clock):
    store = _Ledger(ModelPolicySnapshot(WORKSPACE, 2, ARMED))
    guard = await _guard(store)
    assert (await guard.authorize()).allowed is True
    # The operator adds a block, and the store stops answering before this process reads it.
    store.answer = ModelPolicySnapshot(WORKSPACE, 3, (
        ModelChange("central", "MAX", MODEL, "block"),
        ModelChange("chat", "MAX", MODEL, "allow"),
    ))
    store.stop()
    clock[0] += KEEP - 0.001
    assert (await guard.authorize()).allowed is True   # the kept answer is looser than the ledger
    clock[0] += 0.001
    decision = await guard.authorize()
    assert (decision.allowed, decision.reason) == (False, "model_policy_evaluation_unavailable")
    store.resume()
    decision = await guard.authorize()
    assert (decision.allowed, decision.reason) == (False, "central_blocked")


# --- one request reads a store once -------------------------------------------------------


def _turn_app(policy, routes, seen, monkeypatch, between=lambda: None):
    """A route that makes the three reads of one chat turn, behind the telemetry layer."""
    monkeypatch.setattr(wiring, "_user_id_from_request", lambda request: USER)

    async def turn(request):
        route = await _route(routes, policy)
        between()
        blocks = await _blocks(policy)
        between()
        guard = await _guard(policy, request)
        seen.append((route, blocks, getattr(guard, "_authorized_revision", "no-guard")))
        return JSONResponse({})

    return Starlette(routes=[Route("/turn", turn)], middleware=[Middleware(RequestTelemetryMiddleware)])


def test_one_request_reads_each_store_once_and_the_next_request_reads_again(monkeypatch):
    policy = _Ledger(ModelPolicySnapshot(WORKSPACE, 3, ARMED))
    routes = _Ledger(_routes(TierRoute("chat", "FREE", PRIMARY, SECOND, True)))
    seen = []
    with TestClient(_turn_app(policy, routes, seen, monkeypatch)) as client:
        assert client.get("/turn").status_code == 200
        assert (policy.reads, routes.reads) == (1, 1)
        policy.answer = ModelPolicySnapshot(WORKSPACE, 4, ARMED)
        assert client.get("/turn").status_code == 200
        assert (policy.reads, routes.reads) == (2, 2)
    central = (True, PRIMARY, "central", "allowed", 4)
    assert seen == [(central, [], 3), (central, [], 4)]


def test_a_failed_read_is_tried_once_per_request_and_logged_once(monkeypatch, caplog):
    policy = _Ledger(ModelPolicySnapshot(WORKSPACE, 3, ARMED))
    routes = _Ledger(_routes(TierRoute("chat", "FREE", PRIMARY, SECOND, True)))
    seen = []
    with TestClient(_turn_app(policy, routes, seen, monkeypatch)) as client:
        assert client.get("/turn").status_code == 200
        policy.stop()
        with caplog.at_level(logging.WARNING):
            assert client.get("/turn").status_code == 200
    assert (policy.reads, routes.reads) == (2, 2)
    assert seen[1] == ((True, PRIMARY, "central", "allowed", 4), [], 3)
    assert [entry["stage"] for entry in _entries(caplog, route_runtime.__name__)] == ["blocked_models_kept"]
    assert _entries(caplog, wiring.__name__) == []


def test_reuse_inside_a_request_ends_at_the_keep_time(monkeypatch, clock):
    policy = _Ledger(ModelPolicySnapshot(WORKSPACE, 3, ARMED))
    routes = _Ledger(_routes())
    seen = []

    def a_long_wait():
        clock[0] += KEEP

    with TestClient(_turn_app(policy, routes, seen, monkeypatch, between=a_long_wait)) as client:
        assert client.get("/turn").status_code == 200
    assert policy.reads == 3


async def test_nothing_is_reused_outside_a_request():
    policy = _Ledger(ModelPolicySnapshot(WORKSPACE, 3, ARMED))
    await _blocks(policy)
    await _blocks(policy)
    await _guard(policy)
    assert policy.reads == 3


# --- worker processes ---------------------------------------------------------------------

_WORKER = r'''
import asyncio, json, sys
from pathlib import Path
from app import central_model_route_runtime as route_runtime
from app import kept_ledger_read as kept
from padiem_control_plane.model_assignment_policy import ModelChange, ModelPolicySnapshot

ledger, outage = Path(sys.argv[1]), Path(sys.argv[2])
clock = [0.0]
kept._now = lambda: clock[0]


class SharedLedger:
    """Every worker process reads the same file, the way workers share one database."""

    async def snapshot(self, workspace_id):
        if outage.exists():
            raise RuntimeError("the ledger does not answer")
        stored = json.loads(ledger.read_bytes().decode("utf-8"))
        return ModelPolicySnapshot(workspace_id, stored["revision"], tuple(
            ModelChange("chat", "FREE", model_id, "block") for model_id in stored["blocked"]))


store = SharedLedger()


async def read():
    try:
        return sorted(await route_runtime._blocked_models_from_store(store, "chat", "FREE"))
    except route_runtime.PolicyBlocksUnreadable:
        return "refused"


print("ready", flush=True)
for line in sys.stdin:
    command = line.split()
    if command[0] == "read":
        print(json.dumps(asyncio.run(read())), flush=True)
    elif command[0] == "wait":
        clock[0] += float(command[1])
        print("ok", flush=True)
'''


class _Worker:
    """One worker process. It answers one line for each line it is sent."""

    def __init__(self, folder, name, ledger, outage):
        env = os.environ.copy()
        existing = env.get("PYTHONPATH")
        env["PYTHONPATH"] = os.pathsep.join(str(path) for path in _SUBPROCESS_SOURCE_PATHS) + (
            os.pathsep + existing if existing else "")
        self._errors_path = folder / f"{name}.err"
        self._errors = self._errors_path.open("w", encoding="utf-8")
        self._process = subprocess.Popen(
            [sys.executable, "-c", _WORKER, str(ledger), str(outage)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self._errors,
            text=True, encoding="utf-8", env=env)

    def _line(self):
        line = self._process.stdout.readline()
        assert line, self._errors_path.read_bytes().decode("utf-8", errors="replace")
        return line.strip()

    def started(self):
        assert self._line() == "ready"

    def ask(self, command):
        self._process.stdin.write(command + "\n")
        self._process.stdin.flush()
        return self._line()

    def read_result(self):
        return json.loads(self.ask("read"))

    def close(self):
        self._process.stdin.close()
        self._process.wait(timeout=60)
        self._process.stdout.close()
        self._errors.close()


def test_worker_processes_never_mix_their_kept_answers(tmp_path):
    ledger, outage = tmp_path / "ledger.json", tmp_path / "outage"
    workers = [_Worker(tmp_path, name, ledger, outage) for name in ("first", "second", "third")]
    first, second, third = workers
    try:
        for worker in workers:
            worker.started()
        ledger.write_text(json.dumps({"revision": 1, "blocked": []}), encoding="utf-8")
        assert first.read_result() == []
        # The operator adds a block. Only the second process reads the ledger after it.
        ledger.write_text(json.dumps({"revision": 2, "blocked": [SECOND]}), encoding="utf-8")
        assert second.read_result() == [SECOND]
        outage.write_text("", encoding="utf-8")
        # Each process stands on what it read itself.
        assert first.read_result() == []            # its own older answer: the late block
        assert second.read_result() == [SECOND]     # never the first process's older answer
        assert third.read_result() == REFUSED       # it read nothing and borrows nothing
        # Each process counts its own keep time.
        assert first.ask(f"wait {KEEP}") == "ok"
        assert first.read_result() == REFUSED
        assert second.read_result() == [SECOND]
        outage.unlink()
        assert first.read_result() == [SECOND]
        assert third.read_result() == [SECOND]
    finally:
        for worker in workers:
            worker.close()

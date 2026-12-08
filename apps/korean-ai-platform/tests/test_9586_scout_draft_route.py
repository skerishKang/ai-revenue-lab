"""#9586 scout_draft contract: route resolution, rank advance, key binding, real-route preparation. Split from test_9586_scout_draft.py (#9347); test bodies unchanged.
"""
from __future__ import annotations

import asyncio
import json
import logging

import httpx
import pytest
from starlette.testclient import TestClient

from app.factory import create_app
from app.pilot import scout_draft as contract
from app.pilot.scout_draft import (
    InMemoryScoutCache,
    InMemoryScoutLedger,
    ScoutDraftService,
    ScoutModel,
    public_scout_context,
    validate_model_draft,
)
import app.pilot.scout_draft_runtime as scout_runtime
import app.pilot.tier_fallback as tier_fallback
from app.local_runtime import SCOUT_CLIENT_KEY_BINDING, credential_binding_names
from app.pilot.scout_draft_runtime import (
    SCOUT_STORE_PATH_ENV,
    FormalFreeScoutClient,
    SqliteScoutStore,
)
from app.pilot.router_core import RouteDecision

from _scout_draft_support import (  # noqa: E402
    FAKE_SECRET,
    GOOD,
    REQUEST,
    FakeModel,
    _FakeUpstreamError,
    _PLAT_SSE_OK,
    _capturing_handler,
    _collect_plat,
    _decision,
    _decision_with_provider,
    _empty_stream,
    _ok_stream,
    _patch_free_route,
    _plat_stream,
    _plat_wire,
    _typed_stream,
    real_request_scope,
    req,
    service_for,
)


@pytest.mark.asyncio
async def test_scout_late_first_byte_succeeds_within_deadline(monkeypatch):
    """#9591 follow-up: a scout completion whose provider answers late (but
    inside the deadline) succeeds on the first rank — the completed lane
    waits for the whole draft instead of cutting at the streaming bound."""
    from app.pilot.b14_timeout_policy import first_byte_bound_is_attempt_total

    seen = []

    def late_call(**kwargs):
        seen.append(first_byte_bound_is_attempt_total())
        return _ok_stream(json.dumps(GOOD, ensure_ascii=False), delay=0.02)

    def fake_resolve(model_id, product_tier="free"):
        return _decision("free-primary-placeholder", ["free-fallback-placeholder"])

    monkeypatch.setattr(scout_runtime, "resolve_manual_route", fake_resolve, raising=False)
    import app.pilot.router_core as router_core
    monkeypatch.setattr(router_core, "resolve_manual_route", fake_resolve)
    monkeypatch.setattr(tier_fallback, "effective_tier_default", lambda: "free-primary-placeholder")

    client = FormalFreeScoutClient(caller=late_call)
    text = await client.complete(system="draft", user="{}")
    assert json.loads(text)["title"] == GOOD["title"]
    assert client.last_rank == 1
    # Scout runs on the completed lane; the gateway marks every completed
    # attempt attempt-total (#9591 (b)). Direct client calls in isolation
    # keep the default False — the mark is the gateway's, proved in
    # test_7156. Here we only pin that the late answer still completes.
    assert seen == [False]


@pytest.mark.asyncio
async def test_scout_fast_error_advances_immediately(monkeypatch):
    """A fast failure on the first rank advances at once to the next rank."""
    calls = []

    def fake_call(**kwargs):
        calls.append(kwargs["model_id"])
        if len(calls) == 1:
            raise RuntimeError("busy")
        return _ok_stream(json.dumps(GOOD, ensure_ascii=False))

    def fake_resolve(model_id, product_tier="free"):
        return _decision("free-primary-placeholder", ["free-fallback-placeholder"])

    monkeypatch.setattr(scout_runtime, "resolve_manual_route", fake_resolve, raising=False)
    import app.pilot.router_core as router_core
    monkeypatch.setattr(router_core, "resolve_manual_route", fake_resolve)
    monkeypatch.setattr(tier_fallback, "effective_tier_default", lambda: "free-primary-placeholder")

    client = FormalFreeScoutClient(caller=fake_call)
    text = await client.complete(system="draft", user="{}")
    assert json.loads(text)["title"] == GOOD["title"]
    assert calls == ["free-primary-placeholder", "free-fallback-placeholder"]
    assert client.last_rank == 2


@pytest.mark.asyncio
async def test_primary_failure_advances_to_second_rank(monkeypatch):
    calls = []

    def fake_call(**kwargs):
        calls.append(kwargs["model_id"])
        if len(calls) == 1:
            raise RuntimeError("busy")
        return _ok_stream(json.dumps(GOOD, ensure_ascii=False))

    def fake_resolve(model_id, product_tier="free"):
        return _decision("free-primary-placeholder", ["free-fallback-placeholder"])

    monkeypatch.setattr(scout_runtime, "resolve_manual_route", fake_resolve, raising=False)
    import app.pilot.router_core as router_core
    monkeypatch.setattr(router_core, "resolve_manual_route", fake_resolve)
    monkeypatch.setattr(tier_fallback, "effective_tier_default", lambda: "free-primary-placeholder")

    client = FormalFreeScoutClient(caller=fake_call)
    text = await client.complete(system="draft", user="{}")
    assert json.loads(text)["title"] == GOOD["title"]
    assert calls == ["free-primary-placeholder", "free-fallback-placeholder"]
    assert client.last_rank == 2
    assert [a["outcome"] for a in client.last_attempts] == ["error", "success"]


@pytest.mark.asyncio
async def test_registry_reorder_moves_scout(monkeypatch):
    import app.pilot.router_core as router_core

    seen = []

    def fake_call(**kwargs):
        seen.append(kwargs["model_id"])
        return _ok_stream(json.dumps(GOOD, ensure_ascii=False))

    def fake_resolve(model_id, product_tier="free"):
        primary, *rest = ("swapped-placeholder", "original-placeholder")
        return _decision(model_id, rest)

    monkeypatch.setattr(router_core, "resolve_manual_route", fake_resolve)
    monkeypatch.setattr(tier_fallback, "effective_tier_default", lambda: "swapped-placeholder")

    client = FormalFreeScoutClient(caller=fake_call)
    await client.complete(system="draft", user="{}")
    assert seen == ["swapped-placeholder"]
    assert client.last_rank == 1


def test_route_requires_dedicated_lovetree_app_key(monkeypatch):
    monkeypatch.setenv("PADIEM_LOVETREE_SCOUT_CLIENT_KEY", FAKE_SECRET)
    app = create_app()
    fake = FakeModel(GOOD)
    app.state.scout_draft_service = ScoutDraftService(
        ScoutModel(fake.complete), InMemoryScoutCache(), InMemoryScoutLedger()
    )
    client = TestClient(app)
    answer = client.post(
        "/api/pilot/v1/tasks/scout_draft", json=REQUEST,
        headers={"x-padiem-app-id": "chat", "x-padiem-app-key": FAKE_SECRET},
    )
    assert answer.status_code == 401
    answer = client.post("/api/pilot/v1/tasks/scout_draft", json=REQUEST)
    assert answer.status_code == 401
    answer = client.post(
        "/api/pilot/v1/tasks/scout_draft", json=REQUEST,
        headers={"x-padiem-app-id": "lovetree", "x-padiem-app-key": FAKE_SECRET},
    )
    assert answer.status_code == 200
    assert answer.json()["status"] == "ok"
    assert len(fake.calls) == 1


def test_scout_client_key_binding_is_registered():
    assert SCOUT_CLIENT_KEY_BINDING in credential_binding_names()


def test_binding_removal_is_caught(monkeypatch):
    import app.local_runtime as local_runtime

    monkeypatch.setattr(local_runtime, "SCOUT_CLIENT_KEY_BINDING", "PADIEM_UNUSED_BINDING_XYZ")
    assert "PADIEM_LOVETREE_SCOUT_CLIENT_KEY" not in credential_binding_names()


def test_route_closed_without_client_key(monkeypatch):
    monkeypatch.delenv("PADIEM_LOVETREE_SCOUT_CLIENT_KEY", raising=False)
    app = create_app()
    answer = TestClient(app).post(
        "/api/pilot/v1/tasks/scout_draft", json=REQUEST,
        headers={"x-padiem-app-id": "lovetree", "x-padiem-app-key": FAKE_SECRET},
    )
    assert answer.status_code == 503
    assert answer.json()["error"]["code"] == "scout_client_key_unconfigured"


@pytest.mark.asyncio
async def test_real_route_answers_primary_when_secrets_prepared(real_request_scope):
    calls = []

    def fake_call(**kwargs):
        calls.append(kwargs["model_id"])
        return _ok_stream(json.dumps(GOOD, ensure_ascii=False))

    client = FormalFreeScoutClient(caller=fake_call)
    text = await client.complete(system="draft", user="{}")
    assert json.loads(text)["title"] == GOOD["title"]
    assert calls == [real_request_scope["primary_id"]]
    assert client.last_rank == 1


@pytest.mark.asyncio
async def test_real_route_falls_to_second_when_primary_call_fails(real_request_scope):
    calls = []

    def fake_call(**kwargs):
        calls.append(kwargs["model_id"])
        if len(calls) == 1:
            raise RuntimeError("busy")
        return _ok_stream(json.dumps(GOOD, ensure_ascii=False))

    client = FormalFreeScoutClient(caller=fake_call)
    text = await client.complete(system="draft", user="{}")
    assert json.loads(text)["title"] == GOOD["title"]
    assert calls == [real_request_scope["primary_id"], real_request_scope["fallback_id"]]
    assert client.last_rank == 2


@pytest.mark.asyncio
async def test_without_preparation_real_route_refuses(real_request_scope, monkeypatch):
    """Mutation: drop the ensure_route_secrets call and the real route must refuse."""
    from app.pilot import scout_draft_runtime as runtime

    async def _noop(*args, **kwargs):
        return None

    import app.pilot.platform_secrets as platform_secrets
    monkeypatch.setattr(platform_secrets, "ensure_route_secrets", _noop)

    def fake_call(**kwargs):
        raise AssertionError("provider call must not happen without preparation")

    client = FormalFreeScoutClient(caller=fake_call)
    with pytest.raises(Exception):
        await client.complete(system="draft", user="{}")


@pytest.mark.asyncio
async def test_first_byte_timeout_advances_to_second_rank(monkeypatch):
    calls = []
    def fake_call(**kwargs):
        calls.append(kwargs['model_id'])
        if len(calls) == 1:
            return _ok_stream(json.dumps(GOOD, ensure_ascii=False), delay=5.0)
        return _ok_stream(json.dumps(GOOD, ensure_ascii=False))
    def fake_resolve(model_id, product_tier="free"):
        return _decision("free-primary-placeholder", ["free-fallback-placeholder"])
    monkeypatch.setattr(scout_runtime, "resolve_manual_route", fake_resolve, raising=False)
    import app.pilot.router_core as router_core
    monkeypatch.setattr(router_core, "resolve_manual_route", fake_resolve)
    monkeypatch.setattr(tier_fallback, "effective_tier_default", lambda: "free-primary-placeholder")
    client = FormalFreeScoutClient(caller=fake_call, first_byte_seconds=0.05, budget_seconds=6.0)
    text = await client.complete(system="draft", user="{}")
    assert json.loads(text)["title"] == GOOD["title"]
    assert calls == ["free-primary-placeholder", "free-fallback-placeholder"]
    assert client.last_rank == 2
    assert client.last_attempts[0]["outcome"] == "timeout"
    assert client.last_attempts[1]["outcome"] == "success"


@pytest.mark.asyncio
async def test_empty_reply_advances_immediately(monkeypatch):
    calls = []
    def fake_call(**kwargs):
        calls.append(kwargs['model_id'])
        if len(calls) == 1:
            return _empty_stream()
        return _ok_stream(json.dumps(GOOD, ensure_ascii=False))
    def fake_resolve(model_id, product_tier="free"):
        return _decision("free-primary-placeholder", ["free-fallback-placeholder"])
    monkeypatch.setattr(scout_runtime, "resolve_manual_route", fake_resolve, raising=False)
    import app.pilot.router_core as router_core
    monkeypatch.setattr(router_core, "resolve_manual_route", fake_resolve)
    monkeypatch.setattr(tier_fallback, "effective_tier_default", lambda: "free-primary-placeholder")
    client = FormalFreeScoutClient(caller=fake_call, first_byte_seconds=10.0, budget_seconds=40.0)
    text = await client.complete(system="draft", user="{}")
    assert json.loads(text)["title"] == GOOD["title"]
    assert client.last_rank == 2
    assert client.last_attempts[0]["outcome"] == "empty"


@pytest.mark.asyncio
async def test_all_slow_ranks_exhaust_budget_as_unavailable(monkeypatch):
    def fake_call(**kwargs):
        return _ok_stream(json.dumps(GOOD, ensure_ascii=False), delay=5.0)
    def fake_resolve(model_id, product_tier="free"):
        return _decision("free-primary-placeholder", ["free-fallback-placeholder"])
    monkeypatch.setattr(scout_runtime, "resolve_manual_route", fake_resolve, raising=False)
    import app.pilot.router_core as router_core
    monkeypatch.setattr(router_core, "resolve_manual_route", fake_resolve)
    monkeypatch.setattr(tier_fallback, "effective_tier_default", lambda: "free-primary-placeholder")
    client = FormalFreeScoutClient(caller=fake_call, first_byte_seconds=0.05, budget_seconds=0.2)
    import time as _time
    started = _time.time()
    try:
        await client.complete(system="draft", user="{}")
        raise AssertionError("must be unavailable")
    except contract.ScoutModelUnavailable:
        pass
    assert _time.time() - started < 2.0
    assert [a["outcome"] for a in client.last_attempts] == ["timeout", "timeout"]
    assert client.last_rank is None


@pytest.mark.asyncio
async def test_normal_first_rank_success_records_rank_one(monkeypatch):
    def fake_call(**kwargs):
        return _ok_stream(json.dumps(GOOD, ensure_ascii=False))
    def fake_resolve(model_id, product_tier="free"):
        return _decision("free-primary-placeholder", ["free-fallback-placeholder"])
    monkeypatch.setattr(scout_runtime, "resolve_manual_route", fake_resolve, raising=False)
    import app.pilot.router_core as router_core
    monkeypatch.setattr(router_core, "resolve_manual_route", fake_resolve)
    monkeypatch.setattr(tier_fallback, "effective_tier_default", lambda: "free-primary-placeholder")
    client = FormalFreeScoutClient(caller=fake_call)
    text = await client.complete(system="draft", user="{}")
    assert json.loads(text)["title"] == GOOD["title"]
    assert client.last_rank == 1
    assert client.last_attempts == [{"rank": 1, "outcome": "success", "first_token_ms": client.last_attempts[0]["first_token_ms"], "elapsed_ms": client.last_attempts[0]["elapsed_ms"]}]


def test_scout_uses_streaming_not_completed_lane():
    import inspect
    src = inspect.getsource(FormalFreeScoutClient.complete)
    assert "stream_platform_chat_completions" in src
    assert "call_platform_chat_completions" not in src
    assert "final_completed_attempt" not in src


def test_extract_json_from_fenced_and_prose():
    good = json.dumps(GOOD, ensure_ascii=False)
    fence = chr(96) * 3
    assert contract.extract_first_json_object(fence + 'json' + chr(10) + good + chr(10) + fence) == good
    assert contract.extract_first_json_object('Here is the draft: ' + good + ' thanks') == good
    assert contract.extract_first_json_object('no object here') is None
    assert contract.extract_first_json_object('{"title": "a{b}c", "x": {"y": 1}} tail') == '{"title": "a{b}c", "x": {"y": 1}}'


@pytest.mark.asyncio
async def test_fenced_json_reply_is_accepted(monkeypatch):
    calls = []
    def fake_call(**kwargs):
        calls.append(kwargs['model_id'])
        fenced = chr(96)*3 + 'json' + chr(10) + json.dumps(GOOD, ensure_ascii=False) + chr(10) + chr(96)*3
        return _ok_stream(fenced)
    def fake_resolve(model_id, product_tier="free"):
        return _decision("free-primary-placeholder", ["free-fallback-placeholder"])
    monkeypatch.setattr(scout_runtime, "resolve_manual_route", fake_resolve, raising=False)
    import app.pilot.router_core as router_core
    monkeypatch.setattr(router_core, "resolve_manual_route", fake_resolve)
    monkeypatch.setattr(tier_fallback, "effective_tier_default", lambda: "free-primary-placeholder")
    client = FormalFreeScoutClient(caller=fake_call)
    text = await client.complete(system="draft", user="{}")
    assert json.loads(text)["title"] == GOOD["title"]
    assert client.last_rank == 1
    assert client.last_attempts[0]["outcome"] == "success"


@pytest.mark.asyncio
async def test_schema_wrong_json_is_rejected(monkeypatch):
    calls = []
    def fake_call(**kwargs):
        calls.append(kwargs['model_id'])
        if len(calls) == 1:
            return _ok_stream(json.dumps({"wrong": True}))
        return _ok_stream(json.dumps(GOOD, ensure_ascii=False))
    def fake_resolve(model_id, product_tier="free"):
        return _decision("free-primary-placeholder", ["free-fallback-placeholder"])
    monkeypatch.setattr(scout_runtime, "resolve_manual_route", fake_resolve, raising=False)
    import app.pilot.router_core as router_core
    monkeypatch.setattr(router_core, "resolve_manual_route", fake_resolve)
    monkeypatch.setattr(tier_fallback, "effective_tier_default", lambda: "free-primary-placeholder")
    client = FormalFreeScoutClient(caller=fake_call)
    text = await client.complete(system="draft", user="{}")
    # first rank bad_json advances; second rank succeeds
    assert json.loads(text)["title"] == GOOD["title"]
    assert client.last_attempts[0]["outcome"] == "bad_json"

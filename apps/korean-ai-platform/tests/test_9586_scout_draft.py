"""#9586 scout_draft contract. Every model response is fake; no live API call."""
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

REQUEST = {
    "video": {"id": "video-public-001", "title": "공개 영상 제목", "channel": "공개 채널"},
    "tag_candidates": [
        {"key": "singer-a", "type": "singer", "label": "가수"},
        {"key": "song-b", "type": "song", "label": "노래"},
    ],
    "tag_catalog_version": "catalog-v3",
    "emotion_choices": ["밝음", "차분함"],
    "locale": "ko",
}
GOOD = {
    "title": "초안 제목",
    "tags": [{"key": "singer-a", "confidence": 0.9}],
    "new_tag_suggestions": ["신규 후보"],
    "emotions": ["밝음"],
}
FAKE_SECRET = "client-only-fake-secret-never-a-real-key-0123456789"

def _ok_stream(text: str, delay: float = 0.0):
    """Async-generator stand-in for the streaming provider call."""
    from app.pilot.stream_types import StreamEvent

    async def gen():
        if delay:
            await asyncio.sleep(delay)
        yield StreamEvent(delta_content=text)
        yield StreamEvent(done=True)

    return gen()


def _empty_stream():
    from app.pilot.stream_types import StreamEvent

    async def gen():
        yield StreamEvent(done=True)

    return gen()


def req(**changes):
    value = dict(REQUEST)
    value.update(changes)
    return value


class FakeModel:
    def __init__(self, result):
        self.result = result
        self.calls = []

    async def complete(self, *, system, user):
        self.calls.append({"system": system, "user": user})
        if isinstance(self.result, Exception):
            raise self.result
        return self.result if isinstance(self.result, str) else json.dumps(self.result)


def service_for(result, *, deadline=8.0):
    fake = FakeModel(result)
    cache, ledger = InMemoryScoutCache(), InMemoryScoutLedger()
    service = ScoutDraftService(ScoutModel(fake.complete), cache, ledger, deadline_seconds=deadline)
    return service, fake, cache, ledger


@pytest.mark.asyncio
async def test_candidate_outside_keys_and_shape_excess_are_dropped():
    fake = GOOD | {
        "title": "가" * 81,
        "tags": [
            {"key": "not-in-catalog", "confidence": "high"},
            {"key": "singer-a", "confidence": 0.9},
            {"key": "song-b", "confidence": "unknown"},
            {"key": "singer-a"},
        ],
        "new_tag_suggestions": ["하나", "둘", "셋", "넷"],
        "emotions": ["밝음", "외부", "차분함"],
        "unlisted_secret": "remove-me",
    }
    result = validate_model_draft(fake, REQUEST)
    assert result["status"] == "partial"
    assert len(result["title"]) == 80
    assert result["tags"][0]["confidence"] == "high"
    # 알 수 없는 확신 값은 추측해 중·하로 낮추지 않고 꼬리표를 제외한다.
    assert [row["key"] for row in result["tags"]] == ["singer-a"]
    assert result["new_tag_suggestions"] == ["하나", "둘", "셋"]
    assert result["emotions"] == ["밝음", "차분함"]
    assert "unlisted_secret" not in result


@pytest.mark.asyncio
async def test_malformed_model_json_is_unavailable_and_bad_shape_is_partial():
    service, _, _, _ = service_for("not-json")
    result = await service.draft(REQUEST)
    assert result["status"] == "unavailable"
    service, _, _, _ = service_for({"title": None, "tags": "wrong"})
    partial = await service.draft(REQUEST)
    assert partial["status"] == "partial"
    assert partial["title"] == REQUEST["video"]["title"]
    assert partial["tags"] == []


@pytest.mark.asyncio
async def test_slow_reply_returns_unavailable_but_background_stores_for_next_request():
    fake = FakeModel(GOOD)

    async def slow(*, system, user):
        fake.calls.append({"system": system, "user": user})
        await asyncio.sleep(0.03)
        return json.dumps(GOOD)

    cache, ledger = InMemoryScoutCache(), InMemoryScoutLedger()
    service = ScoutDraftService(ScoutModel(slow), cache, ledger, deadline_seconds=0.001)
    early = await service.draft(REQUEST)
    assert early["status"] == "unavailable"
    assert cache.values == {}
    await asyncio.sleep(0.06)
    later = await service.draft(REQUEST)
    assert later["status"] == "ok"
    assert len(fake.calls) == 1
    key = (REQUEST["video"]["id"], REQUEST["tag_catalog_version"], REQUEST["locale"])
    assert cache.values[key]["title"] == GOOD["title"]
    await service.draft(req(tag_catalog_version="catalog-v4"))
    assert len(fake.calls) == 2


@pytest.mark.asyncio
async def test_ledger_is_lovetree_scout_only_with_duration_and_no_user_quota():
    service, _, _, ledger = service_for(GOOD)
    result = await service.draft(REQUEST)
    assert result["status"] == "ok"
    assert len(ledger.rows) == 1
    row = ledger.rows[0]
    assert row["app_id"] == "lovetree"
    assert row["task"] == "scout_draft"
    assert row["outcome"] == "ok"
    assert row["elapsed_ms"] >= 0
    assert row["rank"] is None
    assert set(row) == {"app_id", "task", "outcome", "elapsed_ms", "rank", "attempts"}


@pytest.mark.asyncio
async def test_prompt_has_only_public_metadata_and_no_private_values():
    service, fake, _, _ = service_for(GOOD)
    await service.draft(REQUEST)
    assert len(fake.calls) == 1
    context = json.loads(fake.calls[0]["user"])
    assert context == public_scout_context(REQUEST)
    assert REQUEST["video"]["id"] not in fake.calls[0]["user"]
    assert FAKE_SECRET not in fake.calls[0]["user"]
    assert FAKE_SECRET not in fake.calls[0]["system"]
    with pytest.raises(contract.ScoutRequestError):
        await service.draft(req(private_note="개인 메모"))
    assert len(fake.calls) == 1


def test_no_save_or_edit_window_exists():
    service_routes = [r for r in create_app().router.routes
                      if "scout_draft" in getattr(r, "path", "")]
    assert len(service_routes) == 1
    assert service_routes[0].path == "/api/pilot/v1/tasks/scout_draft"
    assert service_routes[0].methods == {"POST"}
    methods = [name for name in dir(ScoutDraftService) if not name.startswith("_")]
    assert methods == ["draft"]


@pytest.mark.asyncio
async def test_format_validation_off_mutation_is_caught(monkeypatch):
    def disabled(raw, request):
        return raw

    monkeypatch.setattr(contract, "validate_model_draft", disabled)
    fake = FakeModel(GOOD | {"status": "ok", "tags": [{"key": "candidate-outside"}]})
    service = ScoutDraftService(ScoutModel(fake.complete), InMemoryScoutCache(), InMemoryScoutLedger())
    mutated = await service.draft(REQUEST)
    with pytest.raises(AssertionError):
        assert mutated["tags"][0]["key"] in {row["key"] for row in REQUEST["tag_candidates"]}


def _decision(primary_id, fallback_ids):
    """A resolved free route: primary plus its eligible fallbacks (fake ids)."""
    return RouteDecision(
        route_mode="manual",
        selected_provider="fake-provider",
        selected_model=primary_id,
        selected_upstream_model=f"up-{primary_id}",
        selected_route_id=f"platform:{primary_id}",
        reason_codes=["manual_selection"],
        fallback_allowed=bool(fallback_ids),
        eligible_fallback=[
            {
                "model_id": fid,
                "upstream_model": f"up-{fid}",
                "provider": "fake-provider",
                "platform_provider_id": "fake-provider",
                "route_id": f"platform:{fid}",
                "reason": "owner_selected_tier_fallback",
            }
            for fid in fallback_ids
        ],
        excluded_candidates=[],
        credential_available=True,
        credential_status="key_available",
        evidence_status="resolved_not_called",
        request_id="b14req_fake",
        provider_mode="live",
        credential_source="platform_secret",
        platform_provider_id="fake-provider",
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


@pytest.mark.asyncio
async def test_dedicated_sql_store_reuses_draft_and_separates_calls(tmp_path):
    path = tmp_path / "lovetree-scout-ledger.sqlite3"
    store = SqliteScoutStore(str(path))
    service = ScoutDraftService(ScoutModel(FakeModel(GOOD).complete), store, store)
    answer = await service.draft(REQUEST)
    assert answer["status"] == "ok"
    assert store.conn.execute("SELECT COUNT(*) FROM lovetree_scout_cache").fetchone()[0] == 1
    row = store.conn.execute("SELECT app_id,task,outcome,rank FROM lovetree_scout_calls").fetchone()
    assert tuple(row) == ("lovetree", "scout_draft", "ok", None)
    assert "padiem_mcp_audit" not in {
        row[0] for row in store.conn.execute("SELECT name FROM sqlite_master")
    }
    store.close()


@pytest.mark.asyncio
async def test_concurrent_same_cache_key_shares_one_background_calculation():
    started = asyncio.Event()
    release = asyncio.Event()
    calls = 0

    async def held_complete(*, system, user):
        nonlocal calls
        calls += 1
        started.set()
        await release.wait()
        return json.dumps(GOOD)

    service = ScoutDraftService(
        ScoutModel(held_complete), InMemoryScoutCache(), InMemoryScoutLedger(),
        deadline_seconds=0.05,
    )
    tasks = [asyncio.create_task(service.draft(REQUEST)) for _ in range(5)]
    await asyncio.wait_for(started.wait(), timeout=1)
    release.set()
    results = await asyncio.gather(*tasks)
    assert calls == 1
    assert [result["status"] for result in results] == ["ok"] * 5
    assert service._inflight == {}


@pytest.mark.asyncio
async def test_background_cap_rejects_immediately_then_recovers_after_completion():
    hold = asyncio.Event()
    calls = []

    async def held_complete(*, system, user):
        calls.append(1)
        await hold.wait()
        return json.dumps(GOOD)

    service = ScoutDraftService(
        ScoutModel(held_complete), InMemoryScoutCache(), InMemoryScoutLedger(),
        deadline_seconds=0.05, max_background_jobs=2,
    )
    first = req(video={**REQUEST["video"], "id": "video-001"})
    second = req(video={**REQUEST["video"], "id": "video-002"})
    third = req(video={**REQUEST["video"], "id": "video-003"})
    tasks = [
        asyncio.create_task(service.draft(first)),
        asyncio.create_task(service.draft(second)),
    ]
    await asyncio.sleep(0.02)
    rejected = await service.draft(third)
    assert rejected["status"] == "unavailable"
    assert len(calls) == 2
    assert third["video"]["id"] not in {key[0] for key in service._inflight}
    hold.set()
    completed = await asyncio.gather(*tasks)
    assert [result["status"] for result in completed] == ["ok", "ok"]
    assert service._inflight == {}
    again = await service.draft(third)
    assert again["status"] == "ok"
    assert len(calls) == 3


@pytest.mark.asyncio
async def test_disabling_key_sharing_is_caught(monkeypatch):
    async def generate(self, request):
        system, user = contract.render_public_prompt(request)
        text = await self.complete(system=system, user=user)
        return contract.validate_model_draft(json.loads(text), request)

    monkeypatch.setattr(ScoutModel, "generate", generate)
    started = asyncio.Event()
    release = asyncio.Event()
    calls = 0

    async def held_complete(*, system, user):
        nonlocal calls
        calls += 1
        started.set()
        await release.wait()
        return json.dumps(GOOD)

    service = ScoutDraftService(
        ScoutModel(held_complete), InMemoryScoutCache(), InMemoryScoutLedger(),
        deadline_seconds=0.05,
    )
    # 변이: 진행 중 표를 읽지 못하게 해 같은 열쇠도 매번 새 계산을 시작시킨다.
    class _NoShare(dict):
        def get(self, key, default=None):
            return default

    service._inflight = _NoShare()
    tasks = [asyncio.create_task(service.draft(REQUEST)) for _ in range(3)]
    await asyncio.wait_for(started.wait(), timeout=1)
    release.set()
    await asyncio.gather(*tasks)
    with pytest.raises(AssertionError):
        assert calls == 1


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


# --- #9586c: real route + credential preparation (no faked router) ---

import os as _os

_FAKE_FREE_SECRET = "synthetic-free-secret-value-9586"
_FAKE_FALLBACK_SECRET = "synthetic-fallback-secret-value-9586"


def _real_free_bindings():
    from app.pilot.model_registry_file import read_registry
    from app.pilot.tier_fallback import effective_tier_default, effective_tier_fallback

    document = read_registry()
    primary_id = effective_tier_default()
    assert primary_id, "fixture document must declare a free primary"
    fallbacks = list(effective_tier_fallback().get("free", ()))
    assert fallbacks, "fixture document must declare free fallbacks"

    def binding_of(model_id):
        row = next(m for m in document["models"] if m["id"] == model_id)
        return document["providers"][row["provider_id"]]["credential_binding_name"]

    return primary_id, binding_of(primary_id), fallbacks[0], binding_of(fallbacks[0])


@pytest.fixture()
def real_request_scope(tmp_path, monkeypatch):
    """Bind the fixture free bindings to fake secret files under tmp_path.

    Uses the real LocalEnv shape: collect handles from binding names, bind
    them as the request scope, and let ensure_route_secrets load them.
    Secret values are synthetic and never leave the temp directory.
    """
    from types import SimpleNamespace

    from app.local_runtime import LocalEnv
    from app.pilot.worker_env import bind_request_env, collect_request_bindings, reset_request_env

    primary_id, primary_binding, fallback_id, fallback_binding = _real_free_bindings()
    secret_dir = tmp_path / "secrets"
    secret_dir.mkdir()
    for binding, value in ((primary_binding, _FAKE_FREE_SECRET), (fallback_binding, _FAKE_FALLBACK_SECRET)):
        path = secret_dir / binding
        path.write_text(value, encoding="utf-8")
        try:
            path.chmod(0o600)
        except OSError:
            pass
    monkeypatch.setenv("B14_SECRET_DIR", str(secret_dir))
    for binding in (primary_binding, fallback_binding):
        monkeypatch.delenv(binding, raising=False)

    env = LocalEnv((primary_binding, fallback_binding), None)
    handles = collect_request_bindings(env, (primary_binding, fallback_binding))
    assert set(handles) == {primary_binding, fallback_binding}
    token = bind_request_env(handles, host_files=True)
    try:
        yield {
            "primary_id": primary_id,
            "primary_binding": primary_binding,
            "fallback_id": fallback_id,
            "fallback_binding": fallback_binding,
            "secret_dir": secret_dir,
        }
    finally:
        reset_request_env(token)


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


# --- #9586 follow-up: failure-cause logs, bad-JSON shape, ledger wiring ---


class _FakeUpstreamError(Exception):
    """Structured upstream error; its message must never reach the log."""

    def __init__(self):
        super().__init__("PROVIDER_BODY_SENTINEL must-not-log")
        self.code = "upstream_rate_limited"
        self.upstream_status = 429
        self.status_code = 502


def _decision_with_provider(provider_id, primary_id="free-primary-placeholder", fallback_ids=()):
    return RouteDecision(
        route_mode="manual",
        selected_provider="fake-provider",
        selected_model=primary_id,
        selected_upstream_model=f"up-{primary_id}",
        selected_route_id=f"platform:{primary_id}",
        reason_codes=["manual_selection"],
        fallback_allowed=bool(fallback_ids),
        eligible_fallback=[
            {
                "model_id": fid,
                "upstream_model": f"up-{fid}",
                "provider": "fake-provider",
                "platform_provider_id": provider_id,
                "route_id": f"platform:{fid}",
                "reason": "owner_selected_tier_fallback",
            }
            for fid in fallback_ids
        ],
        excluded_candidates=[],
        credential_available=True,
        credential_status="key_available",
        evidence_status="resolved_not_called",
        request_id="b14req_fake",
        provider_mode="live",
        credential_source="platform_secret",
        platform_provider_id=provider_id,
    )


def _patch_free_route(monkeypatch, decision):
    def fake_resolve(model_id, product_tier="free"):
        return decision

    monkeypatch.setattr(scout_runtime, "resolve_manual_route", fake_resolve, raising=False)
    import app.pilot.router_core as router_core
    monkeypatch.setattr(router_core, "resolve_manual_route", fake_resolve)
    monkeypatch.setattr(tier_fallback, "effective_tier_default", lambda: decision.selected_model)


def _typed_stream(text, *, finish_reason=None, completion_tokens=None, reasoning_tokens=None):
    from app.pilot.stream_types import StreamEvent, StreamUsage

    usage = None
    if completion_tokens is not None or reasoning_tokens is not None:
        usage = StreamUsage(
            prompt_tokens=1,
            completion_tokens=completion_tokens,
            reasoning_tokens=reasoning_tokens,
            total_tokens=completion_tokens + 1 if completion_tokens is not None else None,
        )

    async def gen():
        yield StreamEvent(
            delta_content=text,
            finish_reason=finish_reason,
            usage=usage,
        )
        yield StreamEvent(done=True, finish_reason=finish_reason)

    return gen()


@pytest.mark.asyncio
async def test_attempt_failures_log_error_kind_status_elapsed_without_body(monkeypatch, caplog):
    from app.pilot.errors import UpstreamTimeout

    _patch_free_route(monkeypatch, _decision_with_provider(
        "fake-provider", fallback_ids=["free-fallback-1", "free-fallback-2"]))
    calls = []

    def fake_call(**kwargs):
        calls.append(kwargs["model_id"])
        if len(calls) == 1:
            raise _FakeUpstreamError()
        if len(calls) == 2:
            raise UpstreamTimeout(timeout_reason="first_byte", timeout_phase="read")
        return _ok_stream(json.dumps(GOOD, ensure_ascii=False))

    client = FormalFreeScoutClient(caller=fake_call)
    with caplog.at_level(logging.WARNING):
        text = await client.complete(system="draft", user="{}")
    assert json.loads(text)["title"] == GOOD["title"]
    assert client.last_rank == 3
    first, second = client.last_attempts[0], client.last_attempts[1]
    assert first["outcome"] == "error"
    assert first["error_type"] == "_FakeUpstreamError"
    assert first["error_code"] == "upstream_rate_limited"
    assert first["http_status"] == 429
    assert first["elapsed_ms"] >= 0
    assert second["error_type"] == "UpstreamTimeout"
    assert second["error_code"] == "upstream_timeout"
    assert second["error_reason"] == "first_byte"
    assert second["http_status"] == 504
    assert "scout_attempt rank=1 outcome=error" in caplog.text
    assert "error_type=_FakeUpstreamError" in caplog.text
    assert "http_status=429" in caplog.text
    assert "error_code=upstream_timeout" in caplog.text
    assert "http_status=504" in caplog.text
    assert "PROVIDER_BODY_SENTINEL" not in caplog.text


@pytest.mark.asyncio
async def test_every_failure_path_leaves_a_warning_line(monkeypatch, caplog):
    _patch_free_route(monkeypatch, _decision_with_provider(
        "fake-provider", fallback_ids=["free-fallback-1"]))

    def always_fail(**kwargs):
        raise RuntimeError("busy-secret-sentinel")

    client = FormalFreeScoutClient(caller=always_fail)
    with caplog.at_level(logging.WARNING):
        with pytest.raises(contract.ScoutModelUnavailable):
            await client.complete(system="draft", user="{}")
    assert caplog.text.count("scout_attempt rank=") == 2
    assert "scout_route_failed outcome=unavailable" in caplog.text
    assert "busy-secret-sentinel" not in caplog.text
    assert client.last_rank is None
    assert [a["outcome"] for a in client.last_attempts] == ["error", "error"]


@pytest.mark.asyncio
async def test_route_resolution_failure_logs_and_becomes_unavailable(monkeypatch, caplog):
    import app.pilot.router_core as router_core

    def failing_resolve(model_id, product_tier="free"):
        raise RuntimeError("resolve-secret-sentinel")

    monkeypatch.setattr(router_core, "resolve_manual_route", failing_resolve)
    monkeypatch.setattr(tier_fallback, "effective_tier_default",
                        lambda: "free-primary-placeholder")

    def fake_call(**kwargs):
        raise AssertionError("provider call must not happen")

    client = FormalFreeScoutClient(caller=fake_call)
    with caplog.at_level(logging.WARNING):
        with pytest.raises(contract.ScoutModelUnavailable):
            await client.complete(system="draft", user="{}")
    assert "scout_route_failed outcome=error error_type=RuntimeError" in caplog.text
    assert "resolve-secret-sentinel" not in caplog.text
    assert client.last_attempts == []


@pytest.mark.asyncio
async def test_no_candidate_logs_route_failure(monkeypatch, caplog):
    monkeypatch.setattr(tier_fallback, "effective_tier_default", lambda: "")

    def fake_call(**kwargs):
        raise AssertionError("provider call must not happen")

    client = FormalFreeScoutClient(caller=fake_call)
    with caplog.at_level(logging.WARNING):
        with pytest.raises(contract.ScoutModelUnavailable):
            await client.complete(system="draft", user="{}")
    assert "scout_route_failed outcome=no_candidate" in caplog.text


@pytest.mark.asyncio
async def test_cancelled_attempt_logs_before_propagating(monkeypatch, caplog):
    _patch_free_route(monkeypatch, _decision_with_provider("fake-provider"))
    started = asyncio.Event()

    def hanging_call(**kwargs):
        async def gen():
            started.set()
            await asyncio.sleep(30)
            yield  # pragma: no cover - cancelled long before this

        return gen()

    client = FormalFreeScoutClient(caller=hanging_call)
    task = asyncio.create_task(client.complete(system="draft", user="{}"))
    await asyncio.wait_for(started.wait(), timeout=2)
    with caplog.at_level(logging.WARNING):
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert "scout_attempt rank=1 outcome=error" in caplog.text
    assert "error_type=CancelledError" in caplog.text


@pytest.mark.asyncio
async def test_bad_json_shape_log_has_shape_only_and_truncation_guess(monkeypatch, caplog):
    _patch_free_route(monkeypatch, _decision_with_provider(
        "fake-provider", fallback_ids=["free-fallback-1", "free-fallback-2"]))
    calls = []
    prose = "BODY_SENTINEL_DO_NOT_LOG prose without any object"

    def fake_call(**kwargs):
        calls.append(kwargs["model_id"])
        if len(calls) == 1:
            return _typed_stream('{"title":"x"', finish_reason="length",
                                 completion_tokens=826, reasoning_tokens=819)
        if len(calls) == 2:
            return _typed_stream(prose)
        return _ok_stream(json.dumps(GOOD, ensure_ascii=False))

    client = FormalFreeScoutClient(caller=fake_call)
    with caplog.at_level(logging.WARNING):
        text = await client.complete(system="draft", user="{}")
    assert json.loads(text)["title"] == GOOD["title"]
    assert client.last_rank == 3
    first = client.last_attempts[0]
    assert first["outcome"] == "bad_json"
    assert first["chars"] == len('{"title":"x"')
    assert first["starts_with_brace"] is True
    assert first["has_code_fence"] is False
    assert first["has_balanced_object"] is False
    assert first["finish_reason"] == "length"
    assert first["completion_tokens"] == 826
    assert first["reasoning_tokens"] == 819
    assert first["truncated"] is True
    second = client.last_attempts[1]
    assert second["starts_with_brace"] is False
    assert second["reasoning_tokens"] is None
    assert second["truncated"] is False
    assert caplog.text.count("scout_bad_json_shape rank=") == 2
    assert "finish_reason=length" in caplog.text
    assert "reasoning_tokens=819" in caplog.text
    assert "reasoning_tokens=none" in caplog.text
    assert "truncated=True" in caplog.text
    assert "BODY_SENTINEL_DO_NOT_LOG" not in caplog.text


@pytest.mark.asyncio
async def test_truncated_json_is_bad_json_and_complete_json_passes(monkeypatch):
    _patch_free_route(monkeypatch, _decision_with_provider(
        "fake-provider", fallback_ids=["free-fallback-1"]))
    full = json.dumps(GOOD, ensure_ascii=False)
    calls = []

    def fake_call(**kwargs):
        calls.append(kwargs["model_id"])
        if len(calls) == 1:
            return _typed_stream(full[:40], finish_reason="length")
        return _ok_stream(full)

    client = FormalFreeScoutClient(caller=fake_call)
    text = await client.complete(system="draft", user="{}")
    assert json.loads(text)["title"] == GOOD["title"]
    assert client.last_attempts[0]["outcome"] == "bad_json"
    assert client.last_attempts[0]["truncated"] is True
    assert client.last_attempts[1]["outcome"] == "success"
    assert client.last_rank == 2


@pytest.mark.asyncio
async def test_sqlite_ledger_attempt_columns_and_rank_are_filled(tmp_path, monkeypatch):
    from app.pilot.errors import UpstreamTimeout

    _patch_free_route(monkeypatch, _decision_with_provider(
        "fake-provider", fallback_ids=["free-fallback-1"]))
    calls = []

    def fake_call(**kwargs):
        calls.append(kwargs["model_id"])
        if len(calls) == 1:
            raise UpstreamTimeout(timeout_reason="first_byte", timeout_phase="read")
        return _ok_stream(json.dumps(GOOD, ensure_ascii=False))

    store = SqliteScoutStore(str(tmp_path / "lovetree.sqlite3"))
    try:
        client = FormalFreeScoutClient(caller=fake_call)
        service = ScoutDraftService(ScoutModel(client.complete), store, store)
        answer = await service.draft(REQUEST)
        assert answer["status"] == "ok"
        rows = store.conn.execute(
            "SELECT outcome,rank,attempt_rank,attempt_outcome,first_token_ms,"
            "attempt_elapsed_ms FROM lovetree_scout_calls ORDER BY id"
        ).fetchall()
        assert len(rows) == 2
        assert tuple(rows[0])[:4] == ("ok", 2, 1, "error")
        assert rows[0][4] is None
        assert rows[0][5] is not None and rows[0][5] >= 0
        assert tuple(rows[1])[:4] == ("ok", 2, 2, "success")
        assert rows[1][4] is not None and rows[1][4] >= 0
        assert rows[1][5] is not None and rows[1][5] >= 0
    finally:
        store.close()


@pytest.mark.asyncio
async def test_inmemory_ledger_rank_and_attempts_are_filled(monkeypatch):
    _patch_free_route(monkeypatch, _decision_with_provider(
        "fake-provider", fallback_ids=["free-fallback-1"]))
    calls = []

    def fake_call(**kwargs):
        calls.append(kwargs["model_id"])
        if len(calls) == 1:
            raise RuntimeError("busy")
        return _ok_stream(json.dumps(GOOD, ensure_ascii=False))

    cache, ledger = InMemoryScoutCache(), InMemoryScoutLedger()
    client = FormalFreeScoutClient(caller=fake_call)
    service = ScoutDraftService(ScoutModel(client.complete), cache, ledger)
    answer = await service.draft(REQUEST)
    assert answer["status"] == "ok"
    assert len(ledger.rows) == 1
    row = ledger.rows[0]
    assert row["rank"] == 2
    assert [a["rank"] for a in row["attempts"]] == [1, 2]
    assert [a["outcome"] for a in row["attempts"]] == ["error", "success"]


def test_scout_max_output_tokens_raised_to_1500():
    assert scout_runtime.SCOUT_MAX_OUTPUT_TOKENS == 1500


@pytest.mark.asyncio
@pytest.mark.parametrize("provider_id,json_mode", [
    ("tokenrouter", True),
    ("openrouter", True),
    ("kilo", True),
    ("google", False),
    ("sophea", False),
    ("some-other-provider", False),
])
async def test_json_mode_sent_only_to_documented_providers(monkeypatch, provider_id, json_mode):
    _patch_free_route(monkeypatch, _decision_with_provider(provider_id))
    seen = []

    def fake_call(**kwargs):
        seen.append(kwargs)
        return _ok_stream(json.dumps(GOOD, ensure_ascii=False))

    client = FormalFreeScoutClient(caller=fake_call)
    text = await client.complete(system="draft", user="{}")
    assert json.loads(text)["title"] == GOOD["title"]
    assert seen[0]["max_tokens"] == 1500
    if json_mode:
        assert seen[0]["response_format"] == {"type": "json_object"}
    else:
        assert "response_format" not in seen[0]
    assert client.last_rank == 1


# --- platform wire: json_object field, omission, and rejection retry ---

_PLAT_SSE_OK = (
    b'data: {"id":"r1","model":"m",'
    b'"choices":[{"index":0,"delta":{"content":"ok"},"finish_reason":null}]}\n\n'
    b'data: [DONE]\n\n'
)


class _PlatSpec:
    base_origin = "https://upstream.invalid"
    credential_binding_name = "TEST_CREDENTIAL_BINDING"


async def _plat_no_secret(name: str | None = None) -> None:
    return None


def _plat_wire(monkeypatch, handler):
    from app.pilot import platform as plat

    monkeypatch.setattr(plat, "_require_spec", lambda provider_id: _PlatSpec())
    monkeypatch.setattr(plat, "_provider_mode", lambda: "live")
    monkeypatch.setattr(plat, "_require_owner_allowed_live_model", lambda *a, **k: None)
    monkeypatch.setattr(
        plat, "_request_headers",
        lambda spec, model_id=None: {"Content-Type": "application/json"},
    )
    monkeypatch.setattr("app.pilot.worker_env.load_request_secret", _plat_no_secret)
    return httpx.MockTransport(handler)


def _plat_stream(transport, **extra):
    from app.pilot import platform as plat

    return plat.stream_platform_chat_completions(
        model_id="test-model",
        upstream_model="test-upstream",
        provider="test-provider",
        platform_provider_id="test-route",
        messages=[{"role": "user", "content": "hi"}],
        transport=transport,
        **extra,
    )


async def _collect_plat(agen):
    collected = []
    async for event in agen:
        collected.append(event)
    return collected


def test_platform_stream_sends_json_object_when_requested(monkeypatch):
    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(200, content=_PLAT_SSE_OK,
                              headers={"content-type": "text/event-stream"})

    events = asyncio.run(_collect_plat(_plat_stream(
        _plat_wire(monkeypatch, handler),
        response_format={"type": "json_object"},
    )))
    assert bodies[0]["response_format"] == {"type": "json_object"}
    assert any(event.delta_content == "ok" for event in events)


def test_platform_stream_omits_field_when_not_requested(monkeypatch):
    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(200, content=_PLAT_SSE_OK,
                              headers={"content-type": "text/event-stream"})

    asyncio.run(_collect_plat(_plat_stream(_plat_wire(monkeypatch, handler))))
    assert "response_format" not in bodies[0]


def test_platform_stream_retries_without_field_when_endpoint_rejects_it(monkeypatch, caplog):
    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        if len(bodies) == 1:
            return httpx.Response(
                400, content=b'{"error":"Unsupported parameter: response_format"}',
                headers={"content-type": "application/json"},
            )
        return httpx.Response(200, content=_PLAT_SSE_OK,
                              headers={"content-type": "text/event-stream"})

    with caplog.at_level(logging.WARNING):
        events = asyncio.run(_collect_plat(_plat_stream(
            _plat_wire(monkeypatch, handler),
            response_format={"type": "json_object"},
        )))
    assert len(bodies) == 2
    assert bodies[0]["response_format"] == {"type": "json_object"}
    assert "response_format" not in bodies[1]
    assert any(event.delta_content == "ok" for event in events)
    assert "response_format_rejected" in caplog.text


def test_platform_stream_rejects_non_json_object_format_before_network(monkeypatch):
    from app.pilot.errors import InvalidRequest

    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, content=_PLAT_SSE_OK,
                              headers={"content-type": "text/event-stream"})

    with pytest.raises(InvalidRequest):
        asyncio.run(_collect_plat(_plat_stream(
            _plat_wire(monkeypatch, handler),
            response_format={"type": "json_schema"},
        )))
    assert calls == []


@pytest.mark.asyncio
async def test_ledger_snapshot_mutation_is_caught(monkeypatch):
    """변이: ScoutModel.generate가 클라이언트의 순위·시도를 스냅샷하지 않으면
    장부 배선 시험(rank == 2)이 실패해야 한다."""
    async def generate_no_snapshot(self, request):
        system, user = contract.render_public_prompt(request)
        text = await self.complete(system=system, user=user)
        candidate = contract.extract_first_json_object(text)
        return contract.validate_model_draft(json.loads(candidate), request)

    monkeypatch.setattr(ScoutModel, "generate", generate_no_snapshot)
    _patch_free_route(monkeypatch, _decision_with_provider(
        "fake-provider", fallback_ids=["free-fallback-1"]))
    calls = []

    def fake_call(**kwargs):
        calls.append(kwargs["model_id"])
        if len(calls) == 1:
            raise RuntimeError("busy")
        return _ok_stream(json.dumps(GOOD, ensure_ascii=False))

    cache, ledger = InMemoryScoutCache(), InMemoryScoutLedger()
    client = FormalFreeScoutClient(caller=fake_call)
    service = ScoutDraftService(ScoutModel(client.complete), cache, ledger)
    answer = await service.draft(REQUEST)
    assert answer["status"] == "ok"
    assert client.last_rank == 2
    with pytest.raises(AssertionError):
        assert ledger.rows[0]["rank"] == 2


# --- #9586 follow-up: scout depth off, chat depth unchanged, reasoning tokens ---


@pytest.mark.asyncio
async def test_scout_call_sends_no_reasoning_field_to_the_platform_lane(monkeypatch):
    from app.pilot.conversation_policy import WireDepth

    _patch_free_route(monkeypatch, _decision_with_provider("fake-provider"))
    seen = []

    def fake_call(**kwargs):
        seen.append(kwargs)
        return _ok_stream(json.dumps(GOOD, ensure_ascii=False))

    client = FormalFreeScoutClient(caller=fake_call)
    await client.complete(system="draft", user="{}")
    assert seen[0]["conversation_depth"] == WireDepth()
    assert seen[0]["conversation_depth"].effort is None
    assert seen[0]["conversation_depth"].level is None
    assert seen[0]["conversation_depth"].budget is None


def _capturing_handler(store):
    def handler(request):
        store.append(json.loads(request.content))
        return httpx.Response(200, content=_PLAT_SSE_OK,
                              headers={"content-type": "text/event-stream"})
    return handler


def test_scout_sends_no_reasoning_field_while_chat_path_keeps_policy_default(monkeypatch):
    """같은 모델 정책(high)이라도 스카우트는 추론 필드를 보내지 않고, 깊이
    없는 호출은 정책 기본값(high)을 그대로 보낸다. Chat 경로의 기본값은
    바뀌지 않는다."""
    from app.pilot import reasoning_policy as policy
    from app.pilot.conversation_policy import WireDepth

    monkeypatch.setattr(policy, "reasoning_effort_for_model", lambda model_id: "high")
    scout_bodies: list[dict] = []
    asyncio.run(_collect_plat(_plat_stream(
        _plat_wire(monkeypatch, _capturing_handler(scout_bodies)),
        conversation_depth=WireDepth(),
    )))
    assert "reasoning_effort" not in scout_bodies[0]
    assert "extra_body" not in scout_bodies[0]

    chat_bodies: list[dict] = []
    asyncio.run(_collect_plat(_plat_stream(
        _plat_wire(monkeypatch, _capturing_handler(chat_bodies)),
    )))
    assert chat_bodies[0]["reasoning_effort"] == "high"


def test_depth_off_effort_rejected_by_name_retries_once_without_it(monkeypatch, caplog):
    from app.pilot.conversation_policy import WireDepth

    bodies: list[dict] = []

    def handler(request):
        body = json.loads(request.content)
        bodies.append(body)
        if "reasoning_effort" in body:
            return httpx.Response(
                400, content=b'{"error":"reasoning_effort is not supported"}',
                headers={"content-type": "application/json"},
            )
        return httpx.Response(200, content=_PLAT_SSE_OK,
                              headers={"content-type": "text/event-stream"})

    with caplog.at_level(logging.WARNING):
        events = asyncio.run(_collect_plat(_plat_stream(
            _plat_wire(monkeypatch, handler),
            conversation_depth=WireDepth(effort="none"),
        )))
    assert len(bodies) == 2
    assert bodies[0]["reasoning_effort"] == "none"
    assert "reasoning_effort" not in bodies[1]
    assert any(event.delta_content == "ok" for event in events)
    assert "reasoning_effort_rejected" in caplog.text


def test_usage_parser_reads_top_level_and_details_reasoning_tokens():
    from app.pilot.stream_types import _usage_from_payload

    top = _usage_from_payload({"completion_tokens": 826, "reasoning_tokens": 819})
    assert top is not None and top.reasoning_tokens == 819
    both = _usage_from_payload({
        "completion_tokens": 826,
        "reasoning_tokens": 819,
        "completion_tokens_details": {"reasoning_tokens": 700},
    })
    assert both is not None and both.reasoning_tokens == 700
    plain = _usage_from_payload({"completion_tokens": 10})
    assert plain is not None and plain.reasoning_tokens is None


def test_unnamed_400_with_reasoning_field_retried_once_without_it(monkeypatch, caplog):
    from app.pilot.conversation_policy import WireDepth

    bodies: list[dict] = []

    def handler(request):
        body = json.loads(request.content)
        bodies.append(body)
        if "reasoning_effort" in body:
            return httpx.Response(
                400, content=b'{"error":"invalid request"}',
                headers={"content-type": "application/json"},
            )
        return httpx.Response(200, content=_PLAT_SSE_OK,
                              headers={"content-type": "text/event-stream"})

    with caplog.at_level(logging.WARNING):
        events = asyncio.run(_collect_plat(_plat_stream(
            _plat_wire(monkeypatch, handler),
            conversation_depth=WireDepth(effort="none"),
        )))
    assert len(bodies) == 2
    assert bodies[0]["reasoning_effort"] == "none"
    assert "reasoning_effort" not in bodies[1]
    assert any(event.delta_content == "ok" for event in events)
    assert "reasoning_effort_rejected" in caplog.text


def test_unnamed_400_retry_happens_only_once(monkeypatch):
    from app.pilot.conversation_policy import WireDepth
    from app.pilot.errors import PilotError

    bodies: list[dict] = []

    def handler(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(
            400, content=b'{"error":"invalid request"}',
            headers={"content-type": "application/json"},
        )

    with pytest.raises(PilotError):
        asyncio.run(_collect_plat(_plat_stream(
            _plat_wire(monkeypatch, handler),
            conversation_depth=WireDepth(effort="none"),
        )))
    assert len(bodies) == 2
    assert "reasoning_effort" in bodies[0]
    assert "reasoning_effort" not in bodies[1]


def test_unnamed_429_with_reasoning_field_is_not_retried(monkeypatch):
    from app.pilot.conversation_policy import WireDepth
    from app.pilot.errors import PilotError

    bodies: list[dict] = []

    def handler(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(
            429, content=b'{"error":"busy"}',
            headers={"content-type": "application/json"},
        )

    with pytest.raises(PilotError):
        asyncio.run(_collect_plat(_plat_stream(
            _plat_wire(monkeypatch, handler),
            conversation_depth=WireDepth(effort="none"),
        )))
    assert len(bodies) == 1


def test_bad_json_truncation_boundary_follows_raised_limit():
    below = scout_runtime._bad_json_shape('{"title":"x"', None, "stop", 1499)
    at_limit = scout_runtime._bad_json_shape('{"title":"x"', None, "stop", 1500)
    assert below["truncated"] is False
    assert at_limit["truncated"] is True


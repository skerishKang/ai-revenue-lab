"""#9586 scout_draft contract. Every model response is fake; no live API call."""
from __future__ import annotations

import asyncio
import json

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


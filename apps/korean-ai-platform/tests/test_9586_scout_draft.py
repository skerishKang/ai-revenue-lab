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
from app.pilot.scout_draft_runtime import (
    FreeModelScoutClient,
    SCOUT_STORE_PATH_ENV,
    SqliteScoutStore,
)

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
    assert set(row) == {"app_id", "task", "outcome", "elapsed_ms"}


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


@pytest.mark.asyncio
async def test_congested_free_route_falls_back_exactly_once():
    calls = []

    def transport(request):
        model = json.loads(request.content)["model"]
        calls.append(model)
        if len(calls) == 1:
            return httpx.Response(503, json={"error": "busy"})
        return httpx.Response(200, json={
            "choices": [{"message": {"content": json.dumps(GOOD, ensure_ascii=False)}}]
        })

    client = FreeModelScoutClient(
        completion_url="https://free-upstream.example.test/v1/chat/completions",
        api_key="fake-only-never-live",
        models=("free-primary-placeholder", "free-fallback-placeholder"),
        transport=httpx.MockTransport(transport),
    )
    text = await client.complete(system="draft", user="{}")
    assert json.loads(text)["title"] == GOOD["title"]
    assert calls == ["free-primary-placeholder", "free-fallback-placeholder"]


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
    row = store.conn.execute("SELECT app_id,task,outcome FROM lovetree_scout_calls").fetchone()
    assert tuple(row) == ("lovetree", "scout_draft", "ok")
    assert "padiem_mcp_audit" not in {
        row[0] for row in store.conn.execute("SELECT name FROM sqlite_master")
    }
    store.close()

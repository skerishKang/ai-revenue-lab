"""#9586 step 2: per-video draft reuse (B14 cache).

Same reuse key: the second request returns the stored ok draft with no
model call. A different candidate list, emotion list, locale, catalog
version, video metadata or prompt version misses. Only ok drafts are
stored; entries expire after the retention bound and the oldest are
evicted past the item cap. Every model response here is fake.
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest
from starlette.testclient import TestClient

from app.factory import create_app
from app.local_runtime import SqliteLedger
from app.pilot import scout_draft as contract
from app.pilot.scout_draft import (
    InMemoryScoutCache,
    InMemoryScoutLedger,
    ScoutDraftService,
    ScoutModel,
)
from app.pilot.scout_draft_runtime import (
    D1ScoutReuseStore,
    SqliteScoutStore,
)

from _scout_draft_support import FAKE_SECRET, GOOD, REQUEST, FakeModel, req


class _Clock:
    def __init__(self):
        self.now = datetime(2026, 12, 10, tzinfo=timezone.utc)

    def __call__(self):
        return self.now

    def advance(self, *, days=0, seconds=0):
        self.now += timedelta(days=days, seconds=seconds)


def _service(fake=None, cache=None, ledger=None, **kwargs):
    fake = fake or FakeModel(GOOD)
    cache = cache or InMemoryScoutCache()
    ledger = ledger or InMemoryScoutLedger()
    service = ScoutDraftService(ScoutModel(fake.complete), cache, ledger, **kwargs)
    return service, fake, cache, ledger


def _post(client, body):
    return client.post(
        "/api/pilot/v1/tasks/scout_draft", json=body,
        headers={"x-padiem-app-id": "lovetree", "x-padiem-app-key": FAKE_SECRET},
    )


@pytest.mark.asyncio
async def test_second_same_key_reuses_without_model_call():
    service, fake, _cache, ledger = _service()
    first = await service.draft(REQUEST)
    assert first["status"] == "ok"
    assert "reused" not in first
    second = await service.draft(REQUEST)
    assert second["status"] == "ok"
    assert second["reused"] is True
    assert second["title"] == first["title"]
    assert len(fake.calls) == 1
    assert [row["reused"] for row in ledger.rows] == [False, True]


@pytest.mark.asyncio
async def test_route_second_same_key_is_reused_true(monkeypatch):
    monkeypatch.setenv("PADIEM_LOVETREE_SCOUT_CLIENT_KEY", FAKE_SECRET)
    service, fake, _cache, _ledger = _service()
    app = create_app()
    app.state.scout_draft_service = service
    client = TestClient(app)
    first = _post(client, REQUEST)
    assert first.status_code == 200
    assert "reused" not in first.json()
    second = _post(client, REQUEST)
    assert second.status_code == 200
    body = second.json()
    assert body["reused"] is True
    assert body["status"] == "ok"
    assert body["title"] == GOOD["title"]
    assert len(fake.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("changed", [
    req(tag_candidates=[{"key": "singer-a", "type": "singer", "label": "다른 라벨"}]),
    req(emotion_choices=["밝음"]),
    req(locale="en"),
    req(tag_catalog_version="catalog-v4"),
    req(video={**REQUEST["video"], "title": "다른 제목"}),
    req(video={**REQUEST["video"], "channel": "다른 채널"}),
])
async def test_any_key_material_difference_misses(changed):
    service, fake, _cache, _ledger = _service()
    await service.draft(REQUEST)
    again = await service.draft(changed)
    assert again["status"] == "ok"
    assert "reused" not in again
    assert len(fake.calls) == 2


@pytest.mark.asyncio
async def test_prompt_version_difference_misses(monkeypatch):
    service, fake, _cache, _ledger = _service()
    await service.draft(REQUEST)
    monkeypatch.setattr(contract, "SCOUT_DRAFT_PROMPT_VERSION", "scout-draft-prompt-v999")
    again = await service.draft(REQUEST)
    assert "reused" not in again
    assert len(fake.calls) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("result,status", [
    ({"title": None, "tags": "wrong"}, "partial"),
    ("not-json", "unavailable"),
])
async def test_non_ok_drafts_are_never_stored(result, status):
    fake = FakeModel(result)
    service, fake, cache, _ledger = _service(fake=fake)
    first = await service.draft(REQUEST)
    assert first["status"] == status
    second = await service.draft(REQUEST)
    assert second["status"] == status
    assert "reused" not in second
    assert len(fake.calls) == 2
    assert cache.values == {}


@pytest.mark.asyncio
async def test_expired_entry_is_not_reused():
    clock = _Clock()
    cache = InMemoryScoutCache(now_factory=clock)
    service, fake, _cache, _ledger = _service(cache=cache)
    await service.draft(REQUEST)
    clock.advance(days=29)
    still = await service.draft(REQUEST)
    assert still["reused"] is True
    assert len(fake.calls) == 1
    clock.advance(days=2)
    again = await service.draft(REQUEST)
    assert "reused" not in again
    assert len(fake.calls) == 2


@pytest.mark.asyncio
async def test_switch_off_always_calls_the_model():
    service, fake, _cache, ledger = _service(reuse_enabled=False)
    await service.draft(REQUEST)
    again = await service.draft(REQUEST)
    assert "reused" not in again
    assert len(fake.calls) == 2
    assert [row["reused"] for row in ledger.rows] == [False, False]


@pytest.mark.parametrize("raw,enabled", [
    ("0", False), ("false", False), ("OFF", False), ("no", False),
    ("1", True), ("true", True), ("", True),
])
def test_reuse_switch_parsing(monkeypatch, raw, enabled):
    monkeypatch.setenv(contract.SCOUT_REUSE_ENABLED_ENV, raw)
    assert contract.scout_reuse_enabled() is enabled


@pytest.mark.asyncio
async def test_env_switch_off_disables_reuse(monkeypatch):
    monkeypatch.setenv(contract.SCOUT_REUSE_ENABLED_ENV, "0")
    service, fake, _cache, _ledger = _service()
    await service.draft(REQUEST)
    again = await service.draft(REQUEST)
    assert "reused" not in again
    assert len(fake.calls) == 2


@pytest.mark.asyncio
async def test_concurrent_same_key_shares_once_and_stores_once():
    started = asyncio.Event()
    release = asyncio.Event()
    calls = 0

    async def held_complete(*, system, user):
        nonlocal calls
        calls += 1
        started.set()
        await release.wait()
        return json.dumps(GOOD)

    cache = InMemoryScoutCache()
    service = ScoutDraftService(
        ScoutModel(held_complete), cache, InMemoryScoutLedger(), deadline_seconds=5.0,
    )
    tasks = [asyncio.create_task(service.draft(REQUEST)) for _ in range(3)]
    await asyncio.wait_for(started.wait(), timeout=1)
    release.set()
    results = await asyncio.gather(*tasks)
    assert calls == 1
    assert [row["status"] for row in results] == ["ok"] * 3
    assert len(cache.values) == 1
    later = await service.draft(REQUEST)
    assert later["reused"] is True
    assert calls == 1


@pytest.mark.asyncio
async def test_inmemory_cap_evicts_oldest_first():
    clock = _Clock()
    cache = InMemoryScoutCache(max_items=2, now_factory=clock)
    await cache.put("a" * 64, {"status": "ok", "title": "first"})
    clock.advance(days=1)
    await cache.put("b" * 64, {"status": "ok", "title": "second"})
    clock.advance(days=1)
    await cache.put("c" * 64, {"status": "ok", "title": "third"})
    assert await cache.get("a" * 64) is None
    assert (await cache.get("b" * 64))["title"] == "second"
    assert (await cache.get("c" * 64))["title"] == "third"


@pytest.mark.asyncio
async def test_inmemory_put_first_wins():
    cache = InMemoryScoutCache()
    await cache.put("k" * 64, {"status": "ok", "title": "first"})
    await cache.put("k" * 64, {"status": "ok", "title": "second"})
    assert (await cache.get("k" * 64))["title"] == "first"


@pytest.mark.asyncio
async def test_sqlite_store_expiry_cap_and_first_wins(tmp_path):
    clock = _Clock()
    store = SqliteScoutStore(
        str(tmp_path / "scout.sqlite3"), max_items=2, now_factory=clock)
    try:
        await store.put("a" * 64, {"status": "ok", "title": "first"})
        await store.put("a" * 64, {"status": "ok", "title": "overwritten?"})
        assert (await store.get("a" * 64))["title"] == "first"
        clock.advance(days=1)
        await store.put("b" * 64, {"status": "ok", "title": "second"})
        clock.advance(days=1)
        await store.put("c" * 64, {"status": "ok", "title": "third"})
        assert await store.get("a" * 64) is None
        assert (await store.get("c" * 64))["title"] == "third"
        clock.advance(days=31)
        assert await store.get("c" * 64) is None
        assert await store.get("b" * 64) is None
    finally:
        store.close()


@pytest.mark.asyncio
async def test_d1_store_roundtrip_first_wins_expiry_and_soft_fail(tmp_path):
    clock = _Clock()
    binding = SqliteLedger(tmp_path / "b14.sqlite3")
    binding.apply_migrations()
    store = D1ScoutReuseStore(binding=binding, now_factory=clock)
    await store.put("k" * 64, {"status": "ok", "title": "first"})
    await store.put("k" * 64, {"status": "ok", "title": "second"})
    assert (await store.get("k" * 64))["title"] == "first"
    clock.advance(days=31)
    assert await store.get("k" * 64) is None
    unbound = D1ScoutReuseStore()
    assert await unbound.get("k" * 64) is None
    await unbound.put("k" * 64, {"status": "ok", "title": "dropped"})
    binding.close()


@pytest.mark.asyncio
async def test_stored_row_has_no_request_values(tmp_path):
    sentinel_title = "SENTINEL-TITLE-9586"
    sentinel_label = "SENTINEL-LABEL-9586"
    body = req(
        video={"id": "video-public-001", "title": sentinel_title,
               "channel": "SENTINEL-CHANNEL-9586"},
        tag_candidates=[{"key": "singer-a", "type": "singer", "label": sentinel_label}],
    )
    path = tmp_path / "scout.sqlite3"
    store = SqliteScoutStore(str(path))
    try:
        service = ScoutDraftService(
            ScoutModel(FakeModel(GOOD).complete), store, store)
        answer = await service.draft(body)
        assert answer["status"] == "ok"
        raw = path.read_bytes().decode("utf-8", errors="ignore")
        for sentinel in (sentinel_title, sentinel_label, "SENTINEL-CHANNEL-9586"):
            assert sentinel not in raw
        columns = {row[1] for row in store.conn.execute(
            "PRAGMA table_info(lovetree_scout_cache)")}
        assert columns == {"cache_key", "draft_json", "created_at"}
        stored = json.loads(store.conn.execute(
            "SELECT draft_json FROM lovetree_scout_cache").fetchone()[0])
        assert stored["status"] == "ok"
        assert "reused" not in stored
    finally:
        store.close()


@pytest.mark.asyncio
async def test_sqlite_store_upgrades_step1_schema(tmp_path):
    import sqlite3

    path = tmp_path / "old.sqlite3"
    conn = sqlite3.connect(str(path))
    conn.execute(
        "CREATE TABLE lovetree_scout_cache (video_id TEXT NOT NULL, "
        "tag_catalog_version TEXT NOT NULL, locale TEXT NOT NULL, "
        "draft_json TEXT NOT NULL, PRIMARY KEY (video_id, tag_catalog_version, locale))")
    conn.execute(
        "INSERT INTO lovetree_scout_cache VALUES ('v1', 'catalog-v3', 'ko', '{}')")
    conn.execute(
        "CREATE TABLE lovetree_scout_calls (id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "app_id TEXT NOT NULL, task TEXT NOT NULL, outcome TEXT NOT NULL, "
        "elapsed_ms INTEGER NOT NULL, rank INTEGER, "
        "recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
    conn.commit()
    conn.close()
    store = SqliteScoutStore(str(path))
    try:
        columns = {row[1] for row in store.conn.execute(
            "PRAGMA table_info(lovetree_scout_cache)")}
        assert columns == {"cache_key", "draft_json", "created_at"}
        assert store.conn.execute(
            "SELECT COUNT(*) FROM lovetree_scout_cache").fetchone()[0] == 0
        call_cols = {row[1] for row in store.conn.execute(
            "PRAGMA table_info(lovetree_scout_calls)")}
        assert "reused" in call_cols
        await store.put("k" * 64, {"status": "ok", "title": "fresh"})
        assert (await store.get("k" * 64))["title"] == "fresh"
    finally:
        store.close()


@pytest.mark.asyncio
async def test_lookup_removal_mutation_is_caught(monkeypatch):
    service, fake, cache, _ledger = _service()
    await service.draft(REQUEST)

    async def miss(key):
        return None

    monkeypatch.setattr(cache, "get", miss)
    mutated = await service.draft(REQUEST)
    with pytest.raises(AssertionError):
        assert mutated.get("reused") is True


@pytest.mark.asyncio
async def test_ok_only_guard_removal_mutation_is_caught(monkeypatch):
    fake = FakeModel({"title": None, "tags": "wrong"})
    service, fake, cache, _ledger = _service(fake=fake)

    async def mutated_calculate(self, request, key=None):
        try:
            try:
                answer = await self.model.generate(request)
            except Exception:
                answer = contract._empty_draft()
            await self.cache.put(key, answer)  # mutation: partial stored too
            return answer, None, None
        finally:
            async with self._lock:
                if self._inflight.get(key) is asyncio.current_task():
                    self._inflight.pop(key, None)

    monkeypatch.setattr(ScoutDraftService, "_calculate_and_reuse", mutated_calculate)
    await service.draft(REQUEST)
    await service.draft(REQUEST)
    with pytest.raises(AssertionError):
        assert len(fake.calls) == 2


@pytest.mark.asyncio
async def test_key_flattening_mutation_is_caught(monkeypatch):
    service, fake, _cache, _ledger = _service()
    await service.draft(REQUEST)
    monkeypatch.setattr(contract, "scout_reuse_key", lambda request: "0" * 64)
    # The mutated key cannot find the entry stored under the real key, and
    # everything stored from now on collides: a changed candidate list now
    # wrongly reuses. The real contract (miss on candidate change) fails.
    changed = req(tag_candidates=[
        {"key": "singer-a", "type": "singer", "label": "다른 라벨"}])
    await service.draft(changed)
    wrongly = await service.draft(REQUEST)
    with pytest.raises(AssertionError):
        assert "reused" not in wrongly

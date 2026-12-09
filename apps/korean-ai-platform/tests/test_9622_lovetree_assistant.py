"""#9622 lovetree_assistant contract. Providers are fake; no live network call."""
from __future__ import annotations

import ast
import asyncio
import copy
import json
import time
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from app.factory import create_app
from app.local_runtime import SqliteLedger
from app.pilot import lovetree_assistant as contract
from app.pilot import lovetree_assistant_routes as routes
from app.pilot import lovetree_assistant_runtime as runtime
from app.pilot import tier_fallback
from app.pilot.lovetree_assistant import (
    InMemoryLovetreeLedger,
    LovetreeAssistantModel,
    LovetreeAssistantService,
    LovetreeRequestError,
    validate_lovetree_input,
)
from app.pilot.lovetree_assistant_runtime import (
    D1LovetreeStore,
    FormalFreeLovetreeClient,
)
from app.pilot.router_core import RouteDecision
from app.pilot.scout_draft_runtime import SCOUT_CLIENT_KEY_ENV

FAKE_SECRET = "shared-client-only-fake-secret-never-a-real-key-0123456789"
USER_HASH = "a" * 64
REQUEST = {
    "mode": "capture",
    "capture": {
        "video": {
            "url": "https://video.invalid/watch?v=public",
            "id": "video-public-001",
            "title": "공개 영상 제목",
            "channel": "공개 채널",
            "start_seconds": 12,
            "end_seconds": 48,
        },
        "draft": {
            "title": "지금 제목",
            "tags": ["기존 태그"],
            "memo": "대화 본문 저장 금지 표시 memo-9622",
            "tree_id": "tree-known",
        },
        "trees": [
            {"id": "tree-known", "name": "우리 나무", "tags": ["노래", "봄"], "moment_count": 4},
            {"id": "tree-other", "name": "다른 나무", "tags": ["공연"], "moment_count": 2},
        ],
    },
    "messages": [
        {"role": "user", "content": "대화 본문 저장 금지 표시 message-9622"},
        {"role": "assistant", "content": "제목과 메모를 함께 다듬어 볼까요?"},
    ],
    "user_hash": USER_HASH,
}
GOOD = {
    "text": "영상의 분위기를 살려 제목을 짧게 다듬었어요. 기존 태그와 어울리는 표현을 골랐어요. 메모에는 이번 장면의 감정을 남겼어요. 원하는 칸만 검토하고 적용해 주세요.",
    "proposals": {
        "title": "봄날의 작은 공연",
        "tags": ["노래", "봄"],
        "memo": "응답 본문 저장 금지 표시 answer-9622",
        "tree_id": "tree-known",
    },
}
AUTH = {"x-padiem-app-id": "lovetree", "x-padiem-app-key": FAKE_SECRET}


def req(**changes):
    value = copy.deepcopy(REQUEST)
    value.update(changes)
    return value


def _ok_stream(text: str, delay: float = 0.0):
    from app.pilot.stream_types import StreamEvent

    async def gen():
        if delay:
            await asyncio.sleep(delay)
        midpoint = max(1, len(text) // 2)
        yield StreamEvent(delta_content=text[:midpoint])
        yield StreamEvent(delta_content=text[midpoint:])
        yield StreamEvent(done=True)

    return gen()


class FakeModel:
    def __init__(self, result, *, delay: float = 0.0):
        self.result = result
        self.delay = delay
        self.calls = []
        self.last_rank = 1
        self.last_attempts = []

    async def complete(self, *, system, user):
        self.calls.append({"system": system, "user": user})
        if self.delay:
            await asyncio.sleep(self.delay)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result if isinstance(self.result, str) else json.dumps(self.result, ensure_ascii=False)


def install_service(app, fake, ledger=None, *, daily_limit=20):
    ledger = ledger or InMemoryLovetreeLedger()
    model = LovetreeAssistantModel(fake.complete, rank_source=fake)
    service = LovetreeAssistantService(model, ledger, daily_limit=daily_limit)
    app.state.lovetree_assistant_service = service
    return ledger


def make_client(monkeypatch, result=GOOD, *, daily_limit=20, delay=0.0):
    monkeypatch.setenv(SCOUT_CLIENT_KEY_ENV, FAKE_SECRET)
    app = create_app()
    fake = FakeModel(result, delay=delay)
    ledger = install_service(app, fake, daily_limit=daily_limit)
    return TestClient(app), fake, ledger


def post(client, body=REQUEST, *, response_format="sse"):
    suffix = "?format=json" if response_format == "json" else ""
    return client.post(f"/api/pilot/v1/tasks/lovetree_assistant{suffix}", json=body, headers=AUTH)


def sse_parts(text: str):
    heartbeat = text.count(": ping\n\n")
    events = []
    for frame in text.split("\n\n"):
        lines = frame.splitlines()
        if not lines or lines[0].startswith(":"):
            continue
        event = next(line[7:] for line in lines if line.startswith("event: "))
        data = next(line[6:] for line in lines if line.startswith("data: "))
        events.append((event, json.loads(data)))
    return heartbeat, events


def complete_for(response):
    if response.headers["content-type"].startswith("application/json"):
        return response.json()
    _, events = sse_parts(response.text)
    return events[-1][1]


def _decision(primary_id, fallback_ids):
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
                "model_id": fallback,
                "upstream_model": f"up-{fallback}",
                "provider": "fake-provider",
                "platform_provider_id": "fake-provider",
                "route_id": f"platform:{fallback}",
                "reason": "owner_selected_tier_fallback",
            }
            for fallback in fallback_ids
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


def install_rank_walk(monkeypatch):
    import app.pilot.router_core as router_core

    def fake_resolve(model_id, product_tier="free"):
        return _decision("free-primary-placeholder", ["free-fallback-placeholder"])

    monkeypatch.setattr(router_core, "resolve_manual_route", fake_resolve)
    monkeypatch.setattr(tier_fallback, "effective_tier_default", lambda: "free-primary-placeholder")


def test_default_sse_chunks_complete_proposals_and_required_headers(monkeypatch):
    client, fake, _ = make_client(monkeypatch)
    response = post(client)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-cache, no-transform"
    assert response.headers["x-accel-buffering"] == "no"
    assert response.headers["connection"] == "keep-alive"
    heartbeat, events = sse_parts(response.text)
    assert heartbeat == 0
    deltas = [payload["delta"] for event, payload in events if event == "delta"]
    assert len(deltas) > 1
    assert "".join(deltas) == GOOD["text"]
    assert events[-1][0] == "complete"
    complete = events[-1][1]
    assert complete["status"] == "ok"
    assert complete["rank"] == 1
    assert complete["elapsed_ms"] >= 0
    assert complete["proposals"] == GOOD["proposals"]
    assert "text" not in complete
    assert len(fake.calls) == 1


def test_one_shot_json_has_same_text_and_complete_metadata(monkeypatch):
    client, _, _ = make_client(monkeypatch)
    response = post(client, response_format="json")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    assert response.json() == {
        "text": GOOD["text"],
        "status": "ok",
        "rank": 1,
        "elapsed_ms": response.json()["elapsed_ms"],
        "proposals": GOOD["proposals"],
    }


@pytest.mark.parametrize("response_format", ["sse", "json"])
def test_first_byte_timeout_advances_to_second_rank_on_every_response_path(
    monkeypatch, response_format,
):
    install_rank_walk(monkeypatch)
    calls = []

    def fake_call(**kwargs):
        calls.append(kwargs["model_id"])
        if len(calls) == 1:
            return _ok_stream(json.dumps(GOOD, ensure_ascii=False), delay=0.05)
        return _ok_stream(json.dumps(GOOD, ensure_ascii=False))

    client_model = FormalFreeLovetreeClient(
        caller=fake_call, first_byte_seconds=0.01, attempt_seconds=0.2, budget_seconds=0.4,
    )
    model = LovetreeAssistantModel(client_model.complete, rank_source=client_model)
    monkeypatch.setenv(SCOUT_CLIENT_KEY_ENV, FAKE_SECRET)
    app = create_app()
    app.state.lovetree_assistant_service = LovetreeAssistantService(model, InMemoryLovetreeLedger())
    response = post(TestClient(app), response_format=response_format)
    complete = complete_for(response)
    assert complete["status"] == "ok"
    assert complete["rank"] == 2
    assert len(calls) == 2
    assert [row["outcome"] for row in client_model.last_attempts] == ["timeout", "success"]


def test_per_attempt_limit_applies_after_the_first_token(monkeypatch):
    install_rank_walk(monkeypatch)
    from app.pilot.stream_types import StreamEvent

    calls = []

    def fake_call(**kwargs):
        calls.append(kwargs["model_id"])

        async def stalled():
            yield StreamEvent(delta_content=json.dumps(GOOD, ensure_ascii=False))
            await asyncio.sleep(0.05)
            yield StreamEvent(done=True)

        return stalled() if len(calls) == 1 else _ok_stream(json.dumps(GOOD, ensure_ascii=False))

    client = FormalFreeLovetreeClient(
        caller=fake_call, first_byte_seconds=0.2, attempt_seconds=0.01, budget_seconds=0.3,
    )

    async def run():
        return await client.complete(system="system", user="{}")

    json.loads(asyncio.run(run()))
    assert len(calls) == 2
    assert client.last_rank == 2
    assert [row["outcome"] for row in client.last_attempts] == ["timeout", "success"]


def test_all_ranks_stop_at_overall_budget(monkeypatch):
    install_rank_walk(monkeypatch)

    def slow_call(**kwargs):
        return _ok_stream(json.dumps(GOOD), delay=0.05)

    client = FormalFreeLovetreeClient(
        caller=slow_call, first_byte_seconds=0.01, attempt_seconds=0.03, budget_seconds=0.045,
    )
    started = time.perf_counter()

    async def run():
        with pytest.raises(contract.LovetreeModelUnavailable):
            await client.complete(system="system", user="{}")

    asyncio.run(run())
    assert time.perf_counter() - started < 0.3
    assert client.last_rank is None
    assert client.last_attempts
    assert all(row["outcome"] == "timeout" for row in client.last_attempts)


def test_overall_budget_includes_route_preparation(monkeypatch):
    install_rank_walk(monkeypatch)
    import app.pilot.platform_secrets as platform_secrets

    async def slow_prepare(*args, **kwargs):
        await asyncio.sleep(0.1)

    monkeypatch.setattr(platform_secrets, "ensure_route_secrets", slow_prepare)
    calls = []

    def fake_call(**kwargs):
        calls.append(1)
        return _ok_stream(json.dumps(GOOD))

    client = FormalFreeLovetreeClient(caller=fake_call, budget_seconds=0.01)
    started = time.perf_counter()

    async def run():
        with pytest.raises(contract.LovetreeModelUnavailable):
            await client.complete(system="system", user="{}")

    asyncio.run(run())
    assert time.perf_counter() - started < 0.2
    assert calls == []


def test_overall_budget_includes_a_stalled_stream_close(monkeypatch):
    install_rank_walk(monkeypatch)
    from app.pilot.stream_types import StreamEvent

    class StalledCloseStream:
        def __aiter__(self):
            async def gen():
                yield StreamEvent(delta_content=json.dumps(GOOD, ensure_ascii=False))
                yield StreamEvent(done=True)

            return gen()

        async def aclose(self):
            await asyncio.sleep(5)

    def close_stalls(**kwargs):
        return StalledCloseStream()

    client = FormalFreeLovetreeClient(caller=close_stalls, budget_seconds=0.02)
    started = time.perf_counter()

    async def run():
        try:
            await client.complete(system="system", user="{}")
        except contract.LovetreeModelUnavailable:
            pass

    asyncio.run(run())
    assert time.perf_counter() - started < 0.2


def test_concurrent_requests_keep_their_own_rank_and_attempts(monkeypatch):
    install_rank_walk(monkeypatch)

    def fake_call(**kwargs):
        marker = "A" if '"content":"A"' in kwargs["messages"][-1]["content"] else "B"
        is_first = kwargs["model_id"] == "free-primary-placeholder"
        return _ok_stream(
            json.dumps(GOOD, ensure_ascii=False), delay=0.03 if marker == "A" and is_first else 0,
        )

    client = FormalFreeLovetreeClient(
        caller=fake_call, first_byte_seconds=0.005, attempt_seconds=0.2, budget_seconds=0.3,
    )
    model = LovetreeAssistantModel(client.complete, rank_source=client)
    ledger = InMemoryLovetreeLedger()
    service = LovetreeAssistantService(model, ledger)
    request_a = copy.deepcopy(REQUEST)
    request_b = copy.deepcopy(REQUEST)
    request_a["messages"][0]["content"] = "A"
    request_b["messages"][0]["content"] = "B"

    async def run():
        return await asyncio.gather(service.assist(request_a), service.assist(request_b))

    answer_a, answer_b = asyncio.run(run())
    assert answer_a["rank"] == 2
    assert answer_b["rank"] == 1
    assert "A" not in answer_b["text"] and "B" not in answer_a["text"]
    assert sorted(row["rank"] for row in ledger.rows) == [1, 2]


def test_daily_limit_is_read_from_one_common_setting(monkeypatch):
    monkeypatch.setenv(runtime.LOVETREE_DAILY_LIMIT_ENV, "7")
    assert runtime.daily_limit_setting() == 7
    monkeypatch.setenv(runtime.LOVETREE_DAILY_LIMIT_ENV, "invalid")
    assert runtime.daily_limit_setting() == contract.LOVETREE_DAILY_LIMIT_DEFAULT


def test_scout_time_constants_are_the_single_shared_values():
    from app.pilot.scout_draft import (
        SCOUT_ATTEMPT_SECONDS,
        SCOUT_FIRST_BYTE_SECONDS,
        SCOUT_RESPONSE_DEADLINE_SECONDS,
    )

    assert contract.LOVETREE_FIRST_BYTE_SECONDS == SCOUT_FIRST_BYTE_SECONDS == 10
    assert contract.LOVETREE_ATTEMPT_SECONDS == SCOUT_ATTEMPT_SECONDS == 25
    assert contract.LOVETREE_BUDGET_SECONDS == SCOUT_RESPONSE_DEADLINE_SECONDS == 40


@pytest.mark.parametrize("response_format", ["sse", "json"])
def test_daily_limit_is_limited_without_another_provider_call(monkeypatch, response_format):
    client, fake, ledger = make_client(monkeypatch, daily_limit=1)
    assert complete_for(post(client, response_format=response_format))["status"] == "ok"
    second = post(client, response_format=response_format)
    complete = complete_for(second)
    assert complete["status"] == "limited"
    assert complete["rank"] is None
    assert complete["proposals"] == {}
    if response_format == "sse":
        assert "오늘은 여기까지예요." in second.text
    else:
        assert second.json()["text"] == "오늘은 여기까지예요."
    assert len(fake.calls) == 1
    assert [row["status"] for row in ledger.rows] == ["ok", "limited"]


def test_ledger_has_only_metadata_and_neither_request_nor_response_content(monkeypatch):
    client, _, ledger = make_client(monkeypatch)
    response = post(client, response_format="json")
    assert response.status_code == 200
    assert len(ledger.rows) == 1
    row = ledger.rows[0]
    assert set(row) == {"app_id", "task", "elapsed_ms", "rank", "status", "char_count"}
    assert row["app_id"] == "lovetree"
    assert row["task"] == "lovetree_assistant"
    assert row["status"] == "ok"
    assert row["rank"] == 1
    assert row["char_count"] == len(GOOD["text"])
    serialized = json.dumps(ledger.rows, ensure_ascii=False)
    for marker in ("memo-9622", "message-9622", "answer-9622", REQUEST["capture"]["video"]["title"]):
        assert marker not in serialized


def _local_d1(path: Path):
    binding = SqliteLedger(path)
    binding.apply_migrations()
    return binding, D1LovetreeStore(binding)


def test_shared_d1_store_separates_calls_usage_and_never_adds_content_columns(tmp_path):
    path = tmp_path / "assistant.sqlite3"
    binding, store = _local_d1(path)
    fake = FakeModel(GOOD)
    model = LovetreeAssistantModel(fake.complete, rank_source=fake)
    service = LovetreeAssistantService(model, store, daily_limit=1, day_factory=lambda: "2026-12-09")

    async def run():
        await service.assist(REQUEST)

    asyncio.run(run())
    connection = binding.connect()
    columns = {row[1] for row in connection.execute("PRAGMA table_info(lovetree_assistant_calls)")}
    assert columns == {"id", "app_id", "task", "elapsed_ms", "rank", "status", "char_count", "recorded_at"}
    row = connection.execute(
        "SELECT app_id,task,status,rank,char_count FROM lovetree_assistant_calls"
    ).fetchone()
    assert tuple(row) == ("lovetree", "lovetree_assistant", "ok", 1, len(GOOD["text"]))
    assert connection.execute("SELECT calls FROM lovetree_assistant_usage").fetchone()[0] == 1
    raw = path.read_bytes()
    for marker in (b"memo-9622", b"message-9622", b"answer-9622"):
        assert marker not in raw
    binding.close()


@pytest.mark.asyncio
async def test_daily_usage_resets_on_a_new_utc_day(tmp_path):
    binding, store = _local_d1(tmp_path / "usage.sqlite3")
    assert await store.reserve(user_hash=USER_HASH, day="2026-12-09", limit=1)
    assert not await store.reserve(user_hash=USER_HASH, day="2026-12-09", limit=1)
    assert await store.reserve(user_hash=USER_HASH, day="2026-12-10", limit=1)
    binding.close()


@pytest.mark.asyncio
async def test_shared_sqlite_daily_reserve_is_atomic_across_connections(tmp_path):
    path = tmp_path / "shared-usage.sqlite3"
    seed = SqliteLedger(path)
    seed.apply_migrations()
    seed.close()
    bindings = [SqliteLedger(path) for _ in range(6)]
    stores = [D1LovetreeStore(binding) for binding in bindings]
    allowed = await asyncio.gather(*(
        store.reserve(user_hash=USER_HASH, day="2026-12-09", limit=3) for store in stores
    ))
    assert sum(allowed) == 3
    for binding in bindings:
        assert binding.connect().execute("SELECT calls FROM lovetree_assistant_usage").fetchone()[0] == 3
        binding.close()


@pytest.mark.asyncio
async def test_d1_binding_is_resolved_per_request_scope(tmp_path):
    from types import SimpleNamespace
    from app.pilot.call_ledger_store import bind_ledger_env, reset_ledger_env

    binding = SqliteLedger(tmp_path / "request-scope.sqlite3")
    binding.apply_migrations()
    token = bind_ledger_env(SimpleNamespace(B14_CALL_LEDGER_D1=binding))
    store = D1LovetreeStore()
    try:
        assert await store.reserve(user_hash=USER_HASH, day="2026-12-09", limit=1)
    finally:
        reset_ledger_env(token)
    with pytest.raises(RuntimeError):
        await store.reserve(user_hash=USER_HASH, day="2026-12-10", limit=1)
    binding.close()


@pytest.mark.parametrize("mode", ["tree_tidy", "intro"])
def test_non_capture_modes_are_400_before_model_call(monkeypatch, mode):
    client, fake, _ = make_client(monkeypatch)
    response = post(client, req(mode=mode), response_format="json")
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "lovetree_request_invalid"
    assert fake.calls == []


@pytest.mark.parametrize("response_format", ["sse", "json"])
@pytest.mark.parametrize("private_field", ["email", "other_person"])
def test_personal_or_third_party_fields_are_rejected(monkeypatch, private_field, response_format):
    client, fake, _ = make_client(monkeypatch)
    response = post(client, req(**{private_field: {"value": "not-accepted"}}), response_format=response_format)
    assert response.status_code == 400
    assert "not-accepted" not in response.text
    assert fake.calls == []


def test_recursive_privacy_guard_mutation_is_caught(monkeypatch):
    payload = {"capture": {"metadata": {"contact": {"email": "private-value"}}}}
    with pytest.raises(LovetreeRequestError):
        contract.reject_private_fields(payload)
    monkeypatch.setattr(contract, "reject_private_fields", lambda value: None)
    with pytest.raises(AssertionError):
        try:
            contract.reject_private_fields(payload)
        except LovetreeRequestError:
            pass
        else:
            raise AssertionError("privacy guard removal must be detected")


def test_invalid_capture_bounds_and_hash_are_rejected():
    bad_messages = req(messages=[{"role": "user", "content": "가"}] * 9)
    long_message = req(messages=[{"role": "user", "content": "가" * 2001}])
    too_many_trees = copy.deepcopy(REQUEST)
    too_many_trees["capture"]["trees"] = [
        {"id": f"tree-{index}", "name": "나무", "tags": [], "moment_count": 0}
        for index in range(21)
    ]
    too_many_tree_tags = copy.deepcopy(REQUEST)
    too_many_tree_tags["capture"]["trees"][0]["tags"] = ["a", "b", "c", "d", "e", "f"]
    for body in (
        bad_messages, long_message, too_many_trees, too_many_tree_tags,
        req(user_hash="not-a-hash"),
    ):
        with pytest.raises(LovetreeRequestError):
            validate_lovetree_input(body)
    assert len(validate_lovetree_input(REQUEST)["messages"]) == 2


def test_excessively_nested_json_is_a_bounded_400_not_a_server_error(monkeypatch):
    client, fake, _ = make_client(monkeypatch)
    depth = 2000
    payload = '{"a":' * depth + "null" + "}" * depth
    response = client.post(
        "/api/pilot/v1/tasks/lovetree_assistant",
        content=payload.encode("utf-8"),
        headers={**AUTH, "content-type": "application/json"},
    )
    assert response.status_code == 400
    assert fake.calls == []


def test_unknown_tree_id_is_discarded_by_real_route_and_mutation_is_caught(monkeypatch):
    unknown = copy.deepcopy(GOOD)
    unknown["proposals"]["tree_id"] = "tree-not-in-request"
    client, _, _ = make_client(monkeypatch, unknown)
    response = post(client, response_format="json")
    result = response.json()
    assert result["status"] == "partial"
    assert "tree_id" not in result["proposals"]

    original = contract.validate_model_answer

    def no_tree_filter(raw, request):
        answer = original(raw, request)
        answer["proposals"]["tree_id"] = raw["proposals"]["tree_id"]
        return answer

    monkeypatch.setattr(contract, "validate_model_answer", no_tree_filter)
    mutated = contract.validate_model_answer(unknown, REQUEST)
    with pytest.raises(AssertionError):
        assert "tree_id" not in mutated["proposals"]


def test_ledger_content_guard_mutation_is_caught():
    ledger = InMemoryLovetreeLedger()

    async def mutated_record(**metadata):
        await InMemoryLovetreeLedger.record(ledger, **metadata)
        ledger.rows[-1]["response_text"] = GOOD["text"]

    asyncio.run(mutated_record(status="ok", elapsed_ms=1, rank=1, char_count=len(GOOD["text"])))
    with pytest.raises(AssertionError):
        assert set(ledger.rows[0]) == {"app_id", "task", "elapsed_ms", "rank", "status", "char_count"}


def test_heartbeat_is_sse_comment_while_provider_is_pending(monkeypatch):
    assert 10 <= routes.LOVETREE_HEARTBEAT_SECONDS <= 15
    monkeypatch.setattr(routes, "LOVETREE_HEARTBEAT_SECONDS", 0.005)
    client, _, _ = make_client(monkeypatch, delay=0.03)
    response = post(client)
    heartbeat, events = sse_parts(response.text)
    assert heartbeat >= 1
    assert events[-1][0] == "complete"
    assert events[-1][1]["status"] == "ok"


@pytest.mark.parametrize("failure", ["record", "reserve"])
@pytest.mark.parametrize("response_format", ["sse", "json"])
def test_ledger_failures_do_not_break_terminal_events_or_spend_without_quota(
    monkeypatch, response_format, failure,
):
    class FailingLedger(InMemoryLovetreeLedger):
        async def reserve(self, **kwargs):
            if failure == "reserve":
                raise RuntimeError("usage store unavailable")
            return await super().reserve(**kwargs)

        async def record(self, **kwargs):
            raise RuntimeError("ledger write unavailable")

    monkeypatch.setenv(SCOUT_CLIENT_KEY_ENV, FAKE_SECRET)
    app = create_app()
    fake = FakeModel(GOOD)
    model = LovetreeAssistantModel(fake.complete, rank_source=fake)
    app.state.lovetree_assistant_service = LovetreeAssistantService(model, FailingLedger())
    response = post(TestClient(app), response_format=response_format)
    complete = complete_for(response)
    assert complete["status"] == ("unavailable" if failure == "reserve" else "ok")
    assert len(fake.calls) == (0 if failure == "reserve" else 1)


@pytest.mark.parametrize("response_format", ["sse", "json"])
def test_unavailable_is_a_terminal_contract_on_both_paths(monkeypatch, response_format):
    client, _, ledger = make_client(monkeypatch, result=RuntimeError("synthetic provider failure"))
    response = post(client, response_format=response_format)
    complete = complete_for(response)
    assert complete["status"] == "unavailable"
    assert complete["rank"] is None
    assert complete["proposals"] == {}
    assert "synthetic provider failure" not in response.text
    assert ledger.rows[-1]["status"] == "unavailable"


def test_prompt_excludes_usage_hash_and_app_key(monkeypatch):
    client, fake, _ = make_client(monkeypatch)
    post(client, response_format="json")
    prompt = fake.calls[0]
    assert USER_HASH not in prompt["system"] + prompt["user"]
    assert FAKE_SECRET not in prompt["system"] + prompt["user"]
    context = json.loads(prompt["user"])
    assert "user_hash" not in context
    assert context["messages"] == REQUEST["messages"]
    assert context["capture"] == REQUEST["capture"]


def test_route_uses_same_lovetree_key_and_only_post(monkeypatch):
    monkeypatch.setenv(SCOUT_CLIENT_KEY_ENV, FAKE_SECRET)
    app = create_app()
    install_service(app, FakeModel(GOOD))
    client = TestClient(app)
    assert client.post("/api/pilot/v1/tasks/lovetree_assistant", json=REQUEST).status_code == 401
    assert client.post(
        "/api/pilot/v1/tasks/lovetree_assistant", json=REQUEST,
        headers={"x-padiem-app-id": "other", "x-padiem-app-key": FAKE_SECRET},
    ).status_code == 401
    assert post(client).status_code == 200
    service_routes = [
        route for route in app.router.routes
        if "lovetree_assistant" in getattr(route, "path", "")
    ]
    assert len(service_routes) == 1
    assert service_routes[0].path == "/api/pilot/v1/tasks/lovetree_assistant"
    assert service_routes[0].methods == {"POST"}
    assert client.get("/api/pilot/v1/tasks/lovetree_assistant").status_code == 405
    assert runtime.LOVETREE_CLIENT_KEY_ENV == SCOUT_CLIENT_KEY_ENV


def test_route_fails_closed_without_shared_app_key(monkeypatch):
    monkeypatch.delenv(SCOUT_CLIENT_KEY_ENV, raising=False)
    response = TestClient(create_app()).post(
        "/api/pilot/v1/tasks/lovetree_assistant", json=REQUEST, headers=AUTH,
    )
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "lovetree_client_key_unconfigured"


def test_default_service_without_shared_usage_binding_is_unavailable_before_provider_call(monkeypatch):
    monkeypatch.setenv(SCOUT_CLIENT_KEY_ENV, FAKE_SECRET)
    response = post(TestClient(create_app()), response_format="json")
    assert response.status_code == 200
    assert response.json()["status"] == "unavailable"
    assert response.json()["rank"] is None


def test_local_and_worker_policy_keep_sse_cache_header():
    from app.local_runtime import _apply_security_headers

    original = [
        (b"content-type", b"text/event-stream; charset=utf-8"),
        (b"cache-control", b"no-cache, no-transform"),
        (b"x-accel-buffering", b"no"),
    ]
    local = {name: value for name, value in _apply_security_headers(original)}
    assert local[b"cache-control"] == b"no-cache, no-transform"

    worker_path = Path(__file__).resolve().parents[1] / "worker.py"
    tree = ast.parse(worker_path.read_text(encoding="utf-8"))
    function = next(
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "_apply_security_headers"
    )
    namespace = {"_SECURITY_HEADERS": {"Cache-Control": "no-store", "X-Test": "yes"}}

    class FakeResponse:
        def __init__(self):
            self.headers = {"content-type": "text/event-stream", "Cache-Control": "no-cache, no-transform"}

    exec(compile(ast.Module(body=[function], type_ignores=[]), str(worker_path), "exec"), namespace)
    response = namespace["_apply_security_headers"](FakeResponse())
    assert response.headers["Cache-Control"] == "no-cache, no-transform"

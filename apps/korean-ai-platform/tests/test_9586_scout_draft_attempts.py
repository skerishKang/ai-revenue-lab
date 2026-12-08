"""#9586 scout_draft contract: attempt failures, bad-JSON shape, ledger attempt columns. Split from test_9586_scout_draft.py (#9347); test bodies unchanged.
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

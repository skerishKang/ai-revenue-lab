"""Attempt telemetry reports bounded metadata without request content."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from app.pilot.lovetree_assistant import LovetreeModelUnavailable
from app.pilot.lovetree_assistant_runtime import FormalFreeLovetreeClient
from app.pilot.stream_types import StreamEvent


@pytest.fixture
def fake_route(monkeypatch):
    import app.pilot.router_core as router
    import app.pilot.tier_fallback as fallback
    import app.pilot.platform_secrets as secrets

    async def prepare(*args, **kwargs):
        pass

    route = SimpleNamespace(selected_model="fake-rank", selected_upstream_model="fake-rank",
                            selected_provider="fake", platform_provider_id="fake",
                            eligible_fallback=[])
    monkeypatch.setattr(fallback, "effective_tier_default", lambda: "fake-rank")
    monkeypatch.setattr(router, "resolve_manual_route", lambda *args, **kwargs: route)
    monkeypatch.setattr(secrets, "ensure_route_secrets", prepare)


@pytest.mark.parametrize("kind,first,attempt,budget,send_content", [
    ("first_content", .02, .15, .3, False),
    ("attempt_total", .2, .03, .3, True),
    ("attempt_total", .2, .03, .3, False),
    ("budget", .2, .3, .03, True),
    ("budget", .2, .3, .03, False),
])
def test_timeout_log_kind_and_content(fake_route, caplog, kind, first, attempt, budget, send_content):
    sent = []
    async def stream(**kwargs):
        sent.extend(kwargs["messages"])
        if send_content:
            yield StreamEvent(delta_content="partial")
        await asyncio.sleep(.5)
        yield StreamEvent(done=True)

    system = "secret instruction 한글"
    user = json.dumps({"mode": "tree_review", "review": {"moments": ["private moment"],
                     "branches": ["private branch", "private branch 2"]}}, ensure_ascii=False)
    client = FormalFreeLovetreeClient(caller=stream, first_byte_seconds=first,
                                     attempt_seconds=attempt, budget_seconds=budget)
    caplog.set_level("WARNING", logger="korean-ai-platform.pilot.lovetree-assistant")
    with pytest.raises(LovetreeModelUnavailable):
        asyncio.run(client.complete(system=system, user=user))
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("lovetree_assistant_attempt ")]
    assert len(lines) == 1
    line = lines[0]
    assert f"timeout_kind={kind}" in line
    assert f"first_content={'yes' if send_content else 'no'}" in line
    assert f"request_chars={len(system) + len(user)}" in line
    assert f"request_bytes={len(system.encode('utf-8')) + len(user.encode('utf-8'))}" in line
    assert "items=1 branches=2" in line
    assert system not in caplog.text and user not in caplog.text
    assert sent == [{"role": "system", "content": system}, {"role": "user", "content": user}]


@pytest.mark.parametrize("mode", ["tree_tidy", "ask"])
def test_success_logging_counts_without_changing_result(fake_route, caplog, mode):
    answer = '{"text":"A complete answer", "proposals":{}}'
    async def stream(**kwargs):
        yield StreamEvent(delta_content=answer)
        yield StreamEvent(done=True)
    user = json.dumps({"mode": mode, "tidy": {"moments": ["private"], "branches": []}})
    client = FormalFreeLovetreeClient(caller=stream)
    caplog.set_level("WARNING", logger="korean-ai-platform.pilot.lovetree-assistant")
    result = asyncio.run(client.complete(system="system private", user=user))
    assert result == answer
    assert client.last_rank == 1
    line = next(r.getMessage() for r in caplog.records if r.getMessage().startswith("lovetree_assistant_attempt "))
    assert "outcome=success" in line and "timeout_kind=none first_content=yes" in line
    assert ("items=1 branches=0" in line) is (mode == "tree_tidy")
    assert "system private" not in line and "private" not in line


def test_stream_ends_without_content_is_not_a_deadline(fake_route, caplog):
    async def stream(**kwargs):
        if False:
            yield StreamEvent(done=True)
    client = FormalFreeLovetreeClient(caller=stream)
    caplog.set_level("WARNING", logger="korean-ai-platform.pilot.lovetree-assistant")
    with pytest.raises(LovetreeModelUnavailable):
        asyncio.run(client.complete(system="system", user="{}"))
    line = next(r.getMessage() for r in caplog.records if r.getMessage().startswith("lovetree_assistant_attempt "))
    assert "outcome=timeout" in line and "timeout_kind=none first_content=no" in line

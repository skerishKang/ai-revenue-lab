"""PC 단계를 묻는 호출도 보통 답처럼 등급의 다음 모델로 넘어간다.

관문의 실제 주소로 보낸다. 공급처에 나가는 마지막 한 걸음만 대역이다.
"""
from __future__ import annotations

from dataclasses import replace

import pytest
from starlette.testclient import TestClient

from app.factory import create_app
from app.pilot import gateway as gw
from app.pilot import router_core, stream_gateway, tier_fallback
from app.pilot.b14_runtime_config import runtime_config as rcfg
from app.pilot.errors import UpstreamServerError, UpstreamTimeout
from app.pilot.stream_types import StreamEvent
from _pilot_lane_paths import by_tail, chat_surface

PROVIDER = "step-order-synthetic"
NOW, NO_TOOLS, NEXT, OLD = (f"{PROVIDER}/{name}" for name in ("now", "no-tools", "next", "old"))
STREAM = by_tail(("completions", "stream-preview"))


@pytest.fixture
def server(monkeypatch):
    import app.pilot.catalog as catalog
    from app.pilot import platform_secrets as secrets

    base = next(iter(catalog.CATALOG_BY_ID.values()))
    monkeypatch.setitem(secrets._PLATFORM_PROVIDERS, PROVIDER, secrets.PlatformProviderSpec(
        provider_id=PROVIDER, credential_source=secrets.CredentialSource.NONE, credential_binding_name="",
        base_origin="https://step-order.example/v1", allowed_hosts=("step-order.example",)))
    for model_id in (NOW, NO_TOOLS, NEXT, OLD):
        monkeypatch.setitem(catalog.CATALOG_BY_ID, model_id, replace(
            base, model_id=model_id, upstream_model=model_id + "-up", provider="Synthetic",
            platform_provider_id=PROVIDER,
            capabilities=frozenset({"chat", "free"} | (set() if model_id == NO_TOOLS else {"tools"}))))
    monkeypatch.setattr(tier_fallback, "effective_tier_primaries", lambda: {"plus": NOW})
    monkeypatch.setattr(tier_fallback, "tier_primary_for_grade", lambda grade: NOW)
    monkeypatch.setattr(tier_fallback, "effective_tier_fallback", lambda: {"plus": (NOW, NO_TOOLS, NEXT)})
    monkeypatch.setattr(tier_fallback, "route_fallback_decision", lambda model_id, grade: (
        ("primary", (NO_TOOLS, NEXT)) if model_id == NOW else ("", ())))
    monkeypatch.setattr(rcfg, "provider_mode", "live")
    seen = {"asked": [], "records": [], "fails": {}}

    async def call(*, model_id, upstream_model, **_rest):
        seen["asked"].append(model_id)
        if model_id in seen["fails"]:
            raise seen["fails"][model_id]
        return {"id": "c", "object": "chat.completion", "model": upstream_model, "choices": [{
            "index": 0, "message": {"role": "assistant", "content": '{"action":"complete","answer":"ok"}'},
            "finish_reason": "stop"}], "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
            "_live": True, "_requested_upstream_model": upstream_model, "_actual_response_model": upstream_model}

    async def stream(*, model_id, upstream_model, **_rest):
        seen["asked"].append(model_id)
        if model_id in seen["fails"]:
            raise seen["fails"][model_id]
        yield StreamEvent(delta_content="ok", model=upstream_model)
        yield StreamEvent(done=True)

    from app.pilot import platform

    monkeypatch.setattr(platform, "call_platform_chat_completions", call)
    monkeypatch.setattr(stream_gateway, "stream_platform_chat_completions", stream)
    monkeypatch.setattr(gw, "_write_ledger_record", lambda _id, record: seen["records"].append(record))
    monkeypatch.setattr(stream_gateway, "_enqueue_ledger", seen["records"].append)
    with TestClient(create_app()) as client:
        def ask(path, **changes):
            body = {"messages": [{"role": "user", "content": "다음 단계"}, ], "business14": {
                "product_tier": "plus", "max_retries": 1, "required_capabilities": ["tools"]}, **changes}
            return client.post(path, json={**body, **({"stream": True} if path == STREAM else {})})
        seen["ask"] = ask
        yield seen


BOTH = pytest.mark.parametrize("path", [chat_surface(), STREAM], ids=["json", "stream"])


@BOTH
@pytest.mark.parametrize("broken", [UpstreamServerError(), UpstreamTimeout()], ids=["down", "slow"])
def test_the_next_model_that_can_use_tools_answers(server, path, broken):
    server["fails"][NOW] = broken
    reply = server["ask"](path)
    assert reply.status_code == 200, reply.text
    assert server["asked"] == [NOW, NEXT], "도구를 못 쓰는 모델은 부르지 않고, 고장 난 모델은 한 번만 부른다"
    [record] = server["records"]
    assert [(row.model_id, row.outcome) for row in record.attempts] == [(NOW, "error"), (NEXT, "success")]
    assert record.selected_model_id == NEXT and record.outcome == "success"


@BOTH
def test_when_every_model_fails_the_error_is_told(server, path):
    server["fails"].update({NOW: UpstreamServerError(), NEXT: UpstreamServerError()})
    reply = server["ask"](path)
    assert reply.status_code == 502 or "upstream_server_error" in reply.text
    assert server["asked"] == [NOW, NEXT, NEXT], "마지막 모델만 한 번 더 부른다"
    assert len(server["records"]) == 1


def test_a_refused_request_does_not_move_on(server):
    server["fails"][NOW] = gw._InvalidBody("잘못된 요청")
    assert server["ask"](chat_surface()).status_code >= 400
    assert server["asked"] == [NOW]


def test_a_named_model_that_is_not_the_grades_first_has_no_next(server):
    """운영에서 본 모양. 이름을 못박으면 회원이 직접 고른 모델로 보고 넘어가지 않는다."""
    server["fails"][OLD] = UpstreamServerError()
    assert server["ask"](chat_surface(), model=OLD).status_code == 502
    assert server["asked"] == [OLD, OLD]


def test_without_the_mark_the_order_is_as_it_was(server):
    server["fails"][NOW] = UpstreamServerError()
    server["ask"](chat_surface(), business14={"product_tier": "plus"})
    assert server["asked"] == [NOW, NO_TOOLS]

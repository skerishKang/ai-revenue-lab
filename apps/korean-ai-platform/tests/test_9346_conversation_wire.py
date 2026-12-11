"""B14 overlay writes and provider bodies using only signed and HTTPX fixtures."""
from __future__ import annotations

import json

import httpx
import pytest
from starlette.testclient import TestClient

from app.factory import create_app
from app.pilot import model_admin_ops as ops, model_registry_file, platform
from app.pilot.conversation_policy import turn_depth, validate_model_policies
from app.pilot.google_provider import GOOGLE_PROVIDER_ID
from padiem_ai_core.conversation_bounds import ConversationTurnOptions

from _pilot_lane_paths import chat_surface
from test_9346_provider_register import _signed, post, registry, secret_dir

MODEL = "example-a/m1"
ADMIN = "/api/pilot" + ops.MODEL_APPLY_PATH
REGISTRY = "/api/pilot" + ops.REGISTRY_PATH
AUDIT = "/api/pilot" + ops.AUDIT_PATH
ACTOR = "usr_fixture_operator"


def _policy(**overrides):
    return {
        "depth_supported": True, "depth_default": "normal", "allowed_depths": ["off", "normal", "deep"],
        "depth_wire": "effort", "depth_budgets": {}, "input_default": 100, "input_max": 200,
        **overrides,
    }


def _apply(client, *, grade="max", policy=None):
    return post(client, ADMIN, {"actor_id": ACTOR, "conversation_policy": {
        "tier": grade, "model_id": MODEL, "policy": policy or _policy(),
    }})


def test_overlay_admin_guard_and_audit(registry, secret_dir):
    with TestClient(create_app()) as client:
        unsigned = client.post(ADMIN, json={"actor_id": ACTOR})
        assert unsigned.status_code in (401, 403)
        assert _apply(client).status_code == 200
        refused = _apply(client, policy=_policy(input_max=1001))
        assert refused.status_code == 400 and refused.json()["error"]["code"] == "conversation_policy_invalid"
        assert _apply(client, grade="admin", policy=_policy()).status_code == 400
        toggled = post(client, ADMIN, {"actor_id": ACTOR, "conversation_policy": {"tier": "free", "select_model": True}})
        assert toggled.status_code == 200
        _, headers = _signed({})
        # GET signs the empty body, the same contract as the real relay.
        from app.pilot.service_proof import PROOF_HEADER, PROOF_TIME_HEADER, compute_service_proof
        from test_9346_provider_register import PROOF_SECRET
        headers[PROOF_HEADER] = compute_service_proof(PROOF_SECRET, headers[PROOF_TIME_HEADER], b"")
        settings = client.get(REGISTRY, headers=headers)
        assert settings.status_code == 200, settings.text
        assert settings.json()["conversation_model_selection"] == {
            "free": True, "plus": False, "pro": False, "max": True, "admin": True,
        }
        assert model_registry_file.read_overlay()["models"][0]["conversation_policy"]["max"] == _policy()
        audit = client.get(AUDIT, headers=headers).json()["entries"]
        assert {row["action"] for row in audit} == {"conversation_policy_update"}
        assert {row["tier"] for row in audit} == {"max", "free"}
        assert all(row["actor_id"] == ACTOR and row["changed_fields"] for row in audit)


@pytest.fixture
def recorded_provider(registry, secret_dir, monkeypatch):
    requests = []
    from app.pilot.platform_secrets import get_platform_provider
    spec = get_platform_provider("example-a")
    monkeypatch.setenv(spec.credential_binding_name, "test-fixture-platform-key")
    monkeypatch.setenv("B14_PROVIDER_MODE", "live")
    monkeypatch.setattr(platform, "_request_headers", lambda *_a, **_kw: {"Content-Type": "application/json"})

    def answer(request):
        assert request.url.host == "example-a.example.invalid"
        wire = json.loads(request.content)
        requests.append(wire)
        if wire.get("stream"):
            frame = json.dumps({"id": "fixture", "model": "m1", "choices": [
                {"delta": {"content": "fixture answer"}, "finish_reason": "stop"},
            ]})
            return httpx.Response(200, text="data: " + frame + "\n\ndata: [DONE]\n\n",
                                  headers={"Content-Type": "text/event-stream"})
        return httpx.Response(200, json={"id": "fixture", "model": "m1", "choices": [
            {"message": {"content": "fixture answer"}, "finish_reason": "stop"},
        ]})

    transport = httpx.MockTransport(answer)
    call = platform.call_platform_chat_completions
    async def intercept(**kwargs):
        return await call(**{**kwargs, "transport": transport})
    monkeypatch.setattr(platform, "call_platform_chat_completions", intercept)
    app = create_app()
    app.state.stream_transport = transport
    with TestClient(app) as client:
        yield client, requests


def _turn(client, text, *, depth="deep", input_chars=150, grade="max", administrator=False, stream=False):
    options = ConversationTurnOptions(grade, administrator, len(text), depth, input_chars)
    return post(client, chat_surface(), {
        "model": MODEL, "messages": [{"role": "user", "content": text}], "stream": stream,
        "business14": {"max_retries": 0, "product_tier": "max", "conversation_options": options.to_dict()},
    })


@pytest.mark.parametrize("stream", [False, True])
def test_b14_enforces_range_and_checks_the_provider_request(recorded_provider, stream):
    client, calls = recorded_provider
    assert _apply(client).status_code == 200
    text = "x" * 120 + "끝"
    result = _turn(client, text, stream=stream)
    assert result.status_code == 200, result.text
    assert calls[-1]["reasoning_effort"] == "high"
    assert calls[-1]["messages"][-1]["content"] == text
    assert _turn(client, "skip reasoning", depth="off", stream=stream).status_code == 200
    assert calls[-1]["reasoning_effort"] == "none"

    assert _apply(client, policy=_policy(allowed_depths=["normal"], input_max=120)).status_code == 200
    assert _turn(client, "short reply", stream=stream).status_code == 200
    assert calls[-1]["reasoning_effort"] == "medium"
    refused = _turn(client, text, stream=stream)
    assert refused.status_code == 422, refused.text
    assert refused.json()["error"]["code"] == "input_too_long"
    assert len(calls) == 3

    disabled = post(client, ADMIN, {"model_id": MODEL, "enabled": False, "actor_id": ACTOR})
    assert disabled.status_code == 200
    assert _turn(client, "no model", stream=stream).status_code >= 400
    assert len(calls) == 3


@pytest.mark.anyio
@pytest.mark.parametrize(("wire", "depth", "budget", "expected"), [
    ("level", "deep", {}, {"thinking_level": "high"}),
    ("budget", "off", {"off": 0, "normal": 90, "deep": 180}, {"thinking_budget": 0}),
    ("budget", "normal", {"normal": 90, "deep": 180}, {"thinking_budget": 90}),
    ("budget", "deep", {"normal": 90, "deep": 180}, {"thinking_budget": 180}),
])
async def test_second_compatibility_wire_reaches_fake_provider(
    recorded_provider, monkeypatch, wire, depth, budget, expected,
):
    from dataclasses import replace
    from app.pilot.catalog import CATALOG_BY_ID

    _, calls = recorded_provider
    model = CATALOG_BY_ID[MODEL]
    candidate = _policy(
        allowed_depths=list(budget) or ["normal", "deep"], depth_wire=wire, depth_budgets=budget,
    )
    validate_model_policies({
        "provider_id": GOOGLE_PROVIDER_ID, "context_window": model.context_window,
        "conversation_policy": {"max": candidate},
    }, {})
    monkeypatch.setitem(CATALOG_BY_ID, MODEL, replace(model, conversation_policy={"max": candidate}))
    selected = turn_depth(MODEL, ConversationTurnOptions("max", False, 20, depth), selected_model=MODEL)
    await platform.call_platform_chat_completions(
        model_id=MODEL, upstream_model="m1", provider="fixture", platform_provider_id="example-a",
        messages=[{"role": "user", "content": "fixture"}], conversation_depth=selected,
    )
    assert "reasoning_effort" not in calls[-1]
    assert calls[-1]["extra_body"]["google"]["thinking_config"] == expected


def test_fallback_attempt_honors_requested_depth_when_its_row_allows_it(registry, secret_dir, monkeypatch):
    # #9653: when the selected model fails and a fallback attempt serves the
    # turn, the requested concrete depth still applies when the fallback
    # attempt's grade row allows it; otherwise that row's default clamps it.
    from dataclasses import replace
    from app.pilot.catalog import CATALOG_BY_ID

    model = CATALOG_BY_ID[MODEL]
    fallback = "example-a/m2"
    monkeypatch.setitem(CATALOG_BY_ID, fallback, replace(model, conversation_policy={
        "max": _policy(depth_default="normal", allowed_depths=["normal", "deep"]),
    }))
    turn = ConversationTurnOptions("max", False, 20, "deep", None)
    honored = turn_depth(fallback, turn, selected_model=MODEL)
    assert honored is not None and honored.effort == "high"
    monkeypatch.setitem(CATALOG_BY_ID, fallback, replace(model, conversation_policy={
        "max": _policy(depth_default="normal", allowed_depths=["normal"]),
    }))
    clamped = turn_depth(fallback, turn, selected_model=MODEL)
    assert clamped is not None and clamped.effort == "medium"


def _no_turn(client, text="hello", *, stream=False):
    return post(client, chat_surface(), {
        "model": MODEL, "messages": [{"role": "user", "content": text}], "stream": stream,
        "business14": {"max_retries": 0, "product_tier": "max"},
    })


def _reasoning_supported(monkeypatch):
    from dataclasses import replace
    from app.pilot.catalog import CATALOG_BY_ID

    model = CATALOG_BY_ID[MODEL]
    monkeypatch.setitem(CATALOG_BY_ID, MODEL, replace(
        model, reasoning_supported=True, reasoning_default="high",
    ))


@pytest.mark.parametrize("stream", [False, True])
def test_absent_depth_uses_tier_default(recorded_provider, monkeypatch, stream):
    # #9652: no conversation_options at all -> the tier default depth
    # (normal, hence medium) reaches the provider instead of the model's
    # own reasoning default.
    client, calls = recorded_provider
    assert _apply(client).status_code == 200
    _reasoning_supported(monkeypatch)
    result = _no_turn(client, stream=stream)
    assert result.status_code == 200, result.text
    assert calls[-1]["reasoning_effort"] == "medium"


@pytest.mark.parametrize("stream", [False, True])
def test_absent_depth_unsupported_model_sends_no_effort(recorded_provider, stream):
    client, calls = recorded_provider
    assert _apply(client).status_code == 200
    result = _no_turn(client, stream=stream)
    assert result.status_code == 200, result.text
    assert "reasoning_effort" not in calls[-1]


def test_explicit_depth_unchanged_when_reasoning_supported(recorded_provider, monkeypatch):
    client, calls = recorded_provider
    assert _apply(client).status_code == 200
    _reasoning_supported(monkeypatch)
    assert _turn(client, "explicit deep", depth="deep").status_code == 200
    assert calls[-1]["reasoning_effort"] == "high"
    assert _turn(client, "explicit off", depth="off").status_code == 200
    assert calls[-1]["reasoning_effort"] == "none"

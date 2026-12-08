"""Shared fakes and helpers for the #9586 scout_draft contract tests.

Split out of test_9586_scout_draft.py (#9347) so each test file stays
under the size cap; test bodies are unchanged.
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


def _capturing_handler(store):
    def handler(request):
        store.append(json.loads(request.content))
        return httpx.Response(200, content=_PLAT_SSE_OK,
                              headers={"content-type": "text/event-stream"})
    return handler

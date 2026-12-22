"""#10261 Chat follows the model server's stored grade order, no restart.

Synthetic ids only. No provider call, no network egress. The HTTP tests build
the real app (``create_app``) and send requests through ASGI; the order source
answers the same compact document the model server's effective read returns.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from types import SimpleNamespace

import httpx
import pytest

from app import tier_order_runtime
from app.auth import SESSION_COOKIE, create_session_token
from app.b14_tier_order_source import (
    B14_TIER_ORDER_PATH,
    PROOF_UNCONFIGURED,
    REFUSED,
    TierOrderUnavailable,
    HttpsTierOrderSource,
)
from app.b14_client import ChatStreamEvent
from app.central_model_route_runtime import chat_request_tier_context, resolve_chat_tier_route
from app.config import Settings
from app.main import create_app
from app.model_policy import (
    current_request_tier_id,
    resolve_request_model_policy,
    tier_image_model_ids,
)

ALPHA = "example-a/alpha"
BETA = "example-a/beta"
GAMMA = "example-b/gamma"
DELTA = "example-b/delta"
MESSAGES = [{"role": "user", "content": "안녕하세요"}]
PROOF_SECRET = "order-suite-proof-secret-not-real-000000"
SESSION_SECRET = "order-suite-session-secret-not-real-0000"


def _registry_document() -> dict:
    def row(provider_id: str, upstream: str, capabilities: list[str]) -> dict:
        return {
            "id": f"{provider_id}/{upstream}",
            "provider_id": provider_id,
            "upstream_model": upstream,
            "display_name": upstream.upper(),
            "provider_name": provider_id.upper(),
            "capabilities": capabilities,
            "context_window": 8192,
            "input_price_usd_per_1m": 0.0,
            "output_price_usd_per_1m": 0.0,
            "source": "synthetic",
            "source_checked_at": "2026-12-01",
            "enabled": True,
        }

    return {
        "version": "padiem.models.private.v1",
        "comment": "Synthetic catalog for the #10261 Chat suite.",
        "providers": {
            "example-a": {
                "base_origin": "https://example-a.example.invalid/v1",
                "allowed_hosts": ["example-a.example.invalid"],
                "credential_binding": "PADIEM_B14_CREDENTIAL_01",
            },
            "example-b": {
                "base_origin": "https://example-b.example.invalid/v1",
                "allowed_hosts": ["example-b.example.invalid"],
                "credential_binding": "PADIEM_B14_CREDENTIAL_02",
            },
        },
        "models": [
            row("example-a", "alpha", ["chat"]),
            row("example-a", "beta", ["chat"]),
            row("example-b", "gamma", ["chat", "image"]),
            row("example-b", "delta", ["chat"]),
        ],
        "tiers": {
            "free": {"primary": ALPHA, "fallback": [BETA]},
            "plus": {"primary": GAMMA, "fallback": [ALPHA]},
            "pro": {"primary": BETA, "fallback": [ALPHA]},
            "max": {"primary": GAMMA, "fallback": [BETA]},
            "admin": {"primary": DELTA, "fallback": [ALPHA]},
        },
    }


@pytest.fixture(autouse=True)
def _clean_runtime(tmp_path, monkeypatch):
    base = tmp_path / "registry.json"
    base.write_text(json.dumps(_registry_document()), encoding="utf-8")
    base.chmod(0o600)
    monkeypatch.setenv("PADIEM_MODELS_REGISTRY", str(base))
    monkeypatch.delenv("PADIEM_MODELS_REGISTRY_OVERRIDE", raising=False)
    tier_order_runtime.reset()
    yield
    tier_order_runtime.reset()


def _effective(**overrides) -> dict:
    grades = {
        "free": {"order": [ALPHA, BETA], "image_order": []},
        "plus": {"order": [GAMMA, ALPHA], "image_order": []},
        "pro": {"order": [BETA, ALPHA], "image_order": []},
        "max": {"order": [GAMMA, BETA], "image_order": []},
        "admin": {"order": [DELTA, ALPHA], "image_order": []},
    }
    grades.update(overrides)
    return grades


class FakeOrderSource:
    def __init__(self, effective=None, error=None):
        self.effective = effective if effective is not None else _effective()
        self.error = error
        self.calls = 0

    async def fetch(self):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return {"ok": True, "effective": self.effective}


def _request(source=None, *, state_source=None) -> SimpleNamespace:
    app_state = SimpleNamespace(
        b14_tier_order_source=source,
        central_model_route_store=None,
        central_model_policy_store=None,
    )
    request_state = SimpleNamespace()
    if state_source is not None:
        request_state.b14_tier_order_source = state_source
    return SimpleNamespace(state=request_state, app=SimpleNamespace(state=app_state))


def _run_policy(request, tier):
    async def run():
        async with chat_request_tier_context(request, tier):
            return resolve_request_model_policy(MESSAGES).model_id
    return asyncio.run(run())


# --- the runtime itself ------------------------------------------------------

def test_next_request_follows_the_model_server_order_without_restart():
    source = FakeOrderSource(_effective(free={"order": [ALPHA, BETA], "image_order": []}))
    assert _run_policy(_request(source), "free") == ALPHA
    source.effective = _effective(free={"order": [BETA, ALPHA], "image_order": [GAMMA]})
    assert _run_policy(_request(source), "free") == BETA
    assert source.calls == 2
    assert tier_image_model_ids("free") == (GAMMA,)


def test_admin_grade_primary_follows_the_model_server_order():
    source = FakeOrderSource(_effective(admin={"order": [ALPHA, DELTA], "image_order": []}))
    assert _run_policy(_request(source), "admin") == ALPHA
    source.effective = _effective(admin={"order": [BETA, DELTA], "image_order": []})
    assert _run_policy(_request(source), "admin") == BETA


def test_admin_tier_context_keeps_the_empty_model_binding():
    source = FakeOrderSource()

    async def run():
        async with chat_request_tier_context(_request(source), "admin") as binding:
            return binding

    assert asyncio.run(run()) == ("admin", None)


def test_plus_grade_and_fallback_follow_the_model_server_order():
    source = FakeOrderSource(_effective(plus={"order": [BETA, GAMMA], "image_order": []}))
    resolution = asyncio.run(resolve_chat_tier_route(_request(source), "plus"))
    assert (resolution.ok, resolution.model_id, resolution.fallback_model_id) == (True, BETA, GAMMA)


def test_unreachable_model_server_keeps_the_last_good_order_and_logs(caplog):
    source = FakeOrderSource(_effective(free={"order": [BETA, ALPHA], "image_order": []}))
    assert _run_policy(_request(source), "free") == BETA
    source.error = TierOrderUnavailable("b14_tier_order_unreachable")
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="app.tier_order_runtime"):
        assert _run_policy(_request(source), "free") == BETA
    assert any("b14_tier_order_unreachable" in r.getMessage() for r in caplog.records)


def test_before_any_order_was_fetched_a_failing_source_answers_the_registry_order():
    source = FakeOrderSource(error=TierOrderUnavailable("b14_tier_order_unreachable"))
    resolution = asyncio.run(resolve_chat_tier_route(_request(source), "pro"))
    assert (resolution.ok, resolution.model_id) == (True, BETA)
    assert source.calls >= 1


def test_no_configured_source_keeps_the_registry_order():
    resolution = asyncio.run(resolve_chat_tier_route(_request(None), "pro"))
    assert (resolution.ok, resolution.model_id) == (True, BETA)


def test_the_connection_is_read_from_app_state_not_request_state():
    on_app = FakeOrderSource(_effective(free={"order": [BETA, ALPHA], "image_order": []}))
    on_request = FakeOrderSource(_effective(free={"order": [ALPHA, BETA], "image_order": []}))
    request = _request(on_app, state_source=on_request)
    assert _run_policy(request, "free") == BETA
    assert on_app.calls == 1 and on_request.calls == 0


def test_one_user_request_reads_the_order_once():
    source = FakeOrderSource()
    request = _request(source)

    async def run():
        async with chat_request_tier_context(request, "free"):
            first = resolve_request_model_policy(MESSAGES).model_id
            # A second resolver call inside the same request reads the same table.
            resolution = await resolve_chat_tier_route(request, "free")
            return first, resolution.model_id

    first, second = asyncio.run(run())
    assert first == second == ALPHA
    assert source.calls == 1


def test_only_a_grade_primary_joins_the_executable_set_from_a_runtime_order():
    effective = {
        "free": {"order": [ALPHA, BETA], "image_order": []},
        "plus": {"order": [GAMMA], "image_order": []},
        "pro": {"order": [GAMMA], "image_order": []},
        "max": {"order": [GAMMA], "image_order": []},
        "admin": {"order": [DELTA], "image_order": []},
    }
    source = FakeOrderSource(effective)
    assert _run_policy(_request(source), "free") == ALPHA
    from app import model_policy
    assert model_policy.model_policy_is_executable(ALPHA) is True
    # A fallback member of the order stays out, as in main.
    assert model_policy.model_policy_is_executable(BETA) is False
    # Capabilities outside the import-time table stay as main had them.
    assert model_policy.model_supports(GAMMA, "image") is False


def test_a_new_primary_from_the_stored_order_passes_the_chat_gate_but_only_admin_gets_the_admin_exemption():
    source = FakeOrderSource(_effective(
        free={"order": [BETA, ALPHA], "image_order": []},
        admin={"order": [ALPHA, DELTA], "image_order": []},
    ))
    assert _run_policy(_request(source), "free") == BETA
    from app import model_policy, tier_identity_client
    from app.model_policy import request_tier_context

    assert model_policy.model_policy_is_executable(BETA) is True
    admin_model = model_policy.current_admin_model_id()
    assert admin_model == ALPHA

    async def admin_check():
        async with chat_request_tier_context(_request(source), "admin"):
            return tier_identity_client._verified_admin_exact_dispatch(
                resolve_request_model_policy(MESSAGES).model_id)

    async def member_check():
        with request_tier_context("free", model_id=ALPHA):
            return tier_identity_client._verified_admin_exact_dispatch(ALPHA)

    assert asyncio.run(admin_check()) is True
    assert asyncio.run(member_check()) is False


# --- the source itself -------------------------------------------------------

def test_https_source_refuses_without_origin_or_proof_secret():
    with pytest.raises(TierOrderUnavailable) as no_origin:
        asyncio.run(HttpsTierOrderSource(None, PROOF_SECRET).fetch())
    assert no_origin.value.code == "b14_tier_order_unconfigured"
    with pytest.raises(TierOrderUnavailable) as no_secret:
        asyncio.run(HttpsTierOrderSource("https://b14.example", "short").fetch())
    assert no_secret.value.code == PROOF_UNCONFIGURED


def test_https_source_signs_the_read_and_refuses_a_non_200():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, request.headers.get("x-padiem-b14-proof")))
        if len(seen) == 1:
            return httpx.Response(200, json={"ok": True, "effective": _effective()})
        return httpx.Response(401, json={"error": {"code": "b14_service_proof_required"}})

    async def run():
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            source = HttpsTierOrderSource("https://b14.example", PROOF_SECRET, client=client)
            payload = await source.fetch()
            with pytest.raises(TierOrderUnavailable) as refused:
                await source.fetch()
            return payload, refused.value.code

    payload, code = asyncio.run(run())
    assert payload["effective"]["free"]["order"] == [ALPHA, BETA]
    assert code == REFUSED
    assert seen[0][:2] == ("GET", B14_TIER_ORDER_PATH)
    assert seen[0][2] and len(seen[0][2]) == 64


def test_https_source_reuses_one_client_across_reads(monkeypatch):
    created = []
    body = json.dumps({"ok": True, "effective": _effective()}).encode("utf-8")

    class _Response:
        status_code = 200

        async def aiter_bytes(self):
            yield body

    class _Stream:
        async def __aenter__(self):
            return _Response()

        async def __aexit__(self, *exc):
            return False

    class _Client:
        is_closed = False

        def __init__(self, **kwargs):
            created.append(kwargs)

        def stream(self, *args, **kwargs):
            return _Stream()

        async def aclose(self):
            return None

    import httpx as httpx_module

    monkeypatch.setattr(httpx_module, "AsyncClient", _Client)
    source = HttpsTierOrderSource("https://b14.example", PROOF_SECRET)

    async def run():
        await source.fetch()
        await source.fetch()
        await source.aclose()

    asyncio.run(run())
    assert len(created) == 1


def test_https_source_gives_up_after_one_second():
    async def handler(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(3)
        return httpx.Response(200, json={"ok": True, "effective": _effective()})

    async def run():
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            source = HttpsTierOrderSource("https://b14.example", PROOF_SECRET, client=client)
            started = time.monotonic()
            with pytest.raises(TierOrderUnavailable) as failed:
                await source.fetch()
            return failed.value.code, time.monotonic() - started

    code, elapsed = asyncio.run(run())
    assert code == "b14_tier_order_unreachable"
    assert elapsed < 1.6


# --- the real app over HTTP --------------------------------------------------

class CapturingClient:
    def __init__(self):
        self.models: list[tuple[str, str | None]] = []

    def _record(self, messages):
        policy = resolve_request_model_policy(messages)
        self.models.append((policy.model_id, current_request_tier_id()))

    async def complete(self, messages, **_kwargs):
        self._record(messages)
        return {"answer": "시험 답변"}

    async def stream_text_auto(self, messages, **_kwargs):
        self._record(messages)
        yield ChatStreamEvent(delta_content="시험 답변")
        yield ChatStreamEvent(done=True)


def _mock_app(source):
    app = create_app(Settings(runtime_mode="mock"))
    client = CapturingClient()
    app.state.b14_client = client
    app.state.usage_gate_enforced = False
    app.state.b14_tier_order_source = source
    return app, client


async def _post_stream(app, payload):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
    ) as client:
        return await client.post("/api/chat/stream", json=payload)


def test_http_free_grade_starts_on_the_registry_model_then_follows_the_order():
    source = FakeOrderSource(_effective(free={"order": [BETA, ALPHA], "image_order": []}))
    app, client = _mock_app(source)
    first = asyncio.run(_post_stream(app, {"messages": MESSAGES}))
    assert first.status_code == 200, first.text
    assert client.models[-1][0] == BETA
    assert source.calls == 1
    source.effective = _effective(free={"order": [GAMMA, ALPHA], "image_order": []})
    second = asyncio.run(_post_stream(app, {"messages": MESSAGES}))
    assert second.status_code == 200, second.text
    assert client.models[-1][0] == GAMMA
    assert source.calls == 2


def test_http_plus_grade_follows_the_order():
    source = FakeOrderSource(_effective(plus={"order": [BETA, GAMMA], "image_order": []}))
    app, client = _mock_app(source)
    response = asyncio.run(_post_stream(app, {"tier": "plus", "messages": MESSAGES}))
    assert response.status_code == 200, response.text
    assert client.models[-1] == (BETA, "plus")


def test_http_admin_grade_follows_the_order():
    class _AdminStore:
        async def is_google_admin(self, user_id):
            return True

    source = FakeOrderSource(_effective(admin={"order": [ALPHA, DELTA], "image_order": []}))
    app, client = _mock_app(source)
    app.state.b66_member_admin_store = _AdminStore()
    response = asyncio.run(_post_stream(app, {"tier": "admin", "messages": MESSAGES}))
    assert response.status_code == 200, response.text
    assert client.models[-1] == (ALPHA, "admin")
    assert source.calls == 1


def test_http_app_without_a_registered_connection_keeps_the_registry_model():
    from app.model_policy import FREE_B14_MODEL_ID

    app, client = _mock_app(None)
    assert app.state.b14_tier_order_source is None
    response = asyncio.run(_post_stream(app, {"messages": MESSAGES}))
    assert response.status_code == 200, response.text
    # No fetched order: main's own import-time registry answer, nothing else.
    assert client.models[-1][0] == FREE_B14_MODEL_ID


def test_http_no_stored_order_answers_the_registry_model():
    # Empty effective override with no order file is the same as the registry.
    source = FakeOrderSource(_effective(free={"order": [ALPHA, BETA], "image_order": []}))
    app, client = _mock_app(source)
    response = asyncio.run(_post_stream(app, {"messages": MESSAGES}))
    assert response.status_code == 200, response.text
    assert client.models[-1][0] == ALPHA


def test_http_image_request_follows_the_stored_image_order(monkeypatch):
    from app import b14_client, chat_routes

    monkeypatch.setattr(chat_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(chat_routes, "current_user_id", lambda request: "usr_" + "7" * 32)
    monkeypatch.setattr(chat_routes, "model_supports", lambda model_id, capability: False)
    monkeypatch.setattr(b14_client, "model_supports", lambda model_id, capability: False)
    seen = []

    async def handler(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={
            "choices": [{"message": {"role": "assistant", "content": "답변"}}],
            "business14": {"request_id": "b14req_synthetic", "route_mode": "manual",
                           "selected_model": GAMMA, "selected_provider": "synthetic"},
        })

    png = b"\x89PNG\r\n\x1a\nsynthetic"
    payload = {
        "tier": "free",
        "messages": [{"role": "user", "content": "이 사진을 설명해줘"}],
        "attachments": [{
            "type": "image", "name": "photo.png", "media_type": "image/png",
            "base64": base64.b64encode(png).decode("ascii"),
        }],
    }

    def run(effective):
        source = FakeOrderSource(effective)
        app = create_app(
            Settings(runtime_mode="b14", b14_base_url="https://b14.example"),
            transport=httpx.MockTransport(handler),
        )
        app.state.b14_tier_order_source = source

        async def go():
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test",
            ) as client:
                return await client.post("/api/chat", json=payload), source.calls

        return asyncio.run(go())

    without_order, calls_without = run(_effective(free={"order": [ALPHA, BETA], "image_order": []}))
    assert without_order.status_code == 503
    assert without_order.json()["error"]["code"] == "image_model_unavailable"
    assert calls_without == 1
    with_order, calls_with = run(_effective(free={"order": [ALPHA, BETA], "image_order": [GAMMA]}))
    assert with_order.status_code == 200, with_order.text
    assert calls_with == 1
    assert seen[-1]["business14"]["product_tier"] == "free"


def test_http_claw_readiness_follows_the_stored_order(monkeypatch):
    from app import auth_routes, owner_model_preview_routes

    monkeypatch.setattr(auth_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(auth_routes, "current_user_id", lambda request: "usr_" + "5" * 32)

    async def allow(request, *args):
        return None

    monkeypatch.setattr(owner_model_preview_routes, "selected_grade_denial", allow)
    monkeypatch.setattr(owner_model_preview_routes, "selected_admin_denial", allow)

    class _Resolver:
        def __init__(self, rows):
            self.rows = rows

        async def list_selectable_models(self):
            return list(self.rows)

    def ask(effective, tier, listed):
        source = FakeOrderSource(effective)
        app = create_app(Settings(runtime_mode="mock"))
        app.state.b14_model_choice_resolver = _Resolver(listed)
        app.state.b14_tier_order_source = source
        owner_model_preview_routes.clear_roster_cache()

        async def go():
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test",
            ) as client:
                return await client.get("/api/claw/verified-model-choices", params={"tier": tier})

        return asyncio.run(go()), source.calls

    listed_new_admin = [{"model_id": BETA, "name": "Beta"}]
    before, _ = ask(_effective(admin={"order": [DELTA, ALPHA], "image_order": []}),
                    "admin", listed_new_admin)
    assert before.status_code == 200, before.text
    assert before.json()["available"] is False
    after, calls = ask(_effective(admin={"order": [BETA, DELTA], "image_order": []}),
                       "admin", listed_new_admin)
    assert after.status_code == 200, after.text
    assert after.json()["available"] is True
    assert calls == 1
    listed_new_free = [{"model_id": DELTA, "name": "Delta"}]
    free_before, _ = ask(_effective(free={"order": [ALPHA, BETA], "image_order": []}),
                         "free", listed_new_free)
    assert free_before.json()["available"] is False
    free_after, _ = ask(_effective(free={"order": [DELTA, ALPHA], "image_order": []}),
                        "free", listed_new_free)
    assert free_after.json()["available"] is True


def test_local_cpython_build_registers_the_https_order_source(tmp_path, monkeypatch):
    import os
    from app import local_cpython

    for name in tuple(os.environ):
        if name.startswith(("PADIEM_", "PC_QUEUE_", "B14_")):
            monkeypatch.delenv(name)
    env = {
        "PADIEM_LOCAL_DEV": "1",
        "PADIEM_CHAT_RUNTIME_MODE": "b14",
        "PADIEM_CHAT_AUTH_MODE": "off",
        "PADIEM_CHAT_WEB_PROVIDER": "off",
        "PADIEM_CHAT_PUBLIC_BASE_URL": "http://127.0.0.1:8773",
        "PADIEM_CHAT_SESSION_SECRET": SESSION_SECRET,
        "PADIEM_CHAT_LOCAL_DATA_DIR": str(tmp_path),
        "PADIEM_B14_SERVICE_PROOF_SECRET": "synthetic-order-proof-secret-000000000",
        "B14_UPSTREAM_MODE": "loopback",
        "B14_UPSTREAM_URL": "http://127.0.0.1:8789",
    }
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    app = local_cpython.build_app()
    assert type(app.state.b14_tier_order_source).__name__ == "HttpsTierOrderSource"


# --- the admin relay on the existing admin authority -------------------------

class _GlobalAdmin:
    def __init__(self, allowed=True):
        self.allowed = allowed

    async def is_global_model_admin(self, *, user_id: str):
        return self.allowed


class _RelaySource:
    def __init__(self, payload):
        self.payload = payload
        self.calls = []

    async def call(self, path, payload=None):
        self.calls.append((path, payload))
        return 200, {"ok": True, **self.payload}


def _relay_app(source, *, admin_allowed=True):
    settings = Settings.from_values(
        runtime_mode="mock", auth_mode="password", public_base_url="https://chat.example.test",
        session_secret=SESSION_SECRET, session_max_age_seconds=3600,
    )
    app = create_app(
        settings=settings, history_store=SimpleNamespace(),
        central_model_admin_authorizer=_GlobalAdmin(admin_allowed),
    )
    app.state.b14_model_ops_source = source
    token = create_session_token(settings, "usr_order_owner", canonical_session_id=None)
    return app, settings, token


def _call_relay(app, settings, method: str, path: str, token: str, body=None):
    async def run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://chat.example.test",
        ) as client:
            client.cookies.set(SESSION_COOKIE, token)
            headers = {"Origin": "https://chat.example.test", "Accept": "application/json"}
            return await client.request(method, path, json=body, headers=headers)
    return asyncio.run(run())


def test_admin_relay_reads_saves_and_reverts_through_the_signed_lane():
    from app.b14_model_ops_source import MODEL_ORDER_PATH, MODEL_ORDER_REVERT_PATH

    view = {"version": 2, "status": "ok", "reason": None, "updated_at": "2026-12-22T00:00:00+00:00",
            "stored": {}, "effective": {}, "defaults": {}, "history": [], "skipped": []}
    source = _RelaySource(view)
    app, settings, token = _relay_app(source)
    read = _call_relay(app, settings, "GET", "/api/admin/model-admin/model-order", token)
    assert read.status_code == 200 and read.json()["version"] == 2
    saved = _call_relay(app, settings, "POST", "/api/admin/model-admin/model-order", token,
                        {"expected_version": 2, "recover": True, "grades": {}})
    assert saved.status_code == 200
    reverted = _call_relay(app, settings, "POST", "/api/admin/model-admin/model-order/revert", token,
                           {"expected_version": 3, "history_version": 1})
    assert reverted.status_code == 200
    paths = [path for path, _payload in source.calls]
    assert paths == [MODEL_ORDER_PATH, MODEL_ORDER_PATH, MODEL_ORDER_REVERT_PATH]
    assert source.calls[1][1]["expected_version"] == 2
    assert source.calls[1][1]["recover"] is True
    assert source.calls[2][1]["history_version"] == 1


def test_admin_relay_refuses_a_member_without_the_admin_authority():
    source = _RelaySource({"version": 0})
    app, settings, token = _relay_app(source, admin_allowed=False)
    refused = _call_relay(app, settings, "GET", "/api/admin/model-admin/model-order", token)
    assert refused.status_code == 403
    write = _call_relay(app, settings, "POST", "/api/admin/model-admin/model-order", token,
                        {"expected_version": 0, "grades": {}})
    assert write.status_code == 403
    assert source.calls == []

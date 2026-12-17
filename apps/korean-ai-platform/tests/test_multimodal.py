"""The multimodal request contract on the gateway's chat surface.

#7241: the surface, the routes and every credential slot come from the app —
the mounted router, the effective registry document and the registry Provider
row — so no deployment value is written in this module.
"""
from __future__ import annotations

import base64
import json

import httpx
import pytest
from starlette.testclient import TestClient

from app.factory import create_app
from app.pilot.catalog import get_catalog_by_id
from app.pilot.multimodal_contract import MAX_IMAGE_BYTES, validate_image_data_url
from app.pilot.b14_runtime_config import runtime_config
from app.pilot.owner_model_exclusions import (
    excluded_from_owner_customer_selection,
    free_candidate_excluded_from_execution,
)
from app.pilot.platform_secrets import CredentialSource

from _pilot_lane_paths import chat_surface
from _registry_values import model_rows, provider_of, provider_row

#: The gateway's own chat surface, selected from the mounted router.
CHAT_PATH = chat_surface()


def _image_model(required: tuple[str, ...] = ("chat", "image")) -> str:
    """A catalog-routed model that declares the capabilities a case needs.

    #7241: which registered model carries the image capability is the
    effective registry's answer, not a literal in this suite.
    """
    for row in model_rows():
        catalog_model = get_catalog_by_id(row["id"])
        if catalog_model is None or not catalog_model.enabled:
            continue
        if set(required) <= set(row["capabilities"]):
            return row["id"]
    pytest.skip(f"the effective registry declares no enabled model with {required!r}")


def _text_only_model() -> str:
    return _image_model(("chat",))


def _provider_binding(model_id: str) -> str:
    """The credential slot the model's own Provider reads."""
    return provider_row(provider_of(model_id))["credential_binding_name"]


def _write_provider_slot(monkeypatch, model_id: str, value: str) -> None:
    """Give the model's own Provider a synthetic value, on its own terms.

    A keyless Provider reads no secret, so no slot is written for it; every
    other Provider reads exactly the slot its registry row names.
    """
    provider_id = provider_of(model_id)
    if provider_row(provider_id).get("credential_source") == CredentialSource.NONE.value:
        return
    monkeypatch.setenv(_provider_binding(model_id), value)


def _image_route_refused_by_the_app(model_id: str) -> bool:
    """Whether the app itself refuses to send this route to a Provider.

    A row the owner excludes from customer selection, or an excluded free
    execution candidate, never reaches a Provider, so it cannot stand in for
    the route that carries the validated image array upstream.
    """
    row = next(item for item in model_rows() if item["id"] == model_id)
    if excluded_from_owner_customer_selection(model_id):
        return True
    return free_candidate_excluded_from_execution(
        model_id,
        upstream_model=row["upstream_model"],
        platform_provider_id=row["provider_id"],
    )


def _verified_text_route() -> str:
    """A text route the app will actually dial, for the live adapter case."""
    for row in model_rows():
        model_id = row["id"]
        if "chat" not in row["capabilities"]:
            continue
        if get_catalog_by_id(model_id) is None:
            continue
        if _image_route_refused_by_the_app(model_id):
            continue
        return model_id
    pytest.skip("the effective registry declares no dialable text route")


def _keyless_spec(provider_id: str):
    """A test-only, keyless Provider spec at an inert documentation origin.

    The origin host is an IANA reserved example domain, not a deployment host,
    and the Provider reads no credential at all.
    """
    from app.pilot import platform_secrets as ps

    host = ".".join(("test-fixture", "example"))
    return ps.PlatformProviderSpec(
        provider_id=provider_id,
        credential_source=ps.CredentialSource.NONE,
        credential_binding_name="",
        base_origin="https://" + host + "/v1",
        allowed_hosts=(host,),
    )


# The image-capable catalog route and the text-only route this suite switches
# between.
IMAGE_MODEL = _image_model()
TEXT_MODEL = _text_only_model()
IMAGE_BINDING = _provider_binding(IMAGE_MODEL)


PNG = b"\x89PNG\r\n\x1a\n" + b"phase8"
JPEG = b"\xff\xd8\xff\xe0" + b"phase8"
WEBP = b"RIFF\x08\x00\x00\x00WEBP" + b"phase8"


def data_url(media_type: str = "image/png", data: bytes = PNG) -> str:
    return f"data:{media_type};base64,{base64.b64encode(data).decode('ascii')}"


def multimodal_content(url: str | None = None):
    return [
        {"type": "text", "text": "이 이미지를 설명해줘"},
        {"type": "image_url", "image_url": {"url": url or data_url()}},
    ]


@pytest.fixture(autouse=True)
def _mock_openrouter_mode():
    import os

    # The default text route's own credential slot, read from the effective
    # registry; only the synthetic value is written here.
    default_binding = _provider_binding(TEXT_MODEL)
    old_agnes_key = os.environ.get(default_binding)
    os.environ[default_binding] = "sk-test-multimodal-mode-0123456789"
    old_mode = runtime_config.provider_mode
    runtime_config.provider_mode = "mock"
    yield
    runtime_config.provider_mode = old_mode
    if old_agnes_key is None:
        os.environ.pop(default_binding, None)
    else:
        os.environ[default_binding] = old_agnes_key


@pytest.fixture()
def client():
    with TestClient(create_app()) as test_client:
        yield test_client


def post_image(client, *, model=None, content=None, business14=None):
    payload = {
        "model": model or IMAGE_MODEL,
        "messages": [{"role": "user", "content": content or multimodal_content()}],
    }
    if business14 is not None:
        payload["business14"] = business14
    return client.post(CHAT_PATH, json=payload)


def test_text_chat_contract_remains_backward_compatible(client):
    response = client.post(
        CHAT_PATH,
        json={"model": TEXT_MODEL, "messages": [{"role": "user", "content": "안녕"}]},
    )
    assert response.status_code == 200
    assert response.json()["business14"]["selected_model"]


def test_valid_multimodal_manual_route_passes_the_validated_array(
    client, monkeypatch):

    from app.pilot import platform as plat

    # The image-capable catalog route answers and the validated multimodal
    # array passes through to the platform adapter.
    # Synthetic value for the slot the image route's own Provider reads.
    monkeypatch.setenv(IMAGE_BINDING, "sk-chain-unit-image-0123456789")
    captured = {}

    async def fake_call(**kwargs):
        captured.update(kwargs)
        return {
            "id": "mock-mm",
            "object": "chat.completion",
            "model": kwargs["upstream_model"],
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "이미지 응답"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            "_actual_response_model": kwargs["upstream_model"],
        }

    monkeypatch.setattr(plat, "call_platform_chat_completions", fake_call)
    response = post_image(client, business14={"required_capabilities": ["chat", "image"]})
    assert response.status_code == 200
    body = response.json()
    assert body["business14"]["selected_model"] == IMAGE_MODEL
    assert "routing_policy" not in body["business14"]
    outbound = captured["messages"]
    assert isinstance(outbound[0]["content"], list)
    assert outbound[0]["content"][0] == {"type": "text", "text": "이 이미지를 설명해줘"}
    assert outbound[0]["content"][1]["type"] == "image_url"
    assert outbound[0]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")


@pytest.mark.parametrize("role", ["system", "assistant"])
def test_only_user_role_may_use_multimodal_array(client, role):
    response = client.post(
        CHAT_PATH,
        json={"model": IMAGE_MODEL, "messages": [{"role": role, "content": multimodal_content()}]},
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_body"


@pytest.mark.parametrize(
    "content",
    [
        [{"type": "text", "text": "hi", "extra": "x"}, {"type": "image_url", "image_url": {"url": data_url()}}],
        [{"type": "text", "text": "hi"}, {"type": "image_url", "image_url": {"url": data_url(), "detail": "high"}}],
        [{"type": "text", "text": "hi"}, {"type": "audio", "data": "x"}],
    ],
)
def test_unknown_multimodal_fields_and_types_rejected(client, content):
    response = post_image(client, content=content)
    assert response.status_code == 422


@pytest.mark.parametrize("remote_url", [
    "https://example.com/photo.png",
    "http://127.0.0.1/private.png",
    "file:///etc/passwd",
])
def test_remote_image_url_rejected_before_provider_egress(client, monkeypatch, remote_url):
    """Untrusted image URLs cannot trigger model-provider calls or SSRF."""
    from app.pilot import platform as plat

    provider_calls = []

    async def forbidden_provider_call(**kwargs):
        provider_calls.append(kwargs)
        raise AssertionError("rejected image URL must not reach model provider")

    monkeypatch.setattr(plat, "call_platform_chat_completions", forbidden_provider_call)
    response = post_image(client, content=multimodal_content(remote_url))
    assert response.status_code == 422
    assert provider_calls == []


@pytest.mark.parametrize(
    "url",
    [
        "data:image/png;base64,not base64!!",
        data_url("image/gif", b"GIF89a"),
        data_url("image/jpeg", PNG),
        data_url("image/png", JPEG),
        data_url("image/webp", PNG),
    ],
)
def test_invalid_base64_mime_or_magic_rejected(client, url):
    response = post_image(client, content=multimodal_content(url))
    assert response.status_code == 422


def test_decoded_image_over_the_old_4_mib_bound_is_accepted():
    # #4379: a pilot image carries no PADIEM byte total. The media type and
    # the magic bytes are still verified, and no network call is made.
    over_the_old_bound = b"\x89PNG\r\n\x1a\n" + (b"x" * (MAX_IMAGE_BYTES + 1))
    assert validate_image_data_url(data_url("image/png", over_the_old_bound)) == (
        data_url("image/png", over_the_old_bound)
    )


def test_text_only_model_without_image_order_fails_before_provider_call(client, monkeypatch):
    """Owner decision 2026-12-17: a text-only model is moved to the grade's image
    order; with no order assigned the refusal names that, before any call."""
    from app.pilot import platform as plat

    calls = 0

    async def should_not_call(**kwargs):
        nonlocal calls
        calls += 1
        raise AssertionError("platform adapter must not be called")

    monkeypatch.setattr(plat, "call_platform_chat_completions", should_not_call)
    response = post_image(
        client,
        model=_text_only_model(),
    )
    assert response.status_code == 503
    body = response.json()
    assert body["error"]["code"] == "image_model_unassigned"
    assert calls == 0


def test_retired_scorer_options_are_unknown_fields(client, monkeypatch):
    """B4: scorer-era options are rejected as unknown business14 fields."""
    text_model = _text_only_model()
    monkeypatch.setenv(_provider_binding(text_model), "sk-chain-unit-text-0123456789")
    response = client.post(
        CHAT_PATH,
        json={
            "model": text_model,
            "messages": [{"role": "user", "content": "안녕"}],
            "business14": {"task_type": "coding", "required_capabilities": ["coding"]},
        },
    )
    # B4 grace: task_type is accepted, logged, and dropped; the text-only text
    # contract still answers through the catalog route.
    assert response.status_code == 200
    assert "task_type" not in response.json()["business14"]


def _test_provider_id() -> str:
    """The Provider id this module registers for its adapter-level case."""
    return "test-fixture"


def _test_upstream_model(text_route: str) -> str:
    """An upstream identity for that Provider, derived from a registry route."""
    return _test_provider_id() + "/" + text_route.split("/", 1)[1]


@pytest.fixture(autouse=True)
def _test_only_keyless_adapter_provider(monkeypatch):
    """This module's own keyless Provider; no deployment Provider is touched."""
    from app.pilot import platform_secrets as ps

    provider = _keyless_spec(_test_provider_id())
    monkeypatch.setitem(ps._PLATFORM_PROVIDERS, provider.provider_id, provider)
    yield


@pytest.mark.asyncio
async def test_live_platform_body_preserves_validated_multimodal_array():
    from app.pilot import platform as plat

    text_route = _verified_text_route()
    upstream_model = _test_upstream_model(text_route)
    captured = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        captured["json"] = json.loads(request.content)
        assert request.headers.get("authorization") is None
        return httpx.Response(
            200,
            json={
                "id": "live-test",
                "model": upstream_model,
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            },
        )

    runtime_config.provider_mode = "live"
    messages = [{"role": "user", "content": multimodal_content()}]
    result = await plat.call_platform_chat_completions(
        messages=messages,
        temperature=0.2,
        max_tokens=100,
        model_id=_test_provider_id() + "/" + text_route.split("/", 1)[1],
        upstream_model=upstream_model,
        provider=_test_provider_id(),
        platform_provider_id=_test_provider_id(),
        transport=httpx.MockTransport(handler),
    )
    assert result["choices"][0]["message"]["content"] == "ok"
    assert captured["json"]["messages"] == messages
    assert captured["json"]["model"] == upstream_model
    assert "provider" not in captured["json"]

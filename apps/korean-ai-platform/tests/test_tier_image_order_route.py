"""Owner decision 2026-12-17: a request carrying an image follows its grade's image order.

A text request keeps the grade's text roster exactly. An image request that
names no model takes the order's first model; one that names an image-capable
model keeps it; one that names a model unable to read an image is moved to the
order's first model. The rest of the order is the recovery list, and the text
roster is never walked for an image. An empty order refuses with
``image_model_unassigned`` before any Provider request. All ids are synthetic.
"""
from __future__ import annotations

import asyncio
import base64
from dataclasses import replace

import pytest
from starlette.testclient import TestClient

from app.factory import create_app
from app.pilot import gateway as gw
from app.pilot import router_core as rcore
from app.pilot import tier_fallback
from app.pilot.b14_runtime_config import runtime_config as rcfg
from app.pilot.errors import ImageModelUnassigned, UpstreamServerError
from app.pilot.multimodal_contract import install_gateway_multimodal_contract
from _pilot_lane_paths import chat_surface

# The image contract wraps the canonical validator when the app is built; the
# unit cases below call that validator directly, so install it the same way.
install_gateway_multimodal_contract(gw)

PROVIDER_ID = "image-order-synthetic"
TEXT_PRIMARY = f"{PROVIDER_ID}/text-primary"
TEXT_FALLBACK = f"{PROVIDER_ID}/text-fallback"
IMAGE_FIRST = f"{PROVIDER_ID}/image-first"
IMAGE_SECOND = f"{PROVIDER_ID}/image-second"
IMAGE_OTHER = f"{PROVIDER_ID}/image-other"
SECRET_PROVIDER_ID = "image-order-secret-synthetic"
SECRET_FIRST = f"{SECRET_PROVIDER_ID}/image-first"
SECRET_SECOND = f"{SECRET_PROVIDER_ID}-b/image-second"

_TEXT = frozenset({"chat", "free"})
_IMAGE = frozenset({"chat", "image"})
_ORDERS: dict[str, tuple[str, ...]] = {}

PNG = b"\x89PNG\r\n\x1a\n" + b"image-order"
IMAGE_CONTENT = [
    {"type": "text", "text": "이 사진을 읽어줘"},
    {"type": "image_url", "image_url": {
        "url": "data:image/png;base64," + base64.b64encode(PNG).decode("ascii")}},
]


@pytest.fixture(autouse=True)
def _grade_orders(monkeypatch):
    import app.pilot.catalog as cat
    from app.pilot import platform_secrets as ps

    base = next(iter(cat.CATALOG_BY_ID.values()))
    keyless = ps.PlatformProviderSpec(
        provider_id=PROVIDER_ID, credential_source=ps.CredentialSource.NONE,
        credential_binding_name="", base_origin="https://image-order.example/v1",
        allowed_hosts=("image-order.example",),
    )
    monkeypatch.setitem(ps._PLATFORM_PROVIDERS, PROVIDER_ID, keyless)
    for model_id, capabilities in (
        (TEXT_PRIMARY, _TEXT), (TEXT_FALLBACK, _TEXT),
        (IMAGE_FIRST, _IMAGE), (IMAGE_SECOND, _IMAGE), (IMAGE_OTHER, _IMAGE),
    ):
        monkeypatch.setitem(cat.CATALOG_BY_ID, model_id, replace(
            base, model_id=model_id, upstream_model=model_id + "-upstream",
            provider="Synthetic Provider", platform_provider_id=PROVIDER_ID,
            capabilities=capabilities, enabled=True,
        ))
    monkeypatch.setattr(tier_fallback, "effective_tier_primaries",
                        lambda: {"free": TEXT_PRIMARY, "plus": TEXT_PRIMARY})
    monkeypatch.setattr(tier_fallback, "effective_tier_fallback",
                        lambda: {"free": (TEXT_FALLBACK,), "plus": (TEXT_PRIMARY, TEXT_FALLBACK)})
    _ORDERS.clear()
    _ORDERS.update({"free": (IMAGE_FIRST, IMAGE_SECOND), "plus": (IMAGE_OTHER,)})
    monkeypatch.setattr(tier_fallback, "tier_image_order", lambda grade: _ORDERS.get(grade, ()))
    saved_mode = rcfg.provider_mode
    yield
    rcfg.provider_mode = saved_mode


def _image_body(model: str | None = None, tier: str | None = "free", **opts) -> dict:
    body: dict = {"messages": [{"role": "user", "content": IMAGE_CONTENT}]}
    if model is not None:
        body["model"] = model
    business14 = dict(opts)
    if tier is not None:
        business14["product_tier"] = tier
    if business14:
        body["business14"] = business14
    return body


def _fallback_ids(decision) -> list[str]:
    return [row["model_id"] for row in decision.eligible_fallback]


def test_a_text_request_keeps_the_text_roster_and_no_image_marker():
    body = gw._validate_body({
        "messages": [{"role": "user", "content": "안녕"}],
        "business14": {"product_tier": "free"},
    })
    assert body["model"] == TEXT_PRIMARY
    assert "image_input" not in body
    decision = rcore.resolve_route(body["model"], body["business14"])
    assert _fallback_ids(decision) == [TEXT_FALLBACK]
    assert not any(code.startswith("owner_selected_image_order") for code in decision.reason_codes)


def test_an_image_request_without_a_model_takes_the_first_image_model():
    body = gw._validate_body(_image_body())
    assert body["model"] == IMAGE_FIRST
    assert body["requested_model_id"] is None
    assert body["image_input"] is True
    decision = rcore.resolve_route(body["model"], body["business14"], image_input=True)
    assert _fallback_ids(decision) == [IMAGE_SECOND]
    assert "owner_selected_image_order:free" in decision.reason_codes


def test_a_named_image_capable_model_is_kept_and_stays_pinned():
    body = gw._validate_body(_image_body(IMAGE_OTHER))
    assert body["model"] == IMAGE_OTHER
    assert "requested_model_id" not in body
    decision = rcore.resolve_route(body["model"], body["business14"], image_input=True)
    assert _fallback_ids(decision) == []


def test_a_named_model_unable_to_read_an_image_moves_to_the_first_image_model():
    body = gw._validate_body(_image_body(TEXT_PRIMARY))
    assert body["model"] == IMAGE_FIRST
    assert body["requested_model_id"] == TEXT_PRIMARY
    decision = rcore.resolve_route(body["model"], body["business14"], image_input=True)
    # The image order is the recovery list; the text roster is never walked.
    assert _fallback_ids(decision) == [IMAGE_SECOND]


def test_each_grade_reads_its_own_image_order():
    body = gw._validate_body(_image_body(TEXT_PRIMARY, tier="plus"))
    assert body["model"] == IMAGE_OTHER


def test_an_undeclared_grade_reads_the_free_order_like_the_router():
    body = gw._validate_body(_image_body(TEXT_PRIMARY, tier=None))
    assert body["model"] == IMAGE_FIRST


@pytest.mark.parametrize("model", [None, TEXT_PRIMARY])
def test_an_empty_order_refuses_with_the_unassigned_code(model):
    _ORDERS.clear()
    with pytest.raises(ImageModelUnassigned) as caught:
        gw._validate_body(_image_body(model))
    assert caught.value.code == "image_model_unassigned"
    assert caught.value.status_code == 503


def test_an_empty_order_still_serves_a_named_image_capable_model():
    _ORDERS.clear()
    assert gw._validate_body(_image_body(IMAGE_OTHER))["model"] == IMAGE_OTHER


def _answer(model_id: str) -> dict:
    return {
        "id": "image-order", "object": "chat.completion", "model": model_id,
        "choices": [{"index": 0, "message": {"role": "assistant", "content": "읽음"},
                     "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        "_actual_response_model": model_id,
    }


def test_live_image_request_walks_only_the_image_order(monkeypatch):
    from app.pilot import platform as plat

    rcfg.provider_mode = "live"
    attempts: list[str] = []
    records: list = []
    monkeypatch.setattr(gw, "_write_ledger_record", lambda request_id, record: records.append(record))

    async def fake_call(**kwargs):
        attempts.append(kwargs["model_id"])
        if kwargs["model_id"] == IMAGE_FIRST:
            raise UpstreamServerError()
        return _answer(kwargs["model_id"])

    monkeypatch.setattr(plat, "call_platform_chat_completions", fake_call)
    with TestClient(create_app()) as client:
        response = client.post(chat_surface(), json=_image_body(TEXT_PRIMARY, max_retries=0))
    assert response.status_code == 200, response.text
    assert attempts == [IMAGE_FIRST, IMAGE_SECOND]
    assert records and records[-1].requested_model_id == TEXT_PRIMARY


def test_live_image_request_with_an_empty_order_never_calls_a_provider(monkeypatch):
    from app.pilot import platform as plat

    rcfg.provider_mode = "live"
    _ORDERS.clear()
    calls: list[str] = []

    async def fake_call(**kwargs):
        calls.append(kwargs["model_id"])
        return _answer(kwargs["model_id"])

    monkeypatch.setattr(plat, "call_platform_chat_completions", fake_call)
    with TestClient(create_app()) as client:
        response = client.post(chat_surface(), json=_image_body())
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "image_model_unassigned"
    assert calls == []


def test_image_keys_are_loaded_for_the_image_order_only(monkeypatch):
    import app.pilot.catalog as cat
    from app.pilot import platform_secrets as ps
    from app.pilot import worker_env

    bindings = {SECRET_PROVIDER_ID: "PADIEM_B14_CREDENTIAL_97",
                SECRET_PROVIDER_ID + "-b": "PADIEM_B14_CREDENTIAL_96"}
    for provider_id, binding in bindings.items():
        monkeypatch.setitem(ps._PLATFORM_PROVIDERS, provider_id, ps.PlatformProviderSpec(
            provider_id=provider_id, credential_source=ps.CredentialSource.PLATFORM_SECRET,
            credential_binding_name=binding, base_origin="https://image-order.example/v1",
            allowed_hosts=("image-order.example",),
        ))
    base = cat.CATALOG_BY_ID[IMAGE_FIRST]
    for model_id, provider_id in ((SECRET_FIRST, SECRET_PROVIDER_ID),
                                  (SECRET_SECOND, SECRET_PROVIDER_ID + "-b")):
        monkeypatch.setitem(cat.CATALOG_BY_ID, model_id, replace(
            base, model_id=model_id, platform_provider_id=provider_id))
    _ORDERS["max"] = (SECRET_FIRST, SECRET_SECOND)
    loaded: list[str] = []

    async def record(binding):
        loaded.append(binding)

    monkeypatch.setattr(worker_env, "load_request_secret", record)
    asyncio.run(ps.ensure_route_secrets(SECRET_FIRST, product_tier="max", image_input=True))
    assert loaded == list(bindings.values())
    loaded.clear()
    asyncio.run(ps.ensure_route_secrets(SECRET_SECOND, product_tier="max", image_input=True))
    assert loaded == [bindings[SECRET_PROVIDER_ID + "-b"]]


def test_an_owner_console_write_keeps_each_grade_image_order(monkeypatch):
    from types import SimpleNamespace

    from app.pilot import model_registry_file as mrf

    tiers = {
        "free": {"primary": TEXT_PRIMARY, "fallback": (TEXT_FALLBACK,),
                 "image_order": (IMAGE_FIRST, IMAGE_SECOND)},
        "plus": {"primary": TEXT_PRIMARY, "fallback": ()},
    }
    installed = mrf.read_registry()
    monkeypatch.setattr(mrf, "private_registry_snapshot",
                        lambda **_: SimpleNamespace(registry=SimpleNamespace(tiers=tiers)))
    document = mrf.private_document_from_install(installed)
    assert document["tiers"]["free"]["image_order"] == [IMAGE_FIRST, IMAGE_SECOND]
    assert "image_order" not in document["tiers"]["plus"]


def test_a_grade_without_an_order_keeps_the_route_an_image_request_always_had():
    # The marker is set, but with no order assigned nothing about routing moves.
    _ORDERS.clear()
    body = gw._validate_body(_image_body(IMAGE_FIRST))
    assert body["model"] == IMAGE_FIRST
    assert body["image_input"] is True
    with_marker = rcore.resolve_route(body["model"], body["business14"], image_input=True)
    without = rcore.resolve_route(body["model"], body["business14"])
    assert with_marker.reason_codes == without.reason_codes
    assert _fallback_ids(with_marker) == _fallback_ids(without)
    assert not any(code.startswith("owner_selected_image_order")
                   for code in with_marker.reason_codes)


def test_the_scan_route_moves_a_text_only_model_to_the_grade_image_order(monkeypatch):
    from _pilot_lane_paths import by_tail
    from app.pilot import platform as plat

    monkeypatch.setenv("B14_SCAN_READ_ENABLED", "true")
    rcfg.provider_mode = "live"
    attempts: list[str] = []
    monkeypatch.setattr(gw, "_write_ledger_record", lambda request_id, record: None)

    async def fake_call(**kwargs):
        attempts.append(kwargs["model_id"])
        return _answer(kwargs["model_id"])

    monkeypatch.setattr(plat, "call_platform_chat_completions", fake_call)
    jpeg = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff\xe0" + b"scan").decode("ascii")
    payload = {
        "model": TEXT_PRIMARY, "max_tokens": 4096, "stream": False,
        "business14": {"product_tier": "free"},
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": "전사하세요"},
            {"type": "image_url", "image_url": {"url": jpeg}},
        ]}],
    }
    with TestClient(create_app()) as client:
        response = client.post(by_tail(("scan-pages", "read")), json=payload)
    assert response.status_code == 200, response.text
    assert attempts == [IMAGE_FIRST]
    assert response.json()["model"] == IMAGE_FIRST

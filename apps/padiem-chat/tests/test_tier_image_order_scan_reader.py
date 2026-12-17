"""Owner decision 2026-12-17: a scan page follows its grade's image order.

B14 moves an image request whose model cannot read an image to the grade's
image order, so the page reader names the grade on the wire and accepts an
answer from any model in that order. Any other served model still fails the
page. The photo-turn gate admits a grade with an order. All ids are synthetic.
"""
from __future__ import annotations

import base64
import io
import json

import httpx
import pytest
from PIL import Image

from app import b66_grade_models, model_policy
from app.config import Settings
from app.main import create_app
from app.document_convert_scan import scan_page_reader
from app.pdfmd_scan_ocr import (
    ERROR_MODEL_MISMATCH,
    READ_STATUS_FAILED,
    READ_STATUS_OK,
    B14PageReader,
)

TEXT_MODEL = "grade-synthetic/text-model"
IMAGE_FIRST = "grade-synthetic/image-first"
IMAGE_SECOND = "grade-synthetic/image-second"
OUTSIDE = "grade-synthetic/outside-model"
PROOF_SECRET = "synthetic-proof-secret-" + "y" * 32


def _jpeg() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (64, 64), (240, 240, 240)).save(buffer, "JPEG")
    return buffer.getvalue()


class _Lane:
    """Answers one queued body per call and keeps every request body sent."""

    def __init__(self, served: str) -> None:
        self.served = served
        self.bodies: list[dict] = []

    def __call__(self, request, timeout):
        self.bodies.append(json.loads(request.data.decode("utf-8")))
        answer = {
            "model": self.served,
            "choices": [{"message": {"content": "본문"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 20},
        }
        return 200, json.dumps(answer).encode("utf-8")


def _reader(lane: _Lane, **kwargs) -> B14PageReader:
    return B14PageReader(model=TEXT_MODEL, proof_secret=PROOF_SECRET, opener=lane, **kwargs)


def test_an_answer_from_the_grade_image_order_is_the_page_answer() -> None:
    # The lane echoes the id without its leading provider part, as B14 does.
    lane = _Lane(IMAGE_SECOND.split("/", 1)[1])
    result = _reader(
        lane, accepted_models=(IMAGE_FIRST, IMAGE_SECOND), product_tier="plus",
    ).read_page(_jpeg())

    assert result.status == READ_STATUS_OK
    assert result.model_matches is True
    assert result.requested_model == TEXT_MODEL
    assert lane.bodies[0]["business14"] == {"product_tier": "plus"}
    assert lane.bodies[0]["model"] == TEXT_MODEL


def test_a_model_outside_the_order_still_fails_the_page() -> None:
    lane = _Lane(OUTSIDE)
    result = _reader(lane, accepted_models=(IMAGE_FIRST,), product_tier="free").read_page(_jpeg())

    assert result.status == READ_STATUS_FAILED
    assert result.error_code == ERROR_MODEL_MISMATCH
    assert len(lane.bodies) == 1


def test_without_an_order_the_wire_and_the_check_are_unchanged() -> None:
    lane = _Lane(IMAGE_FIRST)
    result = _reader(lane).read_page(_jpeg())

    assert result.error_code == ERROR_MODEL_MISMATCH
    assert "business14" not in lane.bodies[0]


def test_the_scan_reader_hands_the_order_and_grade_through() -> None:
    lane = _Lane(IMAGE_FIRST)
    reader = scan_page_reader(
        model=TEXT_MODEL, proof_secret=PROOF_SECRET, environ={},
        accepted_models=(IMAGE_FIRST,), product_tier="pro",
    )
    reader._opener = lane
    assert reader.read_page(_jpeg()).status == READ_STATUS_OK
    assert lane.bodies[0]["business14"] == {"product_tier": "pro"}


def test_the_grade_image_ids_come_from_the_registry_reader(monkeypatch) -> None:
    orders = {"plus": (IMAGE_FIRST, IMAGE_SECOND)}
    monkeypatch.setattr(b66_grade_models, "tier_image_order", lambda grade: orders.get(grade, ()))

    assert b66_grade_models.b66_grade_image_model_ids("plus") == (IMAGE_FIRST, IMAGE_SECOND)
    assert b66_grade_models.b66_grade_image_model_ids("free") == ()
    assert b66_grade_models.b66_grade_image_model_ids("admin") == ()
    assert b66_grade_models.b66_grade_image_model_ids(None) == ()


def test_the_photo_gate_reads_the_grade_order(monkeypatch) -> None:
    orders = {"max": (IMAGE_FIRST,), "admin": (IMAGE_SECOND,)}
    monkeypatch.setattr(model_policy, "tier_image_order", lambda grade: orders.get(grade, ()))

    assert model_policy.tier_image_model_ids("max") == (IMAGE_FIRST,)
    assert model_policy.tier_image_model_ids(" MAX ") == (IMAGE_FIRST,)
    assert model_policy.tier_image_model_ids("admin") == (IMAGE_SECOND,)
    # No order, an unknown grade, or a caller's own model (no grade): empty,
    # so the gates keep deciding on the model alone, exactly as before.
    assert model_policy.tier_image_model_ids("plus") == ()
    assert model_policy.tier_image_model_ids("diamond") == ()
    assert model_policy.tier_image_model_ids(None) == ()


@pytest.fixture
def _signed_in_chat(monkeypatch):
    from app import chat_routes

    monkeypatch.setattr(chat_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(chat_routes, "current_user_id", lambda request: "usr_" + "7" * 32)


def _photo_turn_body_sent(monkeypatch, tier: str) -> tuple[int, dict, dict]:
    """Post one photo turn as that grade and return what Chat sent to B14.

    The model table is made to say no model can read an image, so only the
    grade's image order can admit the turn.
    """
    from app import b14_client, chat_routes

    monkeypatch.setattr(chat_routes, "model_supports", lambda model_id, capability: False)
    monkeypatch.setattr(b14_client, "model_supports", lambda model_id, capability: False)
    seen: dict = {}

    async def handler(request):
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={
            "choices": [{"message": {"role": "assistant", "content": "답변"}}],
            "business14": {"request_id": "b14req_synthetic", "route_mode": "manual",
                           "selected_model": IMAGE_FIRST, "selected_provider": "synthetic"},
        })

    png = b"\x89PNG\r\n\x1a\nsynthetic"

    async def run():
        app = create_app(
            Settings(runtime_mode="b14", b14_base_url="https://b14.example"),
            transport=httpx.MockTransport(handler),
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test",
        ) as client:
            return await client.post("/api/chat", json={
                "tier": tier,
                "messages": [{"role": "user", "content": "이 사진을 설명해줘"}],
                "attachments": [{
                    "type": "image", "name": "photo.png", "media_type": "image/png",
                    "base64": base64.b64encode(png).decode("ascii"),
                }],
            })

    import asyncio

    response = asyncio.run(run())
    return response.status_code, response.json(), seen


def test_a_photo_turn_for_a_grade_with_an_order_reaches_b14_with_its_grade(
    monkeypatch, _signed_in_chat,
) -> None:
    orders = {"free": (IMAGE_FIRST, IMAGE_SECOND)}
    monkeypatch.setattr(model_policy, "tier_image_order", lambda grade: orders.get(grade, ()))

    status, _, seen = _photo_turn_body_sent(monkeypatch, "free")

    assert status == 200
    body = seen["body"]
    assert body["business14"]["product_tier"] == "free"
    assert body["business14"]["required_capabilities"] == ["chat", "image"]
    content = body["messages"][-1]["content"]
    assert [part["type"] for part in content] == ["text", "image_url"]


def test_a_photo_turn_for_a_grade_without_an_order_is_still_refused_in_chat(
    monkeypatch, _signed_in_chat,
) -> None:
    monkeypatch.setattr(model_policy, "tier_image_order", lambda grade: ())

    status, payload, seen = _photo_turn_body_sent(monkeypatch, "free")

    assert status == 503
    assert payload["error"]["code"] == "image_model_unavailable"
    assert seen == {}

"""Typed PC read images use Chat's shared image inspection."""
import base64
import io

from PIL import Image

import padiem_ai_core
from _support.mcp_gateway_transport import gateway, post  # noqa: F401
from app import oracle_mesh_engine_output as projection
from padiem_ai_core import image_helpers


def track_shared_inspection(monkeypatch):
    seen = []
    inspect_image = image_helpers.inspect_image

    def tracked(raw):
        seen.append(raw)
        return inspect_image(raw)

    monkeypatch.setattr(image_helpers, "inspect_image", tracked)
    monkeypatch.setattr(padiem_ai_core, "inspect_image", tracked, raising=False)
    return seen


def test_typed_chat_rejects_many_frames_via_shared_inspection_before_projection(monkeypatch):
    frames = [Image.new("RGB", (1, 1), (i, 0, 0)) for i in range(200)]
    buf = io.BytesIO()
    frames[0].save(buf, format="GIF", save_all=True, append_images=frames[1:], optimize=False)
    raw = buf.getvalue()
    seen = track_shared_inspection(monkeypatch)
    called = []
    monkeypatch.setattr(projection, "_pc_image_projection", lambda *a, **k: called.append(True))
    encoded = base64.b64encode(raw).decode("ascii")
    _, block = projection._typed_pc_image_projection("PADIEM_IMAGE_CONTENT:image/gif:" + encoded)
    assert block == {"type": "error", "code": "pc_image_invalid"}
    assert not called
    assert seen == [raw]


def test_typed_gateway_inspects_shared_bytes_without_reencoding(gateway, monkeypatch):
    buf = io.BytesIO()
    Image.new("RGB", (2, 2)).save(buf, format="PNG")
    raw = buf.getvalue()
    block = {"type": "image", "mimeType": "image/png", "data": base64.b64encode(raw).decode("ascii")}
    seen = track_shared_inspection(monkeypatch)

    async def execute(*_args, **_kwargs):
        return {"status": "completed", "content_is_image": True, "_pc_image": block}

    gateway.app.state.mcp_gateway_executor = execute
    response = post(gateway, "tools/call", params={"name": "pc_read", "arguments": {"path": "x.png"}})
    result = response.json()["result"]
    assert result["isError"] is False
    assert [item for item in result["content"] if item["type"] == "image"] == [block]
    assert seen == [raw]

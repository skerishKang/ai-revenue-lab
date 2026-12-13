"""Typed Chat projection must validate before invoking its legacy projector."""
import base64
import io

from PIL import GifImagePlugin, Image

from app import oracle_mesh_engine_output as projection
from padiem_ai_core.image_helpers import MAX_INSPECT_FRAMES


def test_typed_chat_rejects_many_frames_before_legacy_and_without_full_scan(monkeypatch):
    frames = [Image.new("RGB", (1, 1), (i, 0, 0)) for i in range(200)]
    buf = io.BytesIO()
    frames[0].save(buf, format="GIF", save_all=True, append_images=frames[1:], optimize=False)
    seen = []
    original = GifImagePlugin.GifImageFile._seek
    def tracked(self, frame, *args, **kwargs):
        seen.append(frame)
        return original(self, frame, *args, **kwargs)
    monkeypatch.setattr(GifImagePlugin.GifImageFile, "_seek", tracked)
    called = []
    monkeypatch.setattr(projection, "_pc_image_projection", lambda *a, **k: called.append(True))
    encoded = base64.b64encode(buf.getvalue()).decode("ascii")
    _, block = projection._typed_pc_image_projection("PADIEM_IMAGE_CONTENT:image/gif:" + encoded)
    assert block == {"type": "error", "code": "pc_image_invalid"}
    assert not called
    assert max(seen, default=-1) <= MAX_INSPECT_FRAMES

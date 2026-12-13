"""Resource and decode boundaries for explicitly typed PC-read images."""
import base64
import io

import pytest
from PIL import GifImagePlugin, Image

from padiem_ai_core.image_helpers import MAX_INSPECT_FRAMES
from padiem_ai_core.pc_read_image_validation import valid_pc_read_image_block


def image_block(raw, mime):
    return {"type": "image", "mimeType": mime, "data": base64.b64encode(raw).decode("ascii")}


def animated_gif(count):
    frames = [Image.new("RGB", (1, 1), (i % 256, (i // 256) % 256, 0)) for i in range(count)]
    buf = io.BytesIO()
    frames[0].save(buf, format="GIF", save_all=True, append_images=frames[1:], optimize=False, duration=10)
    return buf.getvalue()


@pytest.mark.parametrize("count,accepted", [(64, True), (65, False), (200, False)])
def test_gif_frame_discovery_is_bounded(monkeypatch, count, accepted):
    data = animated_gif(count)
    seen = []
    original = GifImagePlugin.GifImageFile._seek

    def tracked(self, frame, *args, **kwargs):
        seen.append(frame)
        assert frame <= MAX_INSPECT_FRAMES, "discovered beyond the first disallowed frame"
        return original(self, frame, *args, **kwargs)

    monkeypatch.setattr(GifImagePlugin.GifImageFile, "_seek", tracked)
    assert valid_pc_read_image_block(image_block(data, "image/gif")) is accepted
    assert max(seen, default=-1) <= MAX_INSPECT_FRAMES
    if accepted:
        assert max(seen) == MAX_INSPECT_FRAMES
    else:
        assert not seen


def test_webp_rejects_excess_frames_before_pillow_decoder(monkeypatch):
    from PIL import _webp
    frames = [Image.new("RGB", (2, 2), (i, 0, 0)) for i in range(65)]
    buf = io.BytesIO()
    frames[0].save(buf, format="WEBP", save_all=True, append_images=frames[1:], duration=10, lossless=True)
    calls = []
    decoder = _webp.WebPAnimDecoder
    def tracked(*args, **kwargs):
        calls.append(True)
        return decoder(*args, **kwargs)
    monkeypatch.setattr(_webp, "WebPAnimDecoder", tracked)
    assert not valid_pc_read_image_block(image_block(buf.getvalue(), "image/webp"))
    assert not calls


def test_webp_rejects_oversized_canvas_before_pillow_decoder(monkeypatch):
    from PIL import _webp
    frames = [Image.new("RGB", (2, 2), (i * 100, 0, 0)) for i in range(2)]
    buf = io.BytesIO()
    frames[0].save(buf, format="WEBP", save_all=True, append_images=frames[1:], duration=10, lossless=True)
    raw = bytearray(buf.getvalue())
    assert raw[12:16] == b"VP8X"
    raw[24:27] = (8000).to_bytes(3, "little")
    raw[27:30] = (4999).to_bytes(3, "little")
    calls = []
    decoder = _webp.WebPAnimDecoder
    def tracked(*args, **kwargs):
        calls.append(True)
        return decoder(*args, **kwargs)
    monkeypatch.setattr(_webp, "WebPAnimDecoder", tracked)
    assert not valid_pc_read_image_block(image_block(raw, "image/webp"))
    assert not calls


def test_apng_rejects_excess_frames_before_verify_scans_container(monkeypatch):
    from PIL import PngImagePlugin
    frames = [Image.new("RGB", (1, 1), (i, 0, 0)) for i in range(65)]
    buf = io.BytesIO()
    frames[0].save(buf, format="PNG", save_all=True, append_images=frames[1:], duration=10)
    calls = []
    verify = PngImagePlugin.PngImageFile.verify
    def tracked(self):
        calls.append(True)
        return verify(self)
    monkeypatch.setattr(PngImagePlugin.PngImageFile, "verify", tracked)
    assert not valid_pc_read_image_block(image_block(buf.getvalue(), "image/png"))
    assert not calls


def test_mismatched_mime_cannot_bypass_webp_preflight(monkeypatch):
    from PIL import _webp
    frames = [Image.new("RGB", (2, 2), (i, 0, 0)) for i in range(65)]
    buf = io.BytesIO()
    frames[0].save(buf, format="WEBP", save_all=True, append_images=frames[1:], duration=10, lossless=True)
    calls = []
    decoder = _webp.WebPAnimDecoder
    def tracked(*args, **kwargs):
        calls.append(True)
        return decoder(*args, **kwargs)
    monkeypatch.setattr(_webp, "WebPAnimDecoder", tracked)
    assert not valid_pc_read_image_block(image_block(buf.getvalue(), "image/jpeg"))
    assert not calls


@pytest.mark.parametrize("fmt,mime", [("PNG", "image/png"), ("WEBP", "image/webp")])
@pytest.mark.parametrize("count,accepted", [(64, True), (65, False)])
def test_other_animated_format_frame_boundary(fmt, mime, count, accepted):
    frames = [Image.new("RGB", (2, 2), (i, 0, 0)) for i in range(count)]
    buf = io.BytesIO()
    frames[0].save(buf, format=fmt, save_all=True, append_images=frames[1:], duration=10, lossless=True)
    assert valid_pc_read_image_block(image_block(buf.getvalue(), mime)) is accepted


def test_png_pixel_boundary_and_rejection_before_decode(monkeypatch):
    import struct
    import zlib
    from padiem_ai_core.image_helpers import MAX_IMAGE_PIXELS
    image = Image.new("L", (8000, 5000))
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    image.close()
    raw = buf.getvalue()
    assert 8000 * 5000 == MAX_IMAGE_PIXELS
    assert valid_pc_read_image_block(image_block(raw, "image/png"))
    raw = bytearray(raw)
    struct.pack_into(">II", raw, 16, 8001, 5000)
    struct.pack_into(">I", raw, 29, zlib.crc32(raw[12:29]))
    from PIL import PngImagePlugin
    calls = []
    def forbidden(*args, **kwargs):
        calls.append(True)
        raise AssertionError("oversized image must not decode")
    monkeypatch.setattr(PngImagePlugin.PngImageFile, "load", forbidden)
    assert not valid_pc_read_image_block(image_block(raw, "image/png"))
    assert not calls


def test_truncated_second_gif_frame_is_rejected():
    raw = animated_gif(2)
    assert valid_pc_read_image_block(image_block(raw, "image/gif"))
    assert not valid_pc_read_image_block(image_block(raw[:-8], "image/gif"))


def test_gif_later_oversized_frame_is_rejected_before_disposal_allocation(monkeypatch):
    raw = bytearray(animated_gif(2))
    descriptor = raw.rfind(b"\x2c\x00\x00\x00\x00\x01\x00\x01\x00")
    assert descriptor > 0
    raw[descriptor + 5:descriptor + 9] = (8001).to_bytes(2, "little") + (5000).to_bytes(2, "little")
    gce = raw.rfind(b"\x21\xf9\x04", 0, descriptor)
    assert gce > 0
    raw[gce + 3] = 8
    allocations = []
    original = Image.core.fill
    def tracked(mode, size, *args):
        if size[0] * size[1] > 40_000_000:
            allocations.append(size)
            raise RuntimeError("oversized disposal allocation")
        return original(mode, size, *args)
    monkeypatch.setattr(Image.core, "fill", tracked)
    assert not valid_pc_read_image_block(image_block(raw, "image/gif"))
    assert not allocations


def test_gif_preflight_stops_at_first_disallowed_descriptor():
    from padiem_ai_core.pc_read_image_validation import _gif_preflight
    header = b"GIF89a\x01\x00\x01\x00\x80\x00\x00" + b"\x00\x00\x00\xff\xff\xff"
    frame = b"\x2c\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02\x44\x01\x00"
    cutoff = len(header) + MAX_INSPECT_FRAMES * len(frame)
    class TracedBytes(bytes):
        accessed = []
        def __getitem__(self, key):
            if isinstance(key, int):
                self.accessed.append(key)
            else:
                self.accessed.append((key.stop or 0) - 1)
            return super().__getitem__(key)
    raw = TracedBytes(header + frame * 200 + b"\x3b")
    assert not _gif_preflight(raw)
    assert max(raw.accessed) == cutoff


def test_apng_cannot_hide_undecoded_frames_with_false_declared_count():
    import zlib
    frames = [Image.new("RGB", (2, 2), (i * 100, 0, 0)) for i in range(2)]
    buf = io.BytesIO()
    frames[0].save(buf, format="PNG", save_all=True, append_images=frames[1:], duration=10)
    raw = bytearray(buf.getvalue())
    chunk = raw.find(b"acTL")
    assert chunk > 0
    raw[chunk + 4:chunk + 8] = (1).to_bytes(4, "big")
    raw[chunk + 12:chunk + 16] = zlib.crc32(raw[chunk:chunk + 12]).to_bytes(4, "big")
    assert not valid_pc_read_image_block(image_block(raw, "image/png"))


@pytest.mark.parametrize("fmt,mime", [("PNG", "image/png"), ("JPEG", "image/jpeg"),
                                      ("WEBP", "image/webp"), ("GIF", "image/gif")])
def test_supported_static_images_are_decoded(fmt, mime):
    buf = io.BytesIO()
    Image.new("RGB", (2, 2), (30, 60, 90)).save(buf, format=fmt)
    assert valid_pc_read_image_block(image_block(buf.getvalue(), mime))


def test_invalid_base64_and_corrupt_payload_are_rejected():
    assert not valid_pc_read_image_block({"type": "image", "mimeType": "image/png", "data": "!!!!"})
    assert not valid_pc_read_image_block(image_block(b"not an image", "image/jpeg"))

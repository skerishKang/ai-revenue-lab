"""Small transport representation for screenshots before queue/base64 transfer.

#tier-limit-keep: the 900 KB target is a per-message transport encoding target,
not a user file/read cap. The original remains untouched; no oversized image is
refused by this helper. Receiver/provider size limits remain authoritative.
"""
from __future__ import annotations

import io

_IMAGE_WIRE_TRANSPORT_TARGET = 900_000
IMAGE_WIRE_PREVIEW_THRESHOLD = 1_500_000


def image_for_transport(raw: bytes, mime: str) -> tuple[bytes, str]:
    """Use an in-memory JPEG preview when a lossless image would inflate the wire.

    Keeping small originals avoids needless screenshot quality loss. Large
    originals are encoded before base64 framing, not after entering the queue.
    If the codec cannot decode a file, preserve the source for normal validation.
    """
    if len(raw) <= IMAGE_WIRE_PREVIEW_THRESHOLD:
        return raw, mime
    try:
        from PIL import Image, ImageOps
        with Image.open(io.BytesIO(raw)) as source:
            source.load()
            image = ImageOps.exif_transpose(source)
            image.thumbnail((2000, 2000), Image.Resampling.LANCZOS)
            if image.mode == "RGBA" or "transparency" in image.info:
                background = Image.new("RGB", image.size, "white")
                background.paste(image.convert("RGBA"), mask=image.convert("RGBA").getchannel("A"))
                image = background
            else:
                image = image.convert("RGB")
            last = b""
            for edge in (2000, 1600, 1280, 1024, 800):
                reduced = image.copy()
                if max(reduced.size) > edge:
                    reduced.thumbnail((edge, edge), Image.Resampling.LANCZOS)
                for quality in (88, 78, 66, 54):
                    out = io.BytesIO()
                    reduced.save(out, format="JPEG", quality=quality, optimize=True)
                    last = out.getvalue()
                    if len(last) <= _IMAGE_WIRE_TRANSPORT_TARGET:
                        return last, "image/jpeg"
            return last, "image/jpeg"
    except (OSError, ValueError, ImportError):
        # Bad image bytes remain the original bytes, never a fabricated success.
        return raw, mime


__all__ = ["image_for_transport", "IMAGE_WIRE_PREVIEW_THRESHOLD"]

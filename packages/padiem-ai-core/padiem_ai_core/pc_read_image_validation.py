"""Fail-closed validation of explicitly typed PC-read images."""
from __future__ import annotations

import base64
from io import BytesIO
import warnings

from PIL import Image
from .image_helpers import MAX_IMAGE_PIXELS, MAX_INSPECT_FRAMES

_FORMATS = {"image/png": "PNG", "image/jpeg": "JPEG", "image/webp": "WEBP", "image/gif": "GIF"}


def _gif_preflight(raw: bytes) -> bool:
    """Bound frame count and each GIF extent before Pillow can allocate disposal."""
    if len(raw) < 13 or raw[:6] not in (b"GIF87a", b"GIF89a"):
        return False
    width = int.from_bytes(raw[6:8], "little")
    height = int.from_bytes(raw[8:10], "little")
    if not width or not height or width * height > MAX_IMAGE_PIXELS:
        return False
    packed = raw[10]
    pos = 13 + (3 * (1 << ((packed & 7) + 1)) if packed & 0x80 else 0)
    frames = 0

    def skip_subblocks(offset: int) -> int:
        while offset < len(raw):
            size = raw[offset]
            offset += 1
            if size == 0:
                return offset
            offset += size
            if offset > len(raw):
                break
        raise ValueError("truncated GIF sub-block")

    while pos < len(raw):
        marker = raw[pos]
        pos += 1
        if marker == 0x3b:
            return frames > 0
        if marker == 0x21:
            if pos >= len(raw):
                return False
            pos = skip_subblocks(pos + 1)
        elif marker == 0x2c:
            frames += 1
            if frames > MAX_INSPECT_FRAMES or pos + 9 > len(raw):
                return False
            x = int.from_bytes(raw[pos:pos + 2], "little")
            y = int.from_bytes(raw[pos + 2:pos + 4], "little")
            w = int.from_bytes(raw[pos + 4:pos + 6], "little")
            h = int.from_bytes(raw[pos + 6:pos + 8], "little")
            if not w or not h:
                return False
            width, height = max(width, x + w), max(height, y + h)
            if width * height > MAX_IMAGE_PIXELS:
                return False
            flags = raw[pos + 8]
            pos += 9 + (3 * (1 << ((flags & 7) + 1)) if flags & 0x80 else 0)
            if pos >= len(raw):
                return False
            pos = skip_subblocks(pos + 1)
        else:
            return False
    return False


def _png_preflight(raw: bytes) -> bool:
    """Bound APNG frame discovery before Pillow's whole-container verify."""
    if raw[:8] != b"\x89PNG\r\n\x1a\n":
        return False
    pos, frames = 8, 0
    declared = None
    default_image = False
    while pos + 12 <= len(raw):
        size = int.from_bytes(raw[pos:pos + 4], "big")
        kind = raw[pos + 4:pos + 8]
        end = pos + 12 + size
        if end > len(raw):
            return False
        if kind == b"acTL":
            if declared is not None or size != 8:
                return False
            declared = int.from_bytes(raw[pos + 8:pos + 12], "big")
            if not 0 < declared <= MAX_INSPECT_FRAMES:
                return False
        elif kind == b"IDAT" and frames == 0:
            default_image = True
        elif kind == b"fcTL":
            if declared is None:
                return False
            frames += 1
            if frames + default_image > MAX_INSPECT_FRAMES:
                return False
        elif kind == b"fdAT" and (declared is None or frames == 0):
            return False
        if kind == b"IEND":
            return (declared is None and frames == 0) or declared == frames
        pos = end
    return False


def _webp_preflight(raw: bytes) -> bool:
    """Reject excessive canvas/ANMF chunks before libwebp allocates or scans."""
    if len(raw) < 30 or raw[:4] != b"RIFF" or raw[8:12] != b"WEBP":
        return False
    end = int.from_bytes(raw[4:8], "little") + 8
    if end > len(raw) or end < 30:
        return False
    kind = raw[12:16]
    if kind == b"VP8X":
        width = int.from_bytes(raw[24:27], "little") + 1
        height = int.from_bytes(raw[27:30], "little") + 1
    elif kind == b"VP8 " and raw[23:26] == b"\x9d\x01\x2a":
        width = int.from_bytes(raw[26:28], "little") & 0x3fff
        height = int.from_bytes(raw[28:30], "little") & 0x3fff
    elif kind == b"VP8L" and raw[20] == 0x2f:
        bits = int.from_bytes(raw[21:25], "little")
        width, height = (bits & 0x3fff) + 1, ((bits >> 14) & 0x3fff) + 1
    else:
        return False
    if not width or not height or width * height > MAX_IMAGE_PIXELS:
        return False
    pos, frames = 12, 0
    while pos < end:
        if pos + 8 > end:
            return False
        size = int.from_bytes(raw[pos + 4:pos + 8], "little")
        if raw[pos:pos + 4] == b"ANMF":
            frames += 1
            if frames > MAX_INSPECT_FRAMES:
                return False
        pos += 8 + size + (size & 1)
        if pos > end:
            return False
    return True


def valid_pc_read_image_block(block: object) -> bool:
    """Check image format, geometry and every frame without logging payloads."""
    if not isinstance(block, dict) or block.get("type") != "image":
        return False
    mime = block.get("mimeType")
    data = block.get("data")
    if not isinstance(mime, str) or mime not in _FORMATS or not isinstance(data, str) or not data:
        return False
    try:
        raw = base64.b64decode(data, validate=True)
        if mime == "image/gif" and not _gif_preflight(raw):
            return False
        if mime == "image/png" and not _png_preflight(raw):
            return False
        if mime == "image/webp" and not _webp_preflight(raw):
            return False
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(raw), formats=[_FORMATS[mime]]) as image:
                if image.format != _FORMATS[mime] or image.width * image.height > MAX_IMAGE_PIXELS:
                    return False
                image.verify()
            with Image.open(BytesIO(raw), formats=[_FORMATS[mime]]) as image:
                for frame in range(MAX_INSPECT_FRAMES + 1):
                    try:
                        image.seek(frame)
                    except EOFError:
                        return frame > 0
                    if frame == MAX_INSPECT_FRAMES:
                        return False
                    if image.width * image.height > MAX_IMAGE_PIXELS:
                        return False
                    image.load()
        return False
    except Exception:
        return False

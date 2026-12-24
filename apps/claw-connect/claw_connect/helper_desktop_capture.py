"""#9124 desktop - one picture of the whole desktop, or the reason there is none.

The answer is what the result route already takes: one JPEG, one picture pixel for one real pixel,
quality 85. A picture too large for that route is made again at a lower quality and the same size, so
a coordinate read from it stays true. Nothing is written to disk.

A locked screen and the administrator prompt live on another Windows desktop, and a copy taken then
comes out black. So the state is asked before the copy and again after it, and a picture with
nothing but black in it is not handed out as one. Looking changes nothing: a capture may run again.
"""
from __future__ import annotations

import hashlib
import logging
from typing import Any

from .helper_desktop_wire import CAPTURED, TOO_LARGE, UNAVAILABLE, DesktopOutcome
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

_QUALITIES = (85, 70, 50)
_JPEG = b"\xff\xd8\xff"
#: A copy of the server's limit for one stored picture (ORACLE_MESH_ORIGINAL_MAX_BYTES).
JPEG_BYTES_MAX = 6_000_000  # tier-limit-keep: 3 받는 쪽 한계 - 서버가 그림 하나로 받는 크기와 같은 값


def only_black(pixels: bytes) -> bool:
    """Whether no pixel has any colour. The fourth byte of a pixel is not colour."""
    return not any(pixels[place::4].strip(b"\0") for place in range(3))


def capture(win: Any) -> DesktopOutcome:
    """Take one picture through the thin Windows layer ``win`` (helper_desktop_win32)."""
    try:
        with win.physical_pixels():
            reason = win.screen_state()
            if reason is not None:
                return DesktopOutcome(UNAVAILABLE, reason)
            layout = win.layout()
            pixels = win.grab(layout)
            reason = win.screen_state()
            if reason is None and win.layout().token != layout.token:
                reason = "layout_changed"
        if reason is None and only_black(pixels):
            reason = "screen_black"
        if reason is not None:
            return DesktopOutcome(UNAVAILABLE, reason)
        width, height = layout.width, layout.height
        for quality in _QUALITIES:
            image = win.jpeg(pixels, width, height, quality)
            if not image.startswith(_JPEG):
                return DesktopOutcome(UNAVAILABLE, "capture_failed")
            if len(image) <= JPEG_BYTES_MAX:
                break
        else:
            return DesktopOutcome(TOO_LARGE, "picture_too_large", width=width, height=height)
    except (OSError, MemoryError) as exc:
        log_swallowed_failure(_LOG, event="helper_desktop", stage="capture", exc=exc)
        return DesktopOutcome(UNAVAILABLE, "capture_failed")
    note = "captured %dx%d jpeg %dB sha256 %s" % (
        width, height, len(image), hashlib.sha256(image).hexdigest())
    return DesktopOutcome(CAPTURED, None, note, image, layout.token, width, height)

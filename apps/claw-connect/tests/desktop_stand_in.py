"""A stand-in for the thin Windows layer of the screen steps (#9124 desktop).

It touches no screen, no mouse and no keyboard: ``screen`` is a dictionary of pixels and what would have
gone to Windows is kept in ``sent``. A test sets the attributes to the situation it wants.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib

from claw_connect.helper_desktop_layout import Layout, Monitor
from claw_connect.helper_desktop_wire import DesktopRequest

DISPATCH = "dsp_" + "a" * 32


def monitor(left, top, width, height, scale=100, primary=False):
    return Monitor(left, top, left + width, top + height, 96 * scale // 100, primary)


ONE = Layout((monitor(0, 0, 1920, 1080, primary=True),))


class StandIn:
    def __init__(self, layout=ONE):
        self.layouts, self.states = [layout], [None]
        self.pixels = None
        self.jpegs = lambda pixels, width, height, quality: b"\xff\xd8\xff" + bytes([quality])
        self.window, self.front, self.higher = 101, 101, set()
        self.foreground_monitor_index = None
        self.foreground_rect = None
        self.foreground_available = True
        self.grabbed_layouts = []
        self.held, self.swapped, self.at = False, False, None
        self.sent, self.calls, self.accept = [], 0, None
        self.before_send = lambda call: None
        self.real_pixels = False

    @staticmethod
    def _next(values):
        return values.pop(0) if len(values) > 1 else values[0]

    @contextmanager
    def physical_pixels(self):
        self.real_pixels = True
        try:
            yield
        finally:
            self.real_pixels = False

    def screen_state(self):
        assert self.real_pixels
        return self._next(self.states)

    def layout(self):
        assert self.real_pixels
        return self._next(self.layouts)

    def grab(self, layout):
        assert self.real_pixels
        self.grabbed_layouts.append(layout)
        return b"\x01\x02\x03\x00" * 4 if self.pixels is None else self.pixels

    def foreground_monitor(self, layout):
        assert self.real_pixels
        if not self.foreground_available:
            return None
        if self.foreground_monitor_index == "none":
            return next((item for item in layout.monitors if item.primary), None)
        if isinstance(self.foreground_rect, tuple):
            left, top, right, bottom = self.foreground_rect
            def overlap(item):
                return max(0, min(right, item.right) - max(left, item.left)) * max(
                    0, min(bottom, item.bottom) - max(top, item.top))
            return max(layout.monitors, key=overlap)
        if self.foreground_monitor_index is None:
            return next((item for item in layout.monitors if item.primary), None)
        return layout.monitors[self.foreground_monitor_index]

    def jpeg(self, pixels, width, height, quality):
        return self.jpegs(pixels, width, height, quality)

    def window_at(self, x, y):
        assert self.real_pixels
        return self.window

    def foreground(self):
        return self.front

    def higher_rights(self, window):
        return window in self.higher

    def anything_held(self):
        return self.held

    def buttons_swapped(self):
        return self.swapped

    def pointer(self):
        if self.at is not None:
            return self.at
        # What Windows does with the 0..65535 pair, over the whole desktop.
        layout = self.layouts[-1]
        across, down = [event for event in self.sent if event[0] == "move"][-1][1]
        return layout.left + (across * layout.width >> 16), layout.top + (down * layout.height >> 16)

    def send(self, events):
        """Take the events; ``accept`` (call number -> how many) cuts one call short."""
        self.calls += 1
        self.before_send(self.calls)
        taken = (self.accept or {}).get(self.calls, len(events))
        self.sent.extend(events[:taken])
        return taken

    def still_down(self):
        down = []
        for kind, what, up, *_ in self.sent:
            if kind != "move" and not up:
                down.append((kind, what))
            elif kind != "move" and kind != "wheel" and (kind, what) in down:
                down.remove((kind, what))
        return down

    def pressed(self):
        return [event for event in self.sent if event[0] != "move"]


def click(x, y, layout=ONE, dispatch=DISPATCH):
    return DesktopRequest(dispatch, {"v": 1, "op": "click", "x": x, "y": y, "screen": layout.token})


def desktop_action(op, x, y, layout=ONE, dispatch=DISPATCH, **values):
    return DesktopRequest(dispatch, {"v": 1, "op": op, "x": x, "y": y, "screen": layout.token, **values})


def keys(combo, dispatch=DISPATCH):
    return DesktopRequest(dispatch, {"v": 1, "op": "keys", "combo": combo})


def typed(text, dispatch=DISPATCH):
    return DesktopRequest(dispatch, {"v": 1, "op": "type", "chars": len(text), "sha256": hashlib.sha256(
        text.encode("utf-8")).hexdigest()}, text)


LOOK = DesktopRequest(DISPATCH, {"v": 1, "op": "capture"})

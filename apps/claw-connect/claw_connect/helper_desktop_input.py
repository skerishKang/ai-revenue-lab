"""#9124 desktop - one click, one text or one key combo, and an honest word for how it ended.

* Nothing is sent before every look came back good: this user's own unlocked desktop, a window to
  receive it, that window not running with higher rights (Windows drops such input without telling
  the sender), and no key or mouse button already held down by the member.
* A click goes only to the screens the picture was taken of: another ``token`` refuses it. The pointer
  is moved first and looked at; only when it stands on the point is the button pressed.
* A text goes in as characters, not as keys of a layout, so Hangul and emoji arrive as they are and
  the clipboard is never touched. A line break is the Enter key, as the server's present path sends
  it. Between characters the same window must still be in front.
* What went down comes up. Every press Windows accepted is remembered and let go at the end,
  whatever happened in between.
* The states: ``acted`` (all of it was accepted), ``not_executed`` (certainly nothing was pressed),
  ``unknown`` (something was, or may have been, and not all of it). Nothing here tries again.
"""
from __future__ import annotations

import logging
import time
from typing import Any, Callable

from .helper_desktop_wire import (
    ACTED, EXTENDED_CODES, OP_CLICK, OP_KEYS, OP_TYPE, OP_SCROLL, OP_DOUBLE_CLICK, OP_RIGHT_CLICK, OP_DRAG,
    REFUSED, UNKNOWN, DesktopOutcome, DesktopRequest,
    combo_codes,
)
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

_ENTER = 13
_LOOKS = 10  # how many times the pointer's arrival is looked at
_LOOK_PAUSE = 0.02
_RELEASE_TRIES = 3
_BREATH_EVERY, _BREATH = 50, 0.01  # lets the receiving window empty its queue during a long text


class _Stop(Exception):
    """The input ends here with one closed reason word."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def key(code: int, up: bool) -> tuple:
    return ("key", code, up, code in EXTENDED_CODES)


def _units(character: str) -> list[int]:
    raw = character.encode("utf-16-le")
    return [int.from_bytes(raw[at:at + 2], "little") for at in range(0, len(raw), 2)]  # tier-limit-keep: 3 UTF-16 한 단위의 바이트 수, 한계 아님


class _Hands:
    """Sends events and knows what is still pressed. An event is (kind, what, is it a release, ...)."""

    def __init__(self, win: Any) -> None:
        self.win = win
        self.down: list[tuple] = []
        self.pressed = False

    def _note(self, events: list[tuple]) -> None:
        for event in events:
            kind, what, up, *rest = event
            if kind in ("move", "wheel"):
                continue
            self.pressed = True
            press = (kind, what, False, *rest)
            if not up:
                self.down.append(press)
            elif press in self.down:
                self.down.remove(press)

    def send(self, events: list[tuple]) -> None:
        try:
            accepted = self.win.send(events)
        except BaseException:
            # Nobody knows how far it got: every press in it may be down.
            self._note([event for event in events if event[0] == "move" or not event[2]])
            raise
        self._note(events[:accepted])
        if accepted != len(events):
            raise _Stop("input_blocked")

    def let_go(self) -> bool:
        """Release what is still down, newest first; whether all of it came up."""
        for press in reversed(list(self.down)):
            kind, what, _, *rest = press
            for _ in range(_RELEASE_TRIES):
                try:
                    if self.win.send([(kind, what, True, *rest)]) == 1:
                        self.down.remove(press)
                        break
                except Exception as exc:
                    log_swallowed_failure(_LOG, event="helper_desktop", stage="release", exc=exc)
        return not self.down


class _Input:
    def __init__(self, win: Any, request: DesktopRequest, stopped: Callable[[], bool],
                 sleep: Callable[[float], None]) -> None:
        self.win, self.request, self.stopped, self.sleep = win, request, stopped, sleep
        self.hands = _Hands(win)
        self.count = 0

    def _reachable(self, window: Any) -> Any:
        if not window:
            raise _Stop("no_target_window")
        if self.win.higher_rights(window):
            raise _Stop("higher_rights_window")
        return window

    def _free(self) -> None:
        if self.stopped():
            raise _Stop("stopped")
        if self.win.anything_held():
            raise _Stop("keys_held_by_user")

    def click(self, layout: Any) -> None:
        op = self.request.op
        point = (layout.to_screen(op["x"], op["y"]) if op["screen"] == layout.token
                 else layout.picture_to_screen(op["x"], op["y"], op["screen"]))
        if point is None:
            raise _Stop("outside_screens" if op["screen"] == layout.token else "layout_changed" if op["screen"] not in {
                layout.monitor_token(monitor) for monitor in layout.monitors
            } else "outside_screens")
        self._reachable(self.win.window_at(*point))
        move = ("move", layout.to_pointer(*point), False)
        self.hands.send([move])
        for _ in range(_LOOKS):
            x, y = self.win.pointer()
            if abs(x - point[0]) <= 1 and abs(y - point[1]) <= 1:
                break
            self.sleep(_LOOK_PAUSE)
        else:
            raise _Stop("pointer_elsewhere")
        # The last look: hovering may have opened another window here, or the screens changed.
        self._reachable(self.win.window_at(*point))
        self._free()
        if self.win.layout().token != layout.token:
            raise _Stop("layout_changed")
        button = "right" if op["op"] == OP_RIGHT_CLICK else ("right" if self.win.buttons_swapped() else "left")
        times = 2 if op["op"] == OP_DOUBLE_CLICK else 1
        for _ in range(times):
            self._free()
            target = self.win.window_at(*point)
            if self.win.layout().token != layout.token or not target or self.win.higher_rights(target):
                raise _Stop("layout_changed")
            self.hands.send([move, ("button", button, False), ("button", button, True)])
        self.count = times

    def scroll(self, layout: Any) -> None:
        op = self.request.op
        point = layout.picture_to_screen(op["x"], op["y"], op["screen"])
        if point is None:
            raise _Stop("layout_changed")
        self._reachable(self.win.window_at(*point))
        self._free()
        if self.win.layout().token != layout.token:
            raise _Stop("layout_changed")
        self.hands.send([("move", layout.to_pointer(*point), False), ("wheel", op["delta"], False)])
        self.count = 1

    def drag(self, layout: Any) -> None:
        op = self.request.op
        start = layout.picture_to_screen(op["x"], op["y"], op["screen"])
        end = layout.picture_to_screen(op["end_x"], op["end_y"], op["screen"])
        monitor = next((item for item in layout.monitors if start and item.holds(*start)), None)
        if start is None or end is None or monitor is None or not monitor.holds(*end):
            raise _Stop("outside_screens")
        self._reachable(self.win.window_at(*start))
        self.hands.send([("move", layout.to_pointer(*start), False), ("button", "left", False)])
        try:
            self._free()
            if self.win.layout().token != layout.token:
                raise _Stop("layout_changed")
            self.hands.send([("move", layout.to_pointer(*end), False)])
            self._free()
            if self.win.layout().token != layout.token:
                raise _Stop("layout_changed")
            self.hands.send([("button", "left", True)])
        finally:
            if ("button", "left", False) in self.hands.down:
                self.hands.let_go()
        self.count = 1
        self.count = 1

    def keys(self) -> None:
        self._reachable(self.win.foreground())
        codes = combo_codes(self.request.op["combo"]) or ()
        self.hands.send([key(code, False) for code in codes]
                        + [key(code, True) for code in reversed(codes)])
        self.count = len(codes)

    def text(self) -> None:
        window = self._reachable(self.win.foreground())
        for index, character in enumerate(self.request.text or ""):
            if index:
                if index % _BREATH_EVERY == 0:
                    self.sleep(_BREATH)
                self._free()
                if self.win.foreground() != window:
                    raise _Stop("focus_changed")
            if character == "\n":
                events, units = [key(_ENTER, False), key(_ENTER, True)], 1
            else:
                pair = _units(character)
                events = [("char", unit, up) for unit in pair for up in (False, True)]
                units = len(pair)
            # One character is one call: an emoji's two halves are never parted.
            self.hands.send(events)
            self.count += units

    def run(self) -> DesktopOutcome:
        reason, layout = None, None
        try:
            with self.win.physical_pixels():
                try:
                    reason = self.win.screen_state()
                    if reason is None:
                        layout = self.win.layout()
                        self._free()
                        if self.request.name in (OP_CLICK, OP_DOUBLE_CLICK, OP_RIGHT_CLICK):
                            self.click(layout)
                        elif self.request.name == OP_SCROLL:
                            self.scroll(layout)
                        elif self.request.name == OP_DRAG:
                            self.drag(layout)
                        else:
                            {OP_KEYS: self.keys, OP_TYPE: self.text}[self.request.name]()
                finally:
                    released = self.hands.let_go()
            if not released:
                reason = "release_failed"
        except _Stop as stop:
            reason = stop.reason if not self.hands.down else "release_failed"
        except Exception as exc:
            log_swallowed_failure(_LOG, event="helper_desktop", stage="input", exc=exc)
            reason = "input_failed" if not self.hands.down else "release_failed"
        size = {} if layout is None else {"width": layout.width, "height": layout.height}
        if reason is None:
            what = {OP_CLICK: "click", OP_DOUBLE_CLICK: "double click", OP_RIGHT_CLICK: "right click",
                    OP_SCROLL: "scroll", OP_DRAG: "drag", OP_KEYS: "%d keys" % self.count,
                    OP_TYPE: "%d UTF-16 units" % self.count}[self.request.name]
            return DesktopOutcome(ACTED, None, "sent %s on %dx%d; screen effect not verified" % (
                what, layout.width, layout.height), **size)
        if self.hands.pressed:
            return DesktopOutcome(UNKNOWN, reason, "%s after %d complete inputs; do not replay" % (
                reason, self.count), **size)
        return DesktopOutcome(REFUSED, reason, **size)


def act(win: Any, request: DesktopRequest, *, stopped: Callable[[], bool] = lambda: False,
        sleep: Callable[[float], None] = time.sleep) -> DesktopOutcome:
    """Do one checked input once, through the thin Windows layer ``win`` (helper_desktop_win32)."""
    return _Input(win, request, stopped, sleep).run()

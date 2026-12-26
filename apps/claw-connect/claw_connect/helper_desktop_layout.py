"""#9124 desktop - where the screens are, and the one place a picture's point becomes a screen's.

The picture of a capture is the whole desktop, one picture pixel for one real pixel: the smallest
rectangle around every monitor. Its point (0, 0) is that rectangle's corner, which has negative
screen coordinates when a monitor stands left of or above the primary one. All numbers here are real
pixels (helper_desktop_win32 asks Windows in that mode), so a monitor's scale never enters the sum;
it is part of ``token``, because a changed scale moves everything drawn on that monitor.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json


@dataclass(frozen=True, order=True)
class Monitor:
    """One monitor in real pixels; right and bottom are the first pixels outside it."""

    left: int
    top: int
    right: int
    bottom: int
    dpi: int
    primary: bool

    def holds(self, x: int, y: int) -> bool:
        return self.left <= x < self.right and self.top <= y < self.bottom


@dataclass(frozen=True)
class Layout:
    monitors: tuple[Monitor, ...]

    def __post_init__(self) -> None:
        if not self.monitors or any(m.right <= m.left or m.bottom <= m.top for m in self.monitors):
            raise OSError("no usable monitor")
        object.__setattr__(self, "monitors", tuple(sorted(self.monitors)))

    @property
    def left(self) -> int:
        return min(m.left for m in self.monitors)

    @property
    def top(self) -> int:
        return min(m.top for m in self.monitors)

    @property
    def width(self) -> int:
        return max(m.right for m in self.monitors) - self.left

    @property
    def height(self) -> int:
        return max(m.bottom for m in self.monitors) - self.top

    @property
    def token(self) -> str:
        """The same word for the same monitors, places, sizes and scales; another for any change."""
        rows = [[m.left, m.top, m.right, m.bottom, m.dpi, m.primary] for m in self.monitors]
        return hashlib.sha256(json.dumps(rows).encode("ascii")).hexdigest()

    def to_screen(self, x: int, y: int) -> tuple[int, int] | None:
        """The real pixel under one picture pixel, or None where no monitor shows it."""
        point = (x + self.left, y + self.top)
        return point if any(m.holds(*point) for m in self.monitors) else None

    def to_pointer(self, screen_x: int, screen_y: int) -> tuple[int, int]:
        """The 0..65535 pair SendInput wants for a real pixel: the middle of that pixel."""
        return (((2 * (screen_x - self.left) + 1) << 16) // (2 * self.width),
                ((2 * (screen_y - self.top) + 1) << 16) // (2 * self.height))

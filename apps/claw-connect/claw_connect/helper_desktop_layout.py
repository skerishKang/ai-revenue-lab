"""#9124 desktop - monitor layouts, picture coordinates and physical positions.

Capture pictures one monitor at a time. Each picture starts at that monitor's top-left;
the receipt binds that monitor to the complete physical layout and its display scale.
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

    def monitor_token(self, monitor: Monitor) -> str:
        """Bind a captured monitor to this full layout, including its scale and position."""
        if monitor not in self.monitors:
            raise ValueError("monitor is not in layout")
        row = [monitor.left, monitor.top, monitor.right, monitor.bottom, monitor.dpi, monitor.primary]
        return hashlib.sha256((self.token + ":" + json.dumps(row).encode("ascii").decode("ascii")).encode("ascii")).hexdigest()

    def picture_to_screen(self, x: int, y: int, screen: str) -> tuple[int, int] | None:
        """Map a single-monitor picture pixel only when its full-layout token still matches."""
        if screen == self.token:
            return self.to_screen(x, y)
        for monitor in self.monitors:
            if self.monitor_token(monitor) == screen:
                if not (0 <= x < monitor.right - monitor.left and 0 <= y < monitor.bottom - monitor.top):
                    return None
                return x + monitor.left, y + monitor.top
        return None

    def to_screen(self, x: int, y: int) -> tuple[int, int] | None:
        """The real pixel under one picture pixel, or None where no monitor shows it."""
        point = (x + self.left, y + self.top)
        return point if any(m.holds(*point) for m in self.monitors) else None

    def to_pointer(self, screen_x: int, screen_y: int) -> tuple[int, int]:
        """The 0..65535 pair SendInput wants for a real pixel: the middle of that pixel."""
        return (((2 * (screen_x - self.left) + 1) << 16) // (2 * self.width),
                ((2 * (screen_y - self.top) + 1) << 16) // (2 * self.height))

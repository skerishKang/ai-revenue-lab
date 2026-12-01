"""The server does not ask a PC anything on its own: one switch, one counted line.

The executor used to run a round about every 51 seconds in which it asked each paired
PC whether its helper was alive, what version it ran and what its drives held. Most of
those PCs were not in use, and when the console answer did not come the round fell back
to downloading the helper status file, a read that can collide with the helper's own
update copy. Nothing needs that answer before a command: a command is sent as it is, and
when it fails or nobody answers, that failure is what the user is told.

``MESH_QUEUE_PC_PROBE`` selects the old behaviour. Unset or anything other than
``1``/``true``/``on`` is the new one, in which this executor sends a PC nothing
it was not asked to: no readiness round, no status file download, and a drive list only
for a PC the queue says a person asked about, read with one ordinary remote command.

Every ten minutes one line says what the old paths sent in that window, so the new mode
can be read from the journal and a regression shows as a number:

    oracle-mesh-executor pc_probe mode=off sent=0 downloads=0 drive_on_demand=0

``sent`` is the console commands of the old probe round and ``downloads`` the status
and installed-record file reads; both are 0 while the switch is off. ``drive_on_demand``
counts the remote commands of a drive list somebody asked for. Counting only: no PC name, id
or path is kept or printed, and a failure to count or print is swallowed.
"""
from __future__ import annotations

import threading
from typing import Any, Callable, Optional

PC_PROBE_SWITCH = "MESH_QUEUE_PC_PROBE"
#: What the line starts with. Operators search the journal for this.
LINE_MARKER = "oracle-mesh-executor pc_probe"
#: Ten minutes between lines: the window the owner reads the counts over.
LINE_SECONDS = 600  # tier-limit-keep: 4 one journal line per ten minutes keeps the log readable


def pc_probe_enabled(env: Any) -> bool:
    """True only when the deployment asks for the old, probing behaviour."""
    getter = getattr(env, "get", None)
    value = getter(PC_PROBE_SWITCH, "") if callable(getter) else ""
    return isinstance(value, str) and value.strip().lower() in {"1", "true", "on"}


class PcProbeStats:
    """What this process sent to PCs on its own, in the current window."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._enabled = False
        self._sent = 0
        self._downloads = 0
        self._on_demand = 0

    def configure(self, enabled: bool) -> None:
        with self._lock:
            self._enabled = bool(enabled)

    @property
    def enabled(self) -> bool:
        return self._enabled

    def record_bridge(self, commands: int) -> None:
        """One bridge session's console commands: probes in the old mode, a request in the new."""
        if type(commands) is not int or commands <= 0:
            return
        with self._lock:
            if self._enabled:
                self._sent += commands
            else:
                self._on_demand += commands

    def record_on_demand(self, count: int = 1) -> None:
        """Remote commands sent for a drive list somebody asked for."""
        if type(count) is not int or count <= 0:
            return
        with self._lock:
            self._on_demand += count

    def record_download(self, count: int = 1) -> None:
        if type(count) is not int or count <= 0:
            return
        with self._lock:
            self._downloads += count

    def take_line(self) -> str:
        """The line for the window that just ended; the counts start again at zero."""
        with self._lock:
            sent, downloads, on_demand = self._sent, self._downloads, self._on_demand
            self._sent = self._downloads = self._on_demand = 0
            mode = "on" if self._enabled else "off"
        return "%s mode=%s sent=%d downloads=%d drive_on_demand=%d" % (
            LINE_MARKER, mode, sent, downloads, on_demand)


STATS = PcProbeStats()


class CountedReadPort:
    """Passes every call to the private read port and counts each file download."""

    def __init__(self, port: Any, stats: PcProbeStats = STATS) -> None:
        self._port = port
        self._stats = stats

    def read_bytes(self, *args: Any, **kwargs: Any) -> Any:
        try:
            self._stats.record_download()
        except Exception:
            pass
        return self._port.read_bytes(*args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._port, name)


def _print_line(line: str) -> None:
    print(line, flush=True)


def start_line_reporting(
    *, emit: Optional[Callable[[str], None]] = None, interval: float = LINE_SECONDS,
    stats: PcProbeStats = STATS,
) -> threading.Event:
    """Print one line per window until the returned event is set."""
    write = emit if emit is not None else _print_line
    stop = threading.Event()

    def loop() -> None:
        while not stop.wait(interval):
            try:
                write(stats.take_line())
            except Exception:
                pass

    threading.Thread(target=loop, name="mesh-pc-probe-line", daemon=True).start()
    return stop


__all__ = [
    "CountedReadPort", "LINE_MARKER", "LINE_SECONDS", "PC_PROBE_SWITCH", "PcProbeStats",
    "STATS", "pc_probe_enabled", "start_line_reporting",
]

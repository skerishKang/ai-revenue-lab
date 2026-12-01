"""#261202: every connected PC rides the presence beat, and no PC is asked anything.

The presence beat used to name the devices the deployment lists (MESH_FAILOVER_DEVICE_ID) and,
once per 300 s per worker, the nodes that carry a pairing tag. A paired PC that the deployment
does not list (a member's PC) was therefore refreshed only by that tag carry, and the sixteen
workers keep the same clock after a start, so the receipt of such a PC was renewed about every
308 s while every reader accepts a receipt for 180 s. The PC read as offline for about two of
every five minutes, with the periodic server-to-PC check on or off.

This module decides, from the one device table the executor already reads each round (the local
MeshCentral server's own connection table), which connected nodes the next beat should carry.
It never contacts a PC, and it never carries a name: a name travels only on the pairing path.
"""
from __future__ import annotations

import threading
import time
from typing import Any, Callable, Iterable, Mapping

#: A node the table shows as connected is named again after this long. The readers refuse a
#: receipt older than 180 s (claw_local_access_source.MESH_PRESENCE_MAX_AGE_SECONDS), so a
#: sixth of that leaves five attempts before a PC could be shown offline.
PRESENCE_CONNECTED_CARRY_SECONDS = 30.0  # tier-limit-keep: 3 readers refuse a receipt older than 180 s


def _valid_device_id(value: Any) -> bool:
    """The same closed shape the beat entry check applies to every id it sends."""
    return (
        isinstance(value, str)
        and 0 < len(value) <= 256  # tier-limit-keep: 3 the beat entry check on the receiving side
        and all(33 <= ord(ch) <= 126 for ch in value)
    )


class ConnectedCarry:
    """Which connected nodes of the shared device table are due on the next beat.

    One instance is shared by every worker of the executor, so a node is named once per
    interval across all of them and not once per worker. The state is in memory only: after a
    restart every connected node is simply named again on the first beat.
    """

    def __init__(
        self,
        interval: float = PRESENCE_CONNECTED_CARRY_SECONDS,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._interval = float(interval)
        self._clock = clock if callable(clock) else time.monotonic
        self._lock = threading.Lock()
        #: device id -> (when it was last named, whether it was named as connected)
        self._named: dict[str, tuple[float, bool]] = {}

    def due(
        self, rows: Iterable[Any], skip: Iterable[str] = (), limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """The entries (device id and connection only) the next beat should add.

        A node is named as connected when it has never been named, when it was last named as
        gone, or when the interval has passed. A node named as connected that is now gone from
        the table, or shown as not connected, is named once as not connected, so the server
        row turns offline at the next beat and not only when the receipt ages out. A node never
        seen connected is never named. Devices in skip ride the beat on their own.

        At most limit entries are returned, the ones named longest ago first, and only those are
        marked as named. A beat holds a few entries, so a node left out of this one stays due
        and goes first in the next, instead of being dropped again and again behind the same
        neighbours.
        """
        if limit is not None and limit <= 0:
            return []
        skipped = set(skip)
        now = self._clock()
        wanted: list[tuple[float, dict[str, Any]]] = []
        seen_now: set[str] = set()
        with self._lock:
            for row in rows:
                if not isinstance(row, Mapping):
                    continue
                device_id = row.get("device_id")
                if not _valid_device_id(device_id):
                    continue
                seen_now.add(device_id)
                if device_id in skipped:
                    continue
                last = self._named.get(device_id)
                if row.get("connected") is True:
                    if last is None or last[1] is False or now - last[0] >= self._interval:
                        wanted.append((float("-inf") if last is None else last[0],
                                       {"device_id": device_id, "connected": True}))
                elif last is not None and last[1] is True:
                    wanted.append((last[0], {"device_id": device_id, "connected": False}))
            for device_id, (at, was_connected) in self._named.items():
                if was_connected and device_id not in seen_now and device_id not in skipped:
                    wanted.append((at, {"device_id": device_id, "connected": False}))
            wanted.sort(key=lambda item: item[0])
            chosen = [entry for _at, entry in wanted[:limit]]
            for entry in chosen:
                self._named[entry["device_id"]] = (now, entry["connected"])
        return chosen

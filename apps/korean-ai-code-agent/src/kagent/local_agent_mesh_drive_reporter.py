"""Forward authenticated Mesh drive observations into the existing COM2 queue.

The queue supplies the targets before any PC is queried. A snapshot changes
metadata only: it does not add roots, grants or PC commands. Failed delivery
remains retryable, and a failed probe is never an empty disk list. No credential
or customer metadata is logged by this background loop.

With ``on_demand`` (the default deployment since the PC probe went off) the targets
are only the PCs the queue lists under ``requested``: somebody opened the drive list
or a file search and the last list is older than ten minutes. With nothing requested
a round sends no PC anything. Every requested PC is reported, changed or not, because
the receipt time is what the ten-minute reuse is measured from. The same call lists the PCs a
reader is waiting on a helper report for (``requested_helper``), and each of them is read once. The call
waits at the queue for up to five seconds for an ask, so an ask is answered in a moment while an idle
executor makes one call every few seconds. One request is one read:
a PC the queue still lists after it was read (the read failed, or the report has not landed)
is not read again until the queue's own ask would have expired and been made anew.
"""
from __future__ import annotations

import json
import threading
import time

from padiem_ai_core.pc_device_identity import is_pc_device_id
from padiem_ai_core.pc_drive_inventory import validate_drive_inventory


DRIVES_PATH = "/api/claw/connector/mesh-reads/drives"
DRIVE_TARGETS_PATH = DRIVES_PATH + "/targets"
# The user explicitly selected a 30-second comparison fallback.
DRIVE_REFRESH_SECONDS = 30
#: How long one targets call may wait for somebody to ask for a PC (the queue holds it that long).
TARGETS_WAIT_SECONDS = 5  # tier-limit-keep: 3 the bounded wait the executor poll uses on the same queue
#: Between two calls when the queue answered at once with nothing new (an ask it is still listing
#: that was read already, or a server that does not wait).
ON_DEMAND_PACE_SECONDS = 2  # tier-limit-keep: 4 one short look at the queue's in-memory asks
#: After a call that failed.
ON_DEMAND_RETRY_SECONDS = 10  # tier-limit-keep: 6 a queue that does not answer is not asked every pace
#: A PC whose helper report was read is not read again for the queue's own retry window.
HELPER_SERVED_SECONDS = 60  # tier-limit-keep: 4 the queue's ask lifetime and retry window, so one ask is one read
#: How long a read PC stays unread after its request, the same two minutes the queue holds an ask.
ON_DEMAND_SERVED_SECONDS = 120  # tier-limit-keep: 4 the queue's ask lifetime, so one ask is one read


class MeshDriveReporter:
    def __init__(self, *, post, source, may_report=None, on_demand=False, clock=time.monotonic,
                 helper_read=None, wait_seconds=None):
        self._post = post
        self._source = source
        self._may_report = may_report
        self._on_demand = bool(on_demand)
        self._clock = clock
        # With helper_read, the PCs a reader is waiting on a helper report for are read too (once each).
        self._helper_read = helper_read
        self._helper_served = {}
        self._wait_seconds = int(wait_seconds) if on_demand and wait_seconds else None
        self._asked_now = False
        self._last_ok = True
        self._served = {}
        self._accepted = {}
        self._stop = threading.Event()
        self._thread = None

    def tick(self):
        """One comparison/report round, also used by the simulated end-to-end test."""
        reported = 0
        self._last_ok = False
        try:
            if self._may_report is not None and not self._may_report():
                return reported
            status, envelope = self._post(
                DRIVE_TARGETS_PATH, {"wait_seconds": self._wait_seconds} if self._wait_seconds else {})
            if status == 400 and self._wait_seconds:
                self._wait_seconds = None  # a queue that does not know how to wait: ask at the old pace
            self._asked_now = False
            self._last_ok = status == 200 and isinstance(envelope, dict) and envelope.get("ok") is True
            if not self._last_ok:
                return reported
            self._read_helpers(envelope)
            targets = envelope.get("requested" if self._on_demand else "device_ids")
            if not isinstance(targets, list) or any(not is_pc_device_id(item) for item in targets):
                return reported
            if self._on_demand:
                now = self._clock()
                self._served = {key: at for key, at in self._served.items()
                                if now - at < ON_DEMAND_SERVED_SECONDS}
                targets = [item for item in targets if item not in self._served]
                self._asked_now = self._asked_now or bool(targets)
                self._served.update(dict.fromkeys(targets, now))
            allowed = set(targets)
            self._accepted = {key: value for key, value in self._accepted.items() if key in allowed}
            if not allowed:
                return reported
            rows = self._source(sorted(allowed))
            seen = set()
            for row in rows:
                if not isinstance(row, dict) or set(row) != {"device_id", "drives"}:
                    continue
                node = row["device_id"]
                if not isinstance(node, str) or node not in allowed or node in seen:
                    continue
                seen.add(node)
                try:
                    drives = validate_drive_inventory(row["drives"])
                except (TypeError, ValueError):
                    continue
                fingerprint = json.dumps(drives, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                if not self._on_demand and self._accepted.get(node) == fingerprint:
                    continue
                try:
                    status, ack = self._post(DRIVES_PATH, {"device_id": node, "drives": drives})
                except Exception:
                    continue
                if status == 200 and isinstance(ack, dict) and ack.get("ok") is True:
                    self._accepted[node] = fingerprint
                    reported += 1
        except Exception:
            # A disconnected PC or a temporary inventory failure must not stop
            # the command lane or erase the last successfully observed disks.
            pass
        return reported

    def _read_helpers(self, envelope):
        """Read, once each, the PCs somebody is waiting on a helper report for."""
        if self._helper_read is None or not self._on_demand:
            return
        try:
            targets = envelope.get("requested_helper")
            if not isinstance(targets, list) or any(not is_pc_device_id(item) for item in targets):
                return
            now = self._clock()
            self._helper_served = {key: at for key, at in self._helper_served.items()
                                   if now - at < HELPER_SERVED_SECONDS}
            targets = sorted(item for item in set(targets) if item not in self._helper_served)
            if not targets:
                return
            self._asked_now = True
            self._helper_served.update(dict.fromkeys(targets, now))
            self._helper_read(targets)
        except Exception:
            # A PC that cannot be read costs this one ask; the queue forgets it and the reader moves on.
            pass

    def _pause(self, started, ok):
        """Seconds to wait before the next call. A call that waited for asks is followed at once."""
        if not self._wait_seconds:
            return DRIVE_REFRESH_SECONDS
        if not ok:
            return ON_DEMAND_RETRY_SECONDS
        if self._asked_now or self._clock() - started >= self._wait_seconds - 1:
            return 0
        return ON_DEMAND_PACE_SECONDS

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()

        def work():
            while not self._stop.is_set():
                started = self._clock()
                self.tick()
                self._stop.wait(self._pause(started, self._last_ok))

        self._thread = threading.Thread(target=work, name="mesh-drive-inventory", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()

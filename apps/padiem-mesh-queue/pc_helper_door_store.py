"""What the queue does when a helper knocks at its own door (#9124, step four).

The key check is the device key store's (#9480): this module only decides what the
knock is worth. Three things live here and nowhere else:

* the per-PC budget. A verified helper may connect so many times a minute and may have
  so many knocks being answered at once; past either it is told to wait. The budget is
  kept per PC link and applied only AFTER the key was verified, so nobody can use it to
  lock a PC out by naming it;
* the per-source failure budget, the same ten failures in ten minutes the other device
  doors allow, kept in memory because this door has no table of its own;
* the audit line. Every knock leaves one line on the queue's standard output: result, the
  internal reason a refusal came from, the PC's last six characters and a short digest of
  the source. A source that is already being turned away, and a PC that is already being
  told to wait, are said once per window, so a flood cannot become a log flood. The line never carries a key, a signature, a nonce or
  a token, and no reason ever reaches the requester: the answer for every refusal is the
  same.

The budgets are in memory, so they start over when the queue restarts. Replay and
revocation are in the database and do not.
"""

from __future__ import annotations

import asyncio
from collections import deque
from datetime import datetime, timezone

from app.mcp_device_selection import device_id6

from pc_device_key_store import FAILURE_LIMIT, FAILURE_WINDOW_SECONDS

HELPER_DOOR_METHODS = frozenset({"connect_pc_helper"})
CONNECTS_PER_WINDOW = 6  # tier-limit-keep: 1 a PC's own door budget; a helper that retries faster is told to wait
BUDGET_WINDOW_SECONDS = 60  # tier-limit-keep: 1 the window the per-PC connect budget is counted in
CONCURRENT_PER_PC = 2  # tier-limit-keep: 1 knocks one PC may have being answered at the same moment
SOURCES_TRACKED = 50000  # tier-limit-keep: 4 memory held for per-source failure counts; a full table stops adding sources


class PcHelperDoorStore:
    def __init__(self, device_keys, *, now=None, connects_per_window=CONNECTS_PER_WINDOW,
                 concurrent_per_pc=CONCURRENT_PER_PC):
        self.device_keys = device_keys
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._connects_per_window = connects_per_window
        self._concurrent_per_pc = concurrent_per_pc
        self._connects: dict[str, deque] = {}
        self._in_flight: dict[str, int] = {}
        self._failures: dict[tuple[int, str], int] = {}
        self._turned_away: set[tuple[int, str]] = set()
        self._limited_said: dict[str, int] = {}

    def _audit(self, result: str, reason: str, device_node, source: str) -> None:
        print("pc_helper_door result=%s reason=%s device=%s source=%s" % (
            result, reason, device_id6(device_node) or "none",
            (source or "")[:8] or "none"),  # tier-limit-keep: 1 the audit shows a short source digest, never the whole one
            flush=True)

    def _failure_window(self, epoch: int) -> int:
        window = epoch - epoch % FAILURE_WINDOW_SECONDS
        for key in [key for key in self._failures if key[0] < window]:
            del self._failures[key]
        self._turned_away = {key for key in self._turned_away if key[0] >= window}
        return window

    def _count_failure(self, window: int, source: str) -> None:
        key = (window, source)
        if key in self._failures or len(self._failures) < SOURCES_TRACKED:
            self._failures[key] = self._failures.get(key, 0) + 1

    def _admit(self, link_id: str, epoch: int) -> int:
        """0 when the PC may connect now, else the seconds it should wait."""
        recent = self._connects.setdefault(link_id, deque())
        while recent and recent[0] <= epoch - BUDGET_WINDOW_SECONDS:
            recent.popleft()
        if len(recent) >= self._connects_per_window:
            return recent[0] + BUDGET_WINDOW_SECONDS - epoch
        if self._in_flight.get(link_id, 0) >= self._concurrent_per_pc:
            return 1
        recent.append(epoch)
        return 0

    async def connect_pc_helper(self, *, node, body_sha256, device_proof):
        source = device_proof.get("source_sha256") if isinstance(device_proof, dict) else None
        source = source if isinstance(source, str) else ""
        epoch = int(self._now().timestamp())
        window = self._failure_window(epoch)
        if source and self._failures.get((window, source), 0) >= FAILURE_LIMIT:
            if (window, source) not in self._turned_away:
                self._turned_away.add((window, source))
                self._audit("refused", "source_throttled", None, source)
            return {"outcome": "throttled", "retry_after": window + FAILURE_WINDOW_SECONDS - epoch}
        verdict = await self.device_keys.authorize_connect(
            node=node, body_sha256=body_sha256, device_proof=device_proof)
        if verdict.get("outcome") != "verified":
            if source:
                self._count_failure(window, source)
            self._audit("refused", verdict.get("reason", "refused"),
                        verdict.get("device_node"), source)
            return {"outcome": "unknown"}
        link_id = verdict["link_id"]
        wait = self._admit(link_id, epoch)
        if wait:
            if self._limited_said.get(link_id, epoch - BUDGET_WINDOW_SECONDS - 1) <= epoch - BUDGET_WINDOW_SECONDS:
                self._limited_said[link_id] = epoch
                self._audit("limited", "pc_budget", node, source)
            return {"outcome": "limited", "retry_after": max(1, wait)}
        self._in_flight[link_id] = self._in_flight.get(link_id, 0) + 1
        try:
            await self._hold()
            self._audit("accepted", "verified", node, source)
            return {"outcome": "connected", "pc": device_id6(node), "server_time": epoch}
        finally:
            remaining = self._in_flight.get(link_id, 1) - 1
            if remaining > 0:
                self._in_flight[link_id] = remaining
            else:
                self._in_flight.pop(link_id, None)

    async def _hold(self) -> None:
        """The place a knock is held while it is answered; a test widens it."""
        await asyncio.sleep(0)

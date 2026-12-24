"""What the queue does when a helper knocks at its own door (#9124, step four).

The key check is the device key store's (#9480): this module only decides what the
knock is worth. Three things live here and nowhere else:

* the per-PC budget. A verified helper may connect so many times a minute and may have
  so many knocks being answered at once; past either it is told to wait. The budget is
  kept per PC link and applied only AFTER the key was verified, so nobody can use it to
  lock a PC out by naming it;
* the per-source failure budget, the same ten failures in ten minutes the other device
  doors allow, kept in memory because this door has no table of its own;
* the audit line (the jobs door of step five reuses all three through ``guarded``). Every
  knock leaves one line on the queue's standard output: result, the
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


class Knock:
    """One counted knock. It is one object, so taking it off the count can only ever take off itself."""

    __slots__ = ("epoch", "after")

    def __init__(self) -> None:
        self.epoch = 0
        #: The knock before this one, when that was told to come back for a job.
        self.after: Knock | None = None


class PcHelperDoorStore:
    def __init__(self, device_keys, *, now=None, connects_per_window=CONNECTS_PER_WINDOW,
                 concurrent_per_pc=CONCURRENT_PER_PC):
        self.device_keys = device_keys
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._connects_per_window = connects_per_window
        self._concurrent_per_pc = concurrent_per_pc
        self._connects: dict[tuple[str, str], deque] = {}
        #: A knock that was told to come back at once for a job, until the PC's next knock.
        self._sent_back: dict[tuple[str, str], Knock] = {}
        self._in_flight: dict[tuple[str, str], int] = {}
        self._failures: dict[tuple[int, str], int] = {}
        self._turned_away: set[tuple[int, str]] = set()
        self._limited_said: dict[tuple[str, str], int] = {}

    def _audit(self, result: str, reason: str, device_node, source: str, *,
               head: str = "pc_helper_door", tail: str = "") -> None:
        print("%s result=%s reason=%s device=%s source=%s%s" % (
            head, result, reason, device_id6(device_node) or "none",
            (source or "")[:8] or "none", tail),  # tier-limit-keep: 1 the audit shows a short source digest, never the whole one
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

    def _admit(self, key: tuple[str, str], epoch: int, per_window: int, knock: Knock) -> int:
        """0 when the PC may knock at this door now, else the seconds it should wait.

        A PC told to come back for a job is let in on that knock's place in the count; both stay
        counted unless the job is then taken (``uncount``).
        """
        recent = self._connects.setdefault(key, deque())
        while recent and recent[0].epoch <= epoch - BUDGET_WINDOW_SECONDS:
            recent.popleft()
        after = self._sent_back.get(key)
        over = len(recent) - (after in recent) - per_window
        if over >= 0:
            return recent[over].epoch + BUDGET_WINDOW_SECONDS - epoch
        if self._in_flight.get(key, 0) >= self._concurrent_per_pc:
            return 1
        knock.epoch, knock.after = epoch, self._sent_back.pop(key, None)
        recent.append(knock)
        return 0

    def uncount(self, kind: str, link_id: str, knock: Knock) -> None:
        """This knock left with a job: it, and the one that sent it, no longer use the budget.

        Only these very knocks are removed, once, and only while they are still counted, so other
        knocks in between change nothing and the count never goes below what is left.
        """
        recent = self._connects.get((kind, link_id), ())
        for spent in (knock, knock.after):
            if spent in recent:
                recent.remove(spent)

    def send_back(self, kind: str, link_id: str, knock: Knock) -> None:
        """This knock is told to come back at once because a job is there."""
        self._sent_back[(kind, link_id)] = knock

    async def connect_pc_helper(self, *, node, body_sha256, device_proof, install_receipt=False):
        async def answer(link_id, epoch):
            if install_receipt is True:
                from pc_install_tickets import confirm

                await confirm(self.device_keys.db, link_id=link_id, node=node,
                              public=device_proof["public"], now=self._now())
            reply = {"outcome": "connected", "pc": device_id6(node), "server_time": epoch}
            return reply, "accepted", "verified", ""

        return await self.guarded(
            kind="connect", head="pc_helper_door", authorize=self.device_keys.authorize_connect,
            per_window=self._connects_per_window, node=node, body_sha256=body_sha256,
            device_proof=device_proof, work=answer)

    async def guarded(self, *, kind, head, authorize, per_window, node, body_sha256,
                      device_proof, work, knock=None):
        """One knock at one door: source budget, key check, PC budget, then the door's own work.

        ``work(link_id, epoch)`` runs only for a verified key inside the PC's budget and
        returns ``(reply, audit result, audit reason, audit tail)``. The budgets are kept
        per door (``kind``) and per PC link, so a busy jobs door never uses up the connect
        door's turns. ``knock`` is the caller's own name for this one, to take it off later.
        """
        source = device_proof.get("source_sha256") if isinstance(device_proof, dict) else None
        source = source if isinstance(source, str) else ""
        epoch = int(self._now().timestamp())
        window = self._failure_window(epoch)
        if source and self._failures.get((window, source), 0) >= FAILURE_LIMIT:
            if (window, source) not in self._turned_away:
                self._turned_away.add((window, source))
                self._audit("refused", "source_throttled", None, source, head=head)
            return {"outcome": "throttled", "retry_after": window + FAILURE_WINDOW_SECONDS - epoch}
        verdict = await authorize(node=node, body_sha256=body_sha256, device_proof=device_proof)
        if verdict.get("outcome") != "verified":
            if source:
                self._count_failure(window, source)
            self._audit("refused", verdict.get("reason", "refused"),
                        verdict.get("device_node"), source, head=head)
            return {"outcome": "unknown"}
        link_id = verdict["link_id"]
        key = (kind, link_id)
        wait = self._admit(key, epoch, per_window, knock or Knock())
        if wait:
            if self._limited_said.get(key, epoch - BUDGET_WINDOW_SECONDS - 1) <= epoch - BUDGET_WINDOW_SECONDS:
                self._limited_said[key] = epoch
                self._audit("limited", "pc_budget", node, source, head=head)
            return {"outcome": "limited", "retry_after": max(1, wait)}
        self._in_flight[key] = self._in_flight.get(key, 0) + 1
        try:
            await self._hold()
            reply, result, reason, tail = await work(link_id, epoch)
            self._audit(result, reason, node, source, head=head, tail=tail)
            return reply
        finally:
            remaining = self._in_flight.get(key, 1) - 1
            if remaining > 0:
                self._in_flight[key] = remaining
            else:
                self._in_flight.pop(key, None)

    async def _hold(self) -> None:
        """The place a knock is held while it is answered; a test widens it."""
        await asyncio.sleep(0)

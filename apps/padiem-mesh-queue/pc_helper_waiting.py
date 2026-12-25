"""The PC helpers that wait at the jobs door for their next job (#9124).

A helper that says how long it will wait is answered as soon as a job is assigned to its PC,
instead of finding it at its next ask half a minute later. While it waits nothing reads the
database: the queue is one process and every assignment happens in it, so the assignment itself
wakes the waiting request. The Chat host may run several workers; their requests all wait here.

* One request per PC link waits. A newer one ends the older one with an empty answer.
* The claim is made last. A request that has been open for longer than FRESH_SECONDS may belong to
  a PC that has gone to sleep without closing it, so it is not given the job: it is told to ask
  again at once, and the new request, which proves the PC is there, takes it. An ask that leaves
  with a job, and the one that sent it, do not count against the door's budget; empty answers and
  refusals do.
* A wake that was missed costs time only. The wait ends by itself and the helper asks again.
"""
from __future__ import annotations

import asyncio

from app.history_constants import ORACLE_MESH_CLAIM_LEASE_SECONDS
from pc_helper_door_store import BUDGET_WINDOW_SECONDS

#: The longest a request is held: a third of the lease in which its ask counts the helper as
#: present, so a helper that waits, is cut off and asks again is still present all along. It is
#: also well inside the two minutes the public tunnel's edge waits for an answer (125 seconds).
HOLD_SECONDS = ORACLE_MESH_CLAIM_LEASE_SECONDS // 3  # tier-limit-keep: 3 받는 쪽 한계 - 접속 판정 시간의 3분의 1, 끝나면 바로 다시 물음


def fresh_seconds(takes_per_window: int) -> float:
    """How recent an ask must be to be given a job itself (see the module text)."""
    return 2 * BUDGET_WINDOW_SECONDS / takes_per_window


class Waiting:
    """One held request of one PC link."""

    def __init__(self) -> None:
        self.woken = asyncio.Event()
        self.replaced = False
        #: Set when it ends because a job is there for the PC's next ask.
        self.job_there = False
        #: Set when the server wants something else said (its status): the PC is told to ask again at once.
        self.ask_now = False

    async def wake_within(self, seconds: float) -> bool:
        try:
            await asyncio.wait_for(self.woken.wait(), seconds)
        except asyncio.TimeoutError:
            return False
        self.woken.clear()
        return True


class WaitingHelpers:
    def __init__(self) -> None:
        self._by_link: dict[str, Waiting] = {}

    def __len__(self) -> int:
        return len(self._by_link)

    def enter(self, link_id: str) -> Waiting:
        older = self._by_link.get(link_id)
        if older is not None:
            older.replaced = True
            older.woken.set()
        self._by_link[link_id] = waiting = Waiting()
        return waiting

    def leave(self, link_id: str, waiting: Waiting) -> None:
        if self._by_link.get(link_id) is waiting:
            del self._by_link[link_id]

    def tell(self, link_id: str) -> None:
        """End this PC's wait now, so that the answer it gets carries what the server asks for."""
        waiting = self._by_link.get(link_id)
        if waiting is not None:
            waiting.ask_now = True
            waiting.woken.set()

    def wake_all(self) -> None:
        for waiting in self._by_link.values():
            waiting.woken.set()

    def wake(self, link_id: str) -> None:
        waiting = self._by_link.get(link_id)
        if waiting is not None:
            waiting.woken.set()

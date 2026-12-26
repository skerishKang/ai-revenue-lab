"""Requests in the queue that wait for one PC result to move (#261226).

A status read that asks to wait is answered when the dispatch row changes state or
when its time is up. The wait is event-driven: a state transition wakes it, and after
each existing STOP_LOOK check it reads the row once again so a missed notification
still answers promptly without short-interval polling. Several requests may wait for
the same dispatch; all of them wake. A wait that is cancelled or that ends leaves
nothing behind.
"""
from __future__ import annotations

import asyncio


class ResultWaiter:
    """One held status request."""

    def __init__(self) -> None:
        self.woken = asyncio.Event()

    async def wake_within(self, seconds: float) -> bool:
        try:
            await asyncio.wait_for(self.woken.wait(), seconds)
        except asyncio.TimeoutError:
            return False
        self.woken.clear()
        return True


class DispatchResults:
    """The held status requests grouped by the dispatch they watch."""

    def __init__(self) -> None:
        self._by_dispatch: dict[str, set[ResultWaiter]] = {}

    def __len__(self) -> int:
        return sum(len(group) for group in self._by_dispatch.values())

    def enter(self, dispatch_id: str) -> ResultWaiter:
        waiter = ResultWaiter()
        self._by_dispatch.setdefault(dispatch_id, set()).add(waiter)
        return waiter

    def leave(self, dispatch_id: str, waiter: ResultWaiter) -> None:
        group = self._by_dispatch.get(dispatch_id)
        if group is None:
            return
        group.discard(waiter)
        if not group:
            del self._by_dispatch[dispatch_id]

    def wake(self, dispatch_id: str) -> None:
        for waiter in list(self._by_dispatch.get(dispatch_id, ())):
            waiter.woken.set()

    def wake_all(self) -> None:
        for group in list(self._by_dispatch.values()):
            for waiter in list(group):
                waiter.woken.set()

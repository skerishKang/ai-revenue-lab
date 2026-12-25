"""Say when the executor's line moves, so a poll that waits is answered then (MESH_QUEUE_EXECUTOR_WAKE).

The executor's poll may wait a few seconds for a dispatch. Until now it looked at the line again every
two seconds, so a dispatch staged just after a look waited for the next one. With the switch on, the
poll waits here instead: it is woken as soon as a dispatch is staged, or one ends and so may have freed
its PC's line for the next.

* A mark, not a job. ``mark`` is a number that changes whenever the line moves. A poll takes the mark
  before it looks, looks, and then waits for a mark other than that one, so a move between its look and
  its wait is not missed. What may be claimed is decided where it always was, by the poll's own read
  and claim: polls woken by the same move all look, and one claim wins as before.
* A wake that is missed costs time only. The wait ends by itself and the poll looks again as it did,
  which is also how the moves that only a clock makes (a lease that ran out) are found.
* Everything is in this process's memory; the poll that waits is served by this process too.
"""
from __future__ import annotations

import asyncio


class ExecutorLine:
    def __init__(self) -> None:
        self.mark = 0
        self._moved = asyncio.Event()

    def moved(self) -> None:
        """A dispatch was staged or ended: every poll that waits looks again now."""
        self.mark += 1
        waited_on, self._moved = self._moved, asyncio.Event()
        waited_on.set()

    async def moved_since(self, mark, pause) -> bool:
        """Whether the line moved after ``mark`` was taken; waits for that until ``pause()`` is over.

        ``pause`` makes the caller's own wait: the poll gives the pause it always made between two
        looks, so its length stays where it was decided. It is made here, so a wait that is not
        needed is never made.
        """
        if mark != self.mark:
            return True
        clock = asyncio.ensure_future(pause())
        moved = asyncio.ensure_future(self._moved.wait())
        try:
            await asyncio.wait({moved, clock}, return_when=asyncio.FIRST_COMPLETED)
            if clock.done():
                clock.result()      # a pause that failed fails this wait, as it did when it was the wait
            return mark != self.mark
        finally:
            clock.cancel()
            moved.cancel()

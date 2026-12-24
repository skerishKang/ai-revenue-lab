"""Hold one HTTP request open while its answer is awaited, and let go at once when there is no one to answer.

A PC helper may ask its jobs door to be answered only when a job is there (#9124). Such a request
waits in two places, the Chat host and the queue, and both need the same three ends: the answer
came, the caller went away, or this server was told to stop. In the last two the awaited work is
cancelled, so nothing is done for a caller who can no longer hear about it.
"""
from __future__ import annotations

import asyncio
from typing import Any, Awaitable

from starlette.requests import Request

from .stop_notice import server_stopping

#: How often a held request looks whether its server was told to stop. It reads one flag in memory.
STOP_LOOK = 1


class CallerGone(Exception):
    """The caller closed the connection before there was an answer."""


class ServerStopping(Exception):
    """This server was told to stop while the answer was awaited."""


async def _disconnected(request: Request) -> None:
    while (await request.receive()).get("type") != "http.disconnect":
        pass


async def answer_while_connected(request: Request, work: Awaitable[Any], *, watch_stop: bool = True) -> Any:
    """``await work`` for a request whose body was already read; see the module text for the ends.

    ``watch_stop=False`` is for work that watches for the stop itself and then still has an answer.
    """
    answer = asyncio.ensure_future(work)
    gone = asyncio.ensure_future(_disconnected(request))
    try:
        while True:
            await asyncio.wait({answer, gone}, timeout=STOP_LOOK, return_when=asyncio.FIRST_COMPLETED)
            if answer.done():
                return answer.result()
            if gone.done():
                raise CallerGone
            if watch_stop and server_stopping():
                raise ServerStopping
    finally:
        for task in (answer, gone):
            if not task.done():
                task.cancel()
        await asyncio.gather(answer, gone, return_exceptions=True)

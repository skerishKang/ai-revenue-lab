"""SSE bridge with an HTTP error boundary before the first usable content."""
from __future__ import annotations

import asyncio
import json
from typing import Any

from starlette.requests import Request
from starlette.responses import Response, StreamingResponse

from .generic_task import GenericService

_Event = tuple[str, dict[str, Any]]


def _sse(event: str, payload: dict[str, Any]) -> str:
    data = json.dumps(payload, separators=(",", ":"), allow_nan=False)
    return f"event: {event}\ndata: {data}\n\n"


class _GenericStreamResponse(StreamingResponse):
    """Own and close the producer, including an ASGI send/disconnect error."""

    def __init__(self, first: _Event, events: asyncio.Queue[_Event],
                 task: asyncio.Task, headers):
        self._task = task
        super().__init__(self._frames(first, events), headers=headers,
                         media_type="text/event-stream")

    async def _frames(self, first: _Event, events: asyncio.Queue[_Event]):
        yield _sse("start", {"rank": first[1]["rank"]})
        event = first
        while event is not None:
            yield _sse(*event)
            event = await _next_event(events, self._task)
        answer = await self._task
        complete = {name: answer[name] for name in ("status", "rank", "elapsed_ms", "attempt_id")}
        complete.update(tool_call=answer.get("tool_call"),
                        tools_supported=answer.get("tools_supported", False))
        if answer["status"] != "ok":
            # Headers are already committed; an interrupted answer ends in-band.
            complete["error"] = {"code": "generic_model_unavailable"}
        yield _sse("complete", complete)

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            await _stop(self._task)


async def _stop(task: asyncio.Task) -> None:
    if not task.done():
        task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def _next_event(events: asyncio.Queue[_Event], producer: asyncio.Task) -> _Event | None:
    if producer.done():
        return None if events.empty() else events.get_nowait()
    next_event = asyncio.create_task(events.get())
    try:
        await asyncio.wait({next_event, producer}, return_when=asyncio.FIRST_COMPLETED)
        if next_event.done():
            return next_event.result()
    finally:
        await _stop(next_event)
    return None if events.empty() else events.get_nowait()


async def _wait_disconnect(request: Request) -> None:
    while (await request.receive())["type"] != "http.disconnect":
        pass


async def open_generic_stream(service: GenericService, body: Any, app_id: str,
                              request: Request, headers: dict[str, str]) -> Response | dict[str, Any]:
    """Keep JSON HTTP failures possible until the first SSE content is ready."""
    events: asyncio.Queue[_Event] = asyncio.Queue(maxsize=1)

    async def publish(event: str, payload: dict[str, Any]) -> None:
        await events.put((event, payload))

    task = asyncio.create_task(service.generate(body, app_id=app_id, publish=publish))
    waiting = asyncio.create_task(_next_event(events, task))
    disconnected = asyncio.create_task(_wait_disconnect(request))
    try:
        done, _ = await asyncio.wait({waiting, disconnected}, return_when=asyncio.FIRST_COMPLETED)
        if disconnected in done:
            disconnected.result()
            await _stop(task)
            return Response(status_code=499)
        first = waiting.result()
        if first is None:
            return await task
        return _GenericStreamResponse(first, events, task, {**headers, "X-Accel-Buffering": "no"})
    except BaseException:
        await _stop(task)
        raise
    finally:
        await _stop(disconnected)
        await _stop(waiting)

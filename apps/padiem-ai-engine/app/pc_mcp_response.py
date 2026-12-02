"""Hand back a durable PC job when the administrator's MCP response is due."""

import asyncio
import time
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from functools import wraps

from kagent.pc_query_adapter import PC_QUERY_RUN_SCOPE
from padiem_ai_core.pc_gateway import MCP_RESPONSE_WAIT_SECONDS


@dataclass
class _ResponseWindow:
    timer: asyncio.Timeout
    deadline: float
    on_accept: Callable[[str], dict] | None = None
    running_answer: dict | None = None


_window: ContextVar[_ResponseWindow | None] = ContextVar("pc_mcp_response_window", default=None)


def watch_mcp_dispatch(running_answer: dict) -> None:
    """Only arm the HTTP timeout after the PC queue supplied a correlated job ID."""
    window = _window.get()
    if window is not None:
        window.running_answer = running_answer
        window.timer.reschedule(window.deadline)


def accepted_mcp_dispatch(dispatch_id: str) -> None:
    window = _window.get()
    if window is not None and window.on_accept is not None:
        watch_mcp_dispatch(window.on_accept(dispatch_id))


def bounded_mcp_response(handler, *, handback=None, unanswered=None):
    """Answer inside the response window; ``unanswered`` names a failure where Chat never replied."""
    @wraps(handler)
    async def run(arguments):
        outer = _window.get()
        if outer is not None:
            # A whole-file read can delegate to a fresh range dispatch. Keep the
            # original deadline, but never interrupt submission of the new job.
            outer.timer.reschedule(None)
            previous = outer.on_accept
            outer.on_accept = (lambda job: handback(job, arguments)) if handback else None
            try:
                return await handler(arguments)
            finally:
                outer.on_accept = previous
        state = PC_QUERY_RUN_SCOPE.get()
        if not isinstance(state, dict) or state.get("unbounded_wait") is not True:
            return await handler(arguments)

        remaining = MCP_RESPONSE_WAIT_SECONDS
        if state.get("response_due_ms") is not None:
            remaining = min(remaining, max(0.0, state["response_due_ms"] / 1000 - time.time()))
        window = _ResponseWindow(asyncio.timeout(None), asyncio.get_running_loop().time() + remaining)
        if handback is not None:
            window.on_accept = lambda job: handback(job, arguments)
        token = _window.set(window)
        try:
            async with window.timer:
                return await handler(arguments)
        except TimeoutError:
            if window.timer.expired() and window.running_answer is not None:
                return window.running_answer
            raise
        except Exception as exc:
            # #261202: Chat stops answering while it restarts. Once the PC queue holds this job
            # (the window is armed), the caller gets the handback a due response gives and reads
            # the same job again. Before that nothing runs yet and the failure stays a failure.
            if (unanswered is not None and unanswered(exc)
                    and window.running_answer is not None and window.timer.when() is not None):
                return window.running_answer
            raise
        finally:
            _window.reset(token)

    return run

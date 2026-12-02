"""Test servers a module starts on a thread and leaves running (#9315).

A uvicorn server on a thread ticks its own event loop through ``asyncio.sleep``
every 0.1 seconds until it is told to exit. A test that swaps ``asyncio.sleep``
for its own duration swaps it for that loop too. One module left its stand-in
server running, so a later test that records its sleeps recorded that loop's
ticks by the million; its assertion failed and the comparison pytest prints on
CI never finished, which stopped the whole run.

Only a server this suite can tell to stop is looked for: a uvicorn ``Server``
whose ``run`` is the target of a live thread and that was not told to exit.
"""
from __future__ import annotations

import threading
from typing import Any


def _server_of(thread: threading.Thread) -> Any:
    # The target stays on the thread object while it runs.
    owner = getattr(getattr(thread, "_target", None), "__self__", None)
    if owner is None or type(owner).__module__.split(".")[0] != "uvicorn":
        return None
    return owner


def threads_now() -> set[int]:
    """The threads alive at this moment, to compare against later."""
    return {id(thread) for thread in threading.enumerate()}


def left_running(before: set[int]) -> list[tuple[threading.Thread, Any]]:
    """Servers started on a thread after ``before`` that still run and were not told to stop."""
    found = []
    for thread in threading.enumerate():
        if id(thread) in before or not thread.is_alive():
            continue
        server = _server_of(thread)
        if server is not None and not getattr(server, "should_exit", False):
            found.append((thread, server))
    return found


def stop(found: list[tuple[threading.Thread, Any]], timeout: float = 10.0) -> None:
    for _, server in found:
        server.should_exit = True
    for thread, _ in found:
        thread.join(timeout)

"""Lets a request that is only waiting learn that its server was told to stop.

When the service restarts, the server stops taking connections and then waits for every open
request to end. A long poll has nothing left to do but wait, so the stop lasted as long as the
poll had left (#261202). Such a wait asks here and answers at once with what it already has: the
work it was watching keeps running where it runs, and the caller reads it again.

Nothing is installed and nothing is kept here. The server records the stop on itself and leaves
its own handler on the stop signal for as long as it serves; this reads that record. With no
server on the signal (a test client, a server on another thread) the answer is always False and
every wait runs to its own limit, as before.
"""
from __future__ import annotations

import signal


def server_stopping() -> bool:
    server = getattr(signal.getsignal(signal.SIGTERM), "__self__", None)
    return getattr(server, "should_exit", None) is True

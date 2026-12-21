"""One summary line per minute for the connector-context hook (PR-B).

The hook runs inside the presence beat, and several of its exits used to be
silent. Each outcome is counted here, and one WARNING line per minute that saw any
outcome carries the counts. The line names the process that counted it: the queue
(which marks owners for the Chat host) or the Chat host (which ensures them).
Counts only: no owner, device, account, token or exception text is ever logged.
"""

from __future__ import annotations

import logging
import time
from collections import Counter
from datetime import datetime, timezone
from typing import Any, Callable

from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

#: Every outcome the hook can have. Anything else is ignored, never counted.
OUTCOMES = (
    "ensured",          # the authority answered ok
    "retry_later",      # the authority refused or failed; retried after the window
    "unavailable",      # no authority, or no ensure method on the app
    "throttled",        # an owner's window is still open
    "scheduled",        # the ensure was started in the background
    "marked",           # the queue left a mark for the Chat host to ensure
    "no_link",          # the beat named no active, unpaused link; the map answered
    "directory_error",  # the link directory call failed; the map answered
)
PROCESSES = frozenset({"chat", "queue"})
_STATE_ATTR = "pairing_connector_context_minute"
_PROCESS_ATTR = "connector_context_proc"


class ContextMinute:
    """Counts hook outcomes; flushes one WARNING line when the minute changes."""

    def __init__(self, clock: Callable[[], float] | None = None, *, proc: str = "chat") -> None:
        self._clock = time.time if clock is None else clock
        self._proc = proc if proc in PROCESSES else "chat"
        self._minute: str | None = None
        self._counts: Counter = Counter()

    def count(self, outcome: str) -> None:
        if outcome not in OUTCOMES:
            return
        stamp = datetime.fromtimestamp(self._clock(), timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
        if self._minute is not None and stamp != self._minute:
            self.flush()
        self._minute = stamp
        self._counts[outcome] += 1

    def snapshot(self) -> dict[str, int]:
        return {name: self._counts[name] for name in OUTCOMES}

    def flush(self) -> None:
        if self._minute is None or not self._counts:
            return
        _LOG.warning(
            "pairing_connector_context_minute minute=%s proc=%s %s",
            self._minute,
            self._proc,
            " ".join(f"{name}={self._counts[name]}" for name in OUTCOMES),
        )
        self._counts = Counter()


def context_minute(app: Any) -> ContextMinute:
    state = app.state
    minute = getattr(state, _STATE_ATTR, None)
    if not isinstance(minute, ContextMinute):
        minute = ContextMinute(proc=getattr(state, _PROCESS_ATTR, "chat"))
        setattr(state, _STATE_ATTR, minute)
    return minute


def count_outcome(app: Any, outcome: str) -> None:
    """Count one outcome. Never raises: counting must not change the hook."""
    try:
        context_minute(app).count(outcome)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="pairing_context_minute",
            stage="outcome_count", exc=exc)

"""The last answer a policy ledger gave, kept for a short time (#10034).

Four reads decide what a request may dispatch: the block policy, the policy
revision the final dispatch guard is built on, the route ledger, and the
final dispatch guard's own policy read at the provider boundary. A read that
raises is not an answer, so it never passes for "nothing there". It is also no
reason to stop every product for one failed query, so each of the four stands
on the last answer the same store gave:

* the store answers: that answer is used, and kept;
* the read raises and this store answered less than ``KEPT_READ_SECONDS`` ago:
  the kept answer is used, and one line records the kind and place of the
  failure (never its text);
* the read raises and nothing that recent is kept: ``LedgerUnreadable``. The
  caller refuses.

What a kept answer can get wrong. It is the ledger as it was, so a rule written
after it was read is missing from it. A block added just before the store stops
answering is not applied by a process whose last read was before the block.
That lasts at most ``KEPT_READ_SECONDS`` from that last read, which is never
later than the write, so a new block is late by less than that. A removed block
or a re-enabled grade is late by the same time, in the stricter direction.

Where the answers live. In this process's memory, under the store object that
gave them. Worker processes share the database, never this table: a process
that has not read cannot borrow another's answer, and a process that already
read a newer rule never falls back to another's older one. Ages are measured on
this process's own monotonic clock.

One request, one read. Inside one HTTP request a store is read once: later reads
in that request reuse the answer the first one got, while that answer is younger
than ``KEPT_READ_SECONDS``. The reuse ends with the request, including the final
dispatch guard's own read at the provider boundary.
"""
from __future__ import annotations

import logging
import time
import weakref
from typing import NamedTuple

from .owner_model_preview_routes import _ROSTER_CACHE_TTL_DEFAULT
from .request_telemetry import current_request_values
from .swallowed_failure_log import log_swallowed_failure

#: How long a kept answer may stand in for a ledger that does not answer. Not a
#: new number: it is the window in which an administrator's model change already
#: becomes visible to products (the B14 roster window, #6460). A policy change
#: that reaches a process late because its store stopped answering is late by no
#: more than a change to the roster already is.
KEPT_READ_SECONDS = _ROSTER_CACHE_TTL_DEFAULT


class LedgerUnreadable(Exception):
    """The ledger was asked, did not answer, and no kept answer is recent enough."""


class _Kept(NamedTuple):
    value: object
    read_at: float


#: store -> workspace -> last ledger answer. Weak keys: an entry goes with its
#: store, and a store is never taken for another one at a reused address.
_KEPT: "weakref.WeakKeyDictionary[object, dict[str, _Kept]]" = weakref.WeakKeyDictionary()
_REQUEST_KEY = "kept_ledger_read"


def _now() -> float:
    return time.monotonic()


def _recent(read_at: float, now: float) -> bool:
    return 0.0 <= now - read_at < KEPT_READ_SECONDS


def _kept(store: object, workspace: str, now: float) -> _Kept | None:
    try:
        kept = _KEPT.get(store, {}).get(workspace)
    except TypeError:
        return None
    if kept is None or not _recent(kept.read_at, now):
        return None
    return kept


def _keep(store: object, workspace: str, kept: _Kept | None) -> None:
    try:
        answers = _KEPT.setdefault(store, {})
    except TypeError:
        # A store that cannot be a weak key keeps nothing: its failed read refuses.
        return
    if kept is None:
        answers.pop(workspace, None)
    else:
        answers[workspace] = kept


def forget_kept_reads() -> None:
    """Drop every kept answer of this process (tests, and a host that rebuilds its stores)."""
    _KEPT.clear()


class KeptLedgerRead:
    """One site's read of one ledger: a ``with`` block around the site's own read.

    The read stays where it was, in the site's own function, so the place a
    failure is recorded at is still that site or the store beneath it::

        with KeptLedgerRead(store, workspace, kind=..., ...) as ledger:
            if ledger.unread:
                ledger.answer = await store.snapshot(workspace)
        snapshot = ledger.answer

    Entering looks for an answer this request already read. Leaving keeps a new
    answer, or, when the block raised, puts the kept answer in its place or
    raises ``LedgerUnreadable``. Only an answer of ``kind`` (the ledger's snapshot
    type) is kept or reused. Any other answer is handed back untouched for the
    site's existing handling, and it ends the kept one: the store's last answer
    is then no longer that ledger.
    """

    __slots__ = ("answer", "unread", "_store", "_workspace", "_kind", "_logger", "_event", "_stage")

    def __init__(
        self, store: object, workspace: str, *, kind: type,
        logger: logging.Logger, event: str, stage: str,
    ) -> None:
        self.answer: object = None
        self.unread = True
        self._store = store
        self._workspace = workspace
        self._kind = kind
        self._logger = logger
        self._event = event
        self._stage = stage

    def _request_key(self) -> tuple[str, int, str]:
        return (_REQUEST_KEY, id(self._store), self._workspace)

    def _reuse_in_request(self, kept: _Kept) -> None:
        values = current_request_values()
        if values is not None:
            # The answer keeps the time it was read: reuse inside the request
            # ends when a kept answer would end, never later.
            values[self._request_key()] = (self._store, kept)

    def __enter__(self) -> "KeptLedgerRead":
        values = current_request_values()
        if values is not None:
            seen = values.get(self._request_key())
            if seen is not None and seen[0] is self._store and _recent(seen[1].read_at, _now()):
                self.answer = seen[1].value
                self.unread = False
        return self

    def __exit__(self, exc_type, exc, traceback) -> bool:
        if not self.unread:
            return False
        if exc is None:
            if isinstance(self.answer, self._kind):
                kept = _Kept(self.answer, _now())
                _keep(self._store, self._workspace, kept)
                self._reuse_in_request(kept)
            else:
                _keep(self._store, self._workspace, None)
            return False
        if not isinstance(exc, Exception):
            # A cancelled request or an interpreter exit is not a failed read.
            return False
        kept = _kept(self._store, self._workspace, _now())
        if kept is None:
            log_swallowed_failure(self._logger, event=self._event, stage=self._stage, exc=exc)
            raise LedgerUnreadable() from None
        # The kept answer stands in. The line carries the same two facts as a
        # refused read; the stage says which of the two happened.
        log_swallowed_failure(
            self._logger, event=self._event, stage=self._stage + "_kept", exc=exc)
        self.answer = kept.value
        self._reuse_in_request(kept)
        return True


__all__ = [
    "KEPT_READ_SECONDS",
    "KeptLedgerRead",
    "LedgerUnreadable",
    "forget_kept_reads",
]

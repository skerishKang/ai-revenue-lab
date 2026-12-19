"""Shared values for the #10034 12th batch purge-marker tests."""
from __future__ import annotations

import json
from datetime import datetime, timezone

from app.conversation_purge import _PURGING_STALE_AFTER


def moment() -> datetime:
    return datetime.now(timezone.utc)


def iso(value: datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")


def stale_marker() -> str:
    """A marker twice as old as the retention purge's reclaim window."""
    return iso(moment() - _PURGING_STALE_AFTER * 2)


def fresh_marker() -> str:
    return iso(moment())


def answer(response):
    """(status, first error code) of a JSON response."""
    payload = json.loads(response.body)
    error = payload.get("error")
    code = error.get("code") if isinstance(error, dict) else error
    return response.status_code, code


class Unmark:
    """An async marker release that records its calls."""

    def __init__(self, result=True, error=None):
        self.result = result
        self.error = error
        self.calls = []

    async def __call__(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        if self.error is not None:
            raise self.error
        return self.result

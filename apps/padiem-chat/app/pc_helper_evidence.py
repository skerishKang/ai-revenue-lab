"""A PC's helper report on demand: read once when somebody needs it, reuse it for a short time.

The helper report (is the user-session helper ready, which release and parser digest is installed,
what the updater did) used to be refreshed for every PC by a round of the executor about every
51 seconds, whether anybody looked or not. Nothing asks a PC anything on its own now. A reader that
needs the report calls ensure_helper_report first:

* a report younger than HELPER_REUSE_SECONDS is used as it is, and nothing is asked;
* otherwise the PC is asked for through the queue, which keeps one ask per PC no matter how many
  requests, Chat workers or executor workers come looking, and the reader waits for the answer for at
  most HELPER_WAIT_SECONDS (a reader that only draws a screen does not wait: it asks and moves on,
  and the next look finds the report);
* a PC that is not connected is not asked, and a PC that did not answer a moment ago is not asked
  again inside the queue's retry window, so a dead path costs one wait and then nothing.

The readers keep their own freshness rule (180 s). This module only makes sure there is a report
inside it when they look, so none of them changes what it decides.

A screen is not a reason to read a PC. A page that stays open asks for its data again and again (every
minute, every few seconds while a pairing is being installed), and that must show what is stored. A PC is
read when a person looks (a screen is opened or brought back: the request carries LOOK_HEADER), when a person
presses something, and when a real PC command needs the report. is_look says which requests are the first kind.
"""
from __future__ import annotations

import asyncio
import inspect
import logging
import time
from datetime import datetime, timezone
from typing import Any

from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

#: How long a reader that needs the report waits for the executor to read the PC. A read is a short
#: command and a few small file reads (about two seconds in the 2026-12-02 journal); this leaves room
#: for a slow PC, and a longer wait would hold a user's request for a report that is not coming.
#: The request header a screen sends when a person has just opened or returned to it. A repeat request that only
#: refreshes what is shown does not carry it.
LOOK_HEADER = "x-padiem-look"
HELPER_WAIT_SECONDS = 10.0  # tier-limit-keep: 4 a few small reads on one PC, with room for a slow one
_LOOK_SECONDS = 0.5  # tier-limit-keep: 4 how often the stored report is looked at while waiting
#: A lookup that follows a wait bounds a report by "no later than now" at millisecond precision, so a report
#: stamped in the very millisecond the wait ended would not count. A moment is given before the reader looks.
_SETTLE_SECONDS = 0.003  # tier-limit-keep: 4 one clock millisecond, so the report is not newer than the look that follows


def is_look(request: Any) -> bool:
    """True when a person looked at this screen just now, not when the page asked again by itself."""
    try:
        return request.headers.get(LOOK_HEADER) == "1"
    except Exception:
        return False


async def _call(value: Any) -> Any:
    return await value if inspect.isawaitable(value) else value


def _stamp(row: Any) -> str | None:
    value = row.get("received_at") if isinstance(row, dict) else None
    return value if isinstance(value, str) and value else None


async def _connected(state: Any, device_id: str) -> bool:
    """A PC the server does not see connected is not asked; a presence read failure is not connected."""
    loader = getattr(getattr(state, "mesh_device_presence_store", None), "load", None)
    if not callable(loader):
        return True
    try:
        row = await _call(loader(device_id=device_id))
    except Exception as exc:
        log_swallowed_failure(_LOG, event="pc_helper_evidence", stage="connected", exc=exc)
        return False
    if not isinstance(row, dict) or row.get("device_id") != device_id:
        return True
    from .claw_local_access_source import mesh_presence_connected

    return mesh_presence_connected(row, device_id=device_id, now=datetime.now(timezone.utc))


async def _until_newer(store: Any, device_id: str, before: str | None, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while True:
        try:
            row = await _call(store.load_helper_ready(device_id=device_id))
        except Exception:
            row = None
        stamp = _stamp(row)
        if stamp is not None and stamp != before:
            return True
        if time.monotonic() >= deadline:
            return False
        await asyncio.sleep(_LOOK_SECONDS)


def _table(state: Any, name: str) -> dict:
    table = getattr(state, name, None)
    if not isinstance(table, dict):
        table = {}
        try:
            setattr(state, name, table)
        except Exception:
            pass
    return table


async def ensure_helper_report(state: Any, device_id: Any, *, wait: bool = True,
                                 closed_is_stale: bool = False,
                                 manifest_missing_is_stale: bool = False) -> bool:
    """True when this PC's stored helper report is inside the reuse window when this returns.

    `closed_is_stale`: a stored report that says the helper's pipe is closed is not trusted for the whole
    window (a helper that has just started opens it within moments), so one new read is asked for; the
    queue's retry window still keeps one PC from being read for every request.

    Never raises and never changes what a reader decides: a failure, a store that cannot ask, a PC
    that is not connected and a wait that ran out all answer False, and the reader then sees the
    stored report exactly as it did before this module existed.
    """
    store = getattr(state, "mesh_device_drive_store", None)
    ask = getattr(store, "request_helper_refresh", None)
    if not callable(ask) or not callable(getattr(store, "load_helper_ready", None)):
        return False
    try:
        if not await _connected(state, device_id):
            return False
        try:
            before = _stamp(await _call(store.load_helper_ready(device_id=device_id)))
        except Exception:
            before = None
        extra = {"stale_if_pipe_closed": True} if closed_is_stale else {}
        if manifest_missing_is_stale:
            extra["stale_if_manifest_missing"] = True
        verdict = await _call(ask(device_id=device_id, **extra))
        if verdict == "fresh":
            return True
        if verdict != "asked" or not wait:
            return False
        # A PC this process already waited on without an answer is not waited on again until the
        # queue would ask it again: a dead path costs one wait, not one per request.
        from .mesh_device_drive_store import HELPER_REQUEST_RETRY_SECONDS

        gave_up = _table(state, "pc_helper_report_gave_up")
        if time.monotonic() - gave_up.get(device_id, float("-inf")) < HELPER_REQUEST_RETRY_SECONDS:
            return False
        # One poll of the stored report per PC per process serves every request waiting on it.
        waits = _table(state, "pc_helper_report_waits")
        task = waits.get(device_id)
        if task is None or task.done():
            task = asyncio.ensure_future(_until_newer(store, device_id, before, HELPER_WAIT_SECONDS))
            waits[device_id] = task
            task.add_done_callback(lambda done, key=device_id: waits.pop(key, None)
                                   if waits.get(key) is done else None)
        answered = bool(await asyncio.wait_for(
            asyncio.shield(task), HELPER_WAIT_SECONDS + 1.0))  # tier-limit-keep: 4 the poll's own deadline plus one look
        if answered:
            await asyncio.sleep(_SETTLE_SECONDS)
        else:
            gave_up[device_id] = time.monotonic()
        return answered
    except Exception:
        return False


async def ask_for_drive_list(store: Any, device_id: Any, snapshot: Any) -> None:
    """Looking at a connected PC with a missing or old drive list is the ask for a new one.

    The store answers False inside its ten-minute reuse and its two-minute retry windows, so this
    costs the PC nothing while the list is fresh. It never waits and never hides a PC.
    """
    ask = getattr(store, "request_drive_refresh", None)
    if not callable(ask):
        return
    try:
        stamp = datetime.fromisoformat(snapshot["received_at"].replace("Z", "+00:00"))
        from .mesh_device_drive_store import DRIVE_REUSE_SECONDS

        if 0 <= (datetime.now(timezone.utc) - stamp).total_seconds() < DRIVE_REUSE_SECONDS:
            return
    except Exception:
        pass  # no list, or one that cannot be read: ask
    try:
        await _call(ask(device_id=device_id))
    except Exception:
        return


async def ensure_helper_reports(state: Any, device_ids: Any, *, wait: bool = True) -> None:
    """The same for several PCs at once, so the waits overlap instead of adding up."""
    ids = [value for value in dict.fromkeys(device_ids or ()) if isinstance(value, str) and value]
    if ids:
        await asyncio.gather(*(ensure_helper_report(state, value, wait=wait) for value in ids),
                             return_exceptions=True)


__all__ = ["HELPER_WAIT_SECONDS", "LOOK_HEADER", "ask_for_drive_list", "ensure_helper_report",
           "ensure_helper_reports", "is_look"]

"""A stale presence receipt is confirmed once, now, before a PC call is refused (#9342).

The online judgment reads one receipt per PC from ``mesh_device_presence_store`` and accepts it
for 180 s. After the periodic server-to-PC check was turned off (2026-12-02) and the helper report
became an on-demand read (#9326), the only writer left is the executor's presence beat, and that
beat does not cover every connected PC: it names the PCs the deployment lists, the nodes carrying a
pairing tag, and the nodes the local MeshCentral table showed connected. A member PC outside those
lists kept a stale receipt and every call to it was refused ``device_offline`` although the PC was
running - the same refusal a real user sees.

This module is the answer for exactly that moment. When the receipt is stale, the access judgment
asks this PC for one helper read now, through the same queue and MeshCentral path every PC read
already uses, and waits at most :data:`CONFIRM_BUDGET_SECONDS` for the answer. An answer inside the
budget is the PC being connected at that second: the receipt is stamped and the call proceeds. No
answer, a queue that answers ``backoff`` (the PC was asked a moment ago and did not answer) and any
error all refuse, exactly as before. Nothing here grants execution: the caller's owner, scope and
grant checks run unchanged after this returns True.

A PC on the direct path is never asked this way: its own helper's requests are the only evidence
(``mesh_presence_rule.choose_presence``), and an answer over the old path would call it connected
while no helper is there to take the job.

Three rules keep the check cheap and safe:

* **One ask per PC.** Concurrent requests for the same PC share one confirmation through the
  in-flight table, and an answer is reused for :data:`CONFIRM_CACHE_SECONDS`.
* **Bounded.** The wait is a wall-clock budget, not a retry loop of its own; the queue's own retry
  window (60 s) still stops a PC that did not answer from being asked again and again.
* **Fail-closed.** Timeout, ``backoff``, a store that cannot ask, an exception - all answer "not
  confirmed", and the caller refuses as it did before.
"""
from __future__ import annotations

import asyncio
import inspect
import logging
import time
from datetime import datetime, timezone
from typing import Any, Mapping

from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

#: How long a caller waits for the one helper read. The 2026-12-02 journal measured a helper read
#: at about two seconds, so this leaves room for a slow PC without holding a user's request.
CONFIRM_BUDGET_SECONDS = 3.0  # tier-limit-keep: 4 a helper read is about two seconds
#: A stored helper report counts as "connected now" inside this window. The report itself arrived
#: through the mesh path, so it is a read this PC answered moments ago.
CONFIRM_FRESH_SECONDS = 30.0  # tier-limit-keep: 6 well inside the 120 s reuse window
#: An answer is reused for this long, so a burst of calls to one PC costs one ask.
CONFIRM_CACHE_SECONDS = 5.0  # tier-limit-keep: 2 shorter than one user request
#: How often the stored report is looked at while waiting for the answer.
_POLL_SECONDS = 0.25  # tier-limit-keep: 4 twelve looks inside the budget


async def _call(value: Any) -> Any:
    return await value if inspect.isawaitable(value) else value


def _table(state: Any, name: str) -> dict:
    table = getattr(state, name, None)
    if not isinstance(table, dict):
        table = {}
        try:
            setattr(state, name, table)
        except Exception:
            pass
    return table


def _stamp(row: Any) -> str | None:
    value = row.get("received_at") if isinstance(row, Mapping) else None
    return value if isinstance(value, str) and value else None


def _age_seconds(row: Any, *, now: datetime) -> float | None:
    stamp = _stamp(row)
    if stamp is None:
        return None
    try:
        seen = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return None
    if seen.tzinfo is None:
        seen = seen.replace(tzinfo=timezone.utc)
    return (now - seen).total_seconds()


async def _load(state: Any, device_id: str) -> Mapping[str, Any] | None:
    loader = getattr(getattr(state, "mesh_device_presence_store", None), "load", None)
    if not callable(loader):
        return None
    try:
        # Both call shapes exist in the deployment: the store's own method takes
        # the id positionally, while several readers and test doubles name it.
        row = await _call(loader(device_id=device_id))
    except TypeError:
        try:
            row = await _call(loader(device_id))
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="pc_presence_instant", stage="load", exc=exc)
            return None
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="pc_presence_instant", stage="load", exc=exc)
        return None
    return row if isinstance(row, Mapping) else None


async def _confirm(state: Any, device_id: str, *, now: datetime, budget_seconds: float,
                   sleep: Any, monotonic: Any) -> bool:
    """Ask this PC for one helper read and say whether it answered inside the budget."""
    store = getattr(state, "mesh_device_drive_store", None)
    ask = getattr(store, "request_helper_refresh", None)
    reader = getattr(store, "load_helper_ready", None)
    if not callable(ask) or not callable(reader):
        return False

    async def stored_stamp() -> tuple[bool, str | None]:
        try:
            return True, _stamp(await _call(reader(device_id=device_id)))
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="pc_presence_instant", stage="confirm_reader", exc=exc)
            return False, None

    before_ok, before = await stored_stamp()
    if not before_ok:
        return False
    try:
        verdict = await _call(ask(device_id=device_id))
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="pc_presence_instant", stage="confirm_ask", exc=exc)
        return False
    if verdict == "fresh":
        # The report itself is this PC's own answer through the mesh path. Inside
        # CONFIRM_FRESH_SECONDS that is a read moments old, not a renewed guess.
        try:
            row = await _call(reader(device_id=device_id))
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="pc_presence_instant", stage="confirm_reader", exc=exc)
            return False
        age = _age_seconds(row, now=now)
        return age is not None and 0 <= age <= CONFIRM_FRESH_SECONDS
    if verdict != "asked":
        # ``backoff``: this PC was asked a moment ago and did not answer. Asking
        # again would be the storm the queue's retry window exists to stop.
        return False
    deadline = monotonic() + budget_seconds
    while monotonic() < deadline:
        await sleep(_POLL_SECONDS)
        current_ok, current = await stored_stamp()
        if not current_ok:
            return False
        if current is not None and current != before:
            return True
    return False


async def _refresh(state: Any, device_id: str, *, now: datetime) -> bool:
    """Stamp the receipt this confirmation earned, keeping the row's own source."""
    store = getattr(state, "mesh_device_presence_store", None)
    writer = getattr(store, "upsert", None)
    if not callable(writer):
        return False
    row = await _load(state, device_id)
    source = row.get("source") if isinstance(row, Mapping) else None
    if source not in ("mesh", "broker"):
        source = "mesh"
    generation = row.get("credential_generation") if isinstance(row, Mapping) else None
    if source == "mesh" or not isinstance(generation, int):
        generation = None
        if source == "broker":
            # A broker receipt without a generation is not this module's to invent.
            return False
    try:
        return bool(await _call(writer(
            device_id=device_id, connected=True, received_at=now,
            credential_generation=generation, source=source,
        )))
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="pc_presence_instant", stage="refresh", exc=exc)
        return False


async def _confirm_and_store(state: Any, device_id: str, *, now: datetime,
                             budget_seconds: float, sleep: Any, monotonic: Any) -> bool:
    if not await _confirm(state, device_id, now=now, budget_seconds=budget_seconds,
                          sleep=sleep, monotonic=monotonic):
        return False
    await _refresh(state, device_id, now=now)
    return True


async def pc_online_now(
    state: Any, device_id: Any, *, now: datetime | None = None,
    budget_seconds: float = CONFIRM_BUDGET_SECONDS,
    cache_seconds: float = CONFIRM_CACHE_SECONDS,
    sleep: Any = None, monotonic: Any = None,
) -> bool:
    """Whether a PC call may proceed, confirming a stale receipt once if it has to.

    A receipt the online judgment already accepts answers True without asking anything. A recorded
    receipt that is stale (or says disconnected) is confirmed once, now: True only when this PC
    answered inside the budget, and the receipt is stamped so the next request needs no ask. No
    receipt at all keeps today's behaviour - a call is not refused for a receipt that was never
    written - but one confirmation is still attempted so the row appears.

    Never raises. Errors are "not confirmed".
    """
    from .mesh_presence_rule import judged_by_helper, mesh_presence_connected

    if not isinstance(device_id, str) or not device_id:
        return False
    moment = now or datetime.now(timezone.utc)
    sleep = sleep or asyncio.sleep
    monotonic = monotonic or time.monotonic
    row = await _load(state, device_id)
    # #261202: a receipt written while this read was in flight is not in the
    # future. The reader judged a fresh PC offline because it compared the row
    # with a moment taken before the read; judge with the later of the two.
    read_at = datetime.now(timezone.utc)
    judged = read_at if read_at > moment else moment
    if isinstance(row, Mapping) and row.get("device_id") == device_id:
        if mesh_presence_connected(row, device_id=device_id, now=judged):
            return True
        if judged_by_helper(row):
            return False
        absent = False
    else:
        absent = True
    cache = _table(state, "pc_presence_instant_cache")
    try:
        started, answer = cache.get(device_id, (0.0, False))
    except Exception:
        started, answer = 0.0, False
    elapsed = monotonic() - started
    if 0 <= elapsed < cache_seconds:
        if answer is True:
            return True
        if not absent:
            # A PC that just did not answer is not asked again inside the cache.
            return False

    pending = _table(state, "pc_presence_instant_pending")
    task = pending.get(device_id)
    if task is None or task.done():
        task = asyncio.ensure_future(_confirm_and_store(
            state, device_id, now=judged, budget_seconds=budget_seconds,
            sleep=sleep, monotonic=monotonic,
        ))
        pending[device_id] = task
        task.add_done_callback(
            lambda done, key=device_id: pending.pop(key, None)
            if pending.get(key) is done else None)
    try:
        confirmed = bool(await asyncio.shield(task))
    except Exception:
        confirmed = False
    cache[device_id] = (monotonic(), confirmed)
    # One short entry per PC, capped so a long-lived process keeps no list of
    # PCs it once asked about. The oldest entries go first; a request for one of
    # them simply asks once more.
    if len(cache) > 64:  # tier-limit-keep: 4 a bounded per-process table, no user data
        for key in sorted(cache, key=lambda name: cache[name][0])[:-64]:  # tier-limit-keep: 4 same cap, oldest first
            cache.pop(key, None)
    if confirmed:
        return True
    return absent


__all__ = ["CONFIRM_BUDGET_SECONDS", "CONFIRM_CACHE_SECONDS", "CONFIRM_FRESH_SECONDS",
           "pc_online_now"]

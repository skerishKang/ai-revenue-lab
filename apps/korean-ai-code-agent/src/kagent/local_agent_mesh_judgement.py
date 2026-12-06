"""#9422: steadier "primary fault" judgement, opt-in and off by default.

Why this exists. On 12-04..05 the supervisor judged the primary faulty four times
and restored it three times inside ONE real incident (a mesh server that kept
running out of memory and restarting). While it crashed, the heartbeat sender
still got a beat through every other minute, so the heartbeat never looked
older than the 180 second limit for long: three consecutive "fresh enough"
passes were enough to fail back into the crash loop. The old rule could not tell
"back" from "between two crashes".

What changes with ``PADIEM_MESH_FAILOVER_STABILITY=1`` (nothing changes without it):

* Beats are tracked by arrival. A gap longer than a beat and a half is a missed
  beat, and any missed beat in the recent window makes the primary unstable.
* A fail-back needs a quiet stretch with no missed beat and no unusable
  observation. The stretch doubles, triples and quadruples with each further
  fault judged inside six hours, so a flapping primary is held longer each time.
* A route that was only staged and never applied is cancelled once the primary
  is steady again, without an epoch change and without moving any PC.
* The route is not applied while the primary looks steady (fresh beats, no
  recent misses) or while a planned restart is announced.
* A planned restart or deploy announces itself with a short-lived marker. While
  it is valid the fault window does not advance. The marker is capped, so a
  restart that never finishes is judged normally once it expires.
* When the independent monitor sees the public paths answer and only the
  heartbeat silent, the heartbeat channel is the likely culprit, so the fault
  window waits for a longer silence before it advances.

A real outage is judged exactly as before: the fault window counts unusable
observations the same way, and nothing here lengthens it except the two cases
above that are backed by an explicit announcement or by the monitor.
"""
from __future__ import annotations

import json
import math
import os
import re
import sys
import time
from contextlib import contextmanager
from typing import Any, Mapping, Optional

from .contracts import ContractError

STABILITY_ENABLED = "PADIEM_MESH_FAILOVER_STABILITY"
MAINTENANCE_PATH = "MESH_FAILOVER_MAINTENANCE_PATH"
MAINTENANCE_SCHEMA = "padiem_mesh_maintenance/v1"
MAINTENANCE_BEGIN_EVENT = "MAINTENANCE_BEGIN"
MAINTENANCE_END_EVENT = "MAINTENANCE_END"

# A beat arrives about every 68 seconds; more than this between two arrivals is a missed run.
MISSED_BEAT_SECONDS = 110  # tier-limit-keep: 2 a missed beat is the only sign of a crash loop the freshness limit cannot see
# How far back a missed beat still makes the primary unstable.
RECENT_WINDOW_SECONDS = 900  # tier-limit-keep: 2 fail-back must not follow a crash loop
# The quiet stretch required before a fail-back; multiplied by the recent fault count.
STABLE_BASE_SECONDS = 900  # tier-limit-keep: 2 fail-back must not follow a crash loop
# The quiet stretch for a route that was staged and never applied (nothing moved).
CANCEL_STABLE_SECONDS = 300  # tier-limit-keep: 2 cancelling an unapplied route must still see a steady primary
# Faults judged within this long count towards the multiplier.
FLAP_WINDOW_SECONDS = 21600  # tier-limit-keep: 2 repeated faults in one incident hold the fail-back longer
FLAP_MULTIPLIER_CAP = 4  # tier-limit-keep: 2 bounds the fail-back hold so a recovered primary is eventually used
# Arrival stamps kept in the persisted decision.
BEAT_HISTORY_COUNT = 24  # tier-limit-keep: 4 keeps the persisted decision small
# A planned-restart marker never holds the fault window longer than this.
MAINTENANCE_CAP_SECONDS = 1800  # tier-limit-keep: 1 an announcement must not hide a real fault indefinitely
# After a route is staged it waits this long, still judged faulty, before it is applied.
SWITCH_CONFIRM_SECONDS = 120  # tier-limit-keep: 2 judged is not switched: the fault must survive a second look
# A crash loop shows as at least this many missed beats in the recent window.
CRASH_LOOP_MISSES = 2  # tier-limit-keep: 2 one missed beat is a blip, repeated misses are a failing primary
# With the monitor seeing healthy public paths, the heartbeat must be silent this long to count.
SILENCE_EXTENDED_SECONDS = 600  # tier-limit-keep: 2 a silent heartbeat channel is not a failed primary


def stability_enabled(env: Mapping[str, str]) -> bool:
    raw = str(env.get(STABILITY_ENABLED, "")).strip()
    if raw not in ("", "0", "1"):
        raise ContractError(f"{STABILITY_ENABLED} must be 0 or 1")
    return raw == "1"


def _number(value: Any) -> bool:
    return type(value) in (int, float) and not isinstance(value, bool)


def beat_history(previous: Mapping[str, Any], arrival: Optional[float]) -> list[float]:
    """The recent heartbeat arrival stamps, newest last, without repeats."""
    stored = previous.get("beat_arrivals")
    history = [x for x in stored if _number(x)] if isinstance(stored, list) else []
    if _number(arrival) and (not history or arrival > history[-1]):
        history.append(float(arrival))
    return history[-BEAT_HISTORY_COUNT:]


def missed_beats(history: list[float], now: float, window: float = RECENT_WINDOW_SECONDS) -> int:
    """Gaps longer than a beat and a half inside the window, including the open one."""
    count = 0
    points = [x for x in history if x <= now]
    for earlier, later in zip(points, points[1:]):
        if later >= now - window and later - earlier > MISSED_BEAT_SECONDS:
            count += 1
    if points and now - points[-1] > MISSED_BEAT_SECONDS:
        count += 1
    return count


def last_miss_time(history: list[float], now: float) -> Optional[float]:
    """When the primary last showed a missed beat; ``now`` while a gap is still open."""
    points = [x for x in history if x <= now]
    if points and now - points[-1] > MISSED_BEAT_SECONDS:
        return now
    found = None
    for earlier, later in zip(points, points[1:]):
        if later - earlier > MISSED_BEAT_SECONDS:
            found = later
    return found


def maintenance_bounds(marker: Mapping[str, Any]) -> Optional[tuple[float, float]]:
    """Read the valid interval from a live or recorded marker."""
    begin, until = marker.get("begin"), marker.get("until")
    if (marker.get("schema") != MAINTENANCE_SCHEMA or not _number(begin)
            or not _number(until) or not -math.inf < begin < until < math.inf):
        return None
    return begin, min(until, begin + MAINTENANCE_CAP_SECONDS)


def maintenance_active(path: Optional[str], now: float) -> bool:
    """A valid announced restart: begun, unexpired and never longer than the cap."""
    if not path:
        return False
    from .local_agent_mesh_failover import read_heartbeat

    bounds = maintenance_bounds(read_heartbeat(path))
    return bounds is not None and bounds[0] <= now <= bounds[1]


def begin_maintenance(path: str, minutes: int, reason: str, *, now: Optional[float] = None,
                      operation_id: Optional[str] = None) -> dict:
    if not isinstance(path, str) or not path.strip():
        raise ContractError("the maintenance marker path is required")
    if type(minutes) is not int or not 1 <= minutes <= MAINTENANCE_CAP_SECONDS // 60:
        raise ContractError("the announced restart is longer than the allowed window")
    if reason not in ("deploy", "restart"):
        raise ContractError("the reason must be deploy or restart")
    stamp = time.time() if now is None else now
    marker = {"schema": MAINTENANCE_SCHEMA, "begin": stamp,
              "until": stamp + minutes * 60, "reason": reason}
    if operation_id is not None:
        marker["operation_id"] = operation_id
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(marker, handle, sort_keys=True)
        handle.write("\n")
    os.replace(temporary, path)
    return marker


def end_maintenance(path: str) -> None:
    if not isinstance(path, str) or not path.strip():
        raise ContractError("the maintenance marker path is required")
    try:
        os.remove(path)
    except FileNotFoundError:
        pass


@contextmanager
def _maintenance_lock(path: str):
    """Serialize CLI updates to the marker and its history."""
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    with open(path + ".lock", "a+b") as lock:
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        yield


def stability_inputs(
    *, previous: Mapping[str, Any], now: float, restored: bool,
    arrival: Optional[float], age: Optional[float], route: str,
    monitor_verdict: Optional[str], maintenance_path: Optional[str],
    ordered: bool, stale_limit: float,
) -> tuple[dict[str, bool], dict[str, Any]]:
    """The extra controller inputs for this pass and the state to persist."""
    history = beat_history(previous, arrival)
    recent = missed_beats(history, now)
    last_unstable = previous.get("last_unstable_at")
    last_unstable = float(last_unstable) if _number(last_unstable) else None
    missed_at = last_miss_time(history, now)
    for moment in (missed_at, now if not restored else None):
        if moment is not None and (last_unstable is None or moment > last_unstable):
            last_unstable = moment
    faults = previous.get("fault_history")
    faults = [x for x in faults if _number(x) and now - x <= FLAP_WINDOW_SECONDS] \
        if isinstance(faults, list) else []
    quiet_needed = STABLE_BASE_SECONDS * min(max(len(faults), 1), FLAP_MULTIPLIER_CAP)  # tier-limit-keep: 2 repeated faults hold the fail-back longer, bounded
    # A route that was staged and never applied (and never attempted) moved nothing.
    unapplied = bool(
        ordered and previous.get("handoff_pending") is True
        and previous.get("handoff_route_acked") is not True
        and previous.get("handoff_delivery_attempted") is not True
        and previous.get("active_target") is None
    )
    if unapplied:
        quiet_needed = CANCEL_STABLE_SECONDS
    maintenance = maintenance_active(maintenance_path, now)
    heartbeat_only = monitor_verdict == "heartbeat_silent"
    silence_hold = bool(
        heartbeat_only and age is not None and age <= SILENCE_EXTENDED_SECONDS
        and age > stale_limit
    )
    delivery_ok = (not maintenance) and ((not restored) or recent >= CRASH_LOOP_MISSES)
    inputs = {
        "restore_hold": (route == "oracle" and last_unstable is not None
                         and (now - last_unstable) < quiet_needed),
        "fault_hold": maintenance or silence_hold,
        "cancel_unapplied": unapplied,
    }
    state = {
        "stability": True,
        "beat_arrivals": history,
        "last_unstable_at": last_unstable,
        "fault_history": faults,
        "maintenance_hold": maintenance,
        "silence_hold": silence_hold,
        "delivery_ok": delivery_ok,
        "quiet_needed_seconds": quiet_needed,
    }
    return inputs, state


def delivery_confirmed(state: Mapping[str, Any], now: float) -> bool:
    """Apply a staged route only after a second look: still faulty, no announced restart.

    "Still faulty" means the heartbeat is silent now or the recent window shows a
    crash loop. The route also waits ``SWITCH_CONFIRM_SECONDS`` after it was staged.
    """
    if state.get("stability") is not True or state.get("route_target") != "oracle":
        # Only a move to the standby needs a second look; a move back is the recovery.
        return True
    staged = state.get("handoff_staged_at")
    if not _number(staged) or now - staged < SWITCH_CONFIRM_SECONDS:
        return False
    return state.get("delivery_ok") is True


def main(argv: Optional[list[str]] = None, environ: Optional[Mapping[str, str]] = None) -> int:
    """begin MINUTES deploy|restart, end, status; run on the host that runs the supervisor."""
    args = list(sys.argv[1:] if argv is None else argv)
    env = os.environ if environ is None else environ
    path = str(env.get(MAINTENANCE_PATH, "")).strip()
    events_path = str(env.get("MESH_FAILOVER_EVENTS_PATH", "")).strip()
    operation_id = None
    try:
        if "--operation-id" in args:
            flag = args.index("--operation-id")
            (operation_id,) = args[flag + 1:]
            args = args[:flag]
            if not re.fullmatch(r"[A-Za-z0-9_-]+", operation_id) or not events_path:
                raise ContractError("a valid operation ID and events log are required")
        if args == ["status"] and operation_id is None:
            result = {"active": maintenance_active(path, time.time())}
        else:
            if not path:
                raise ContractError("the maintenance marker path is required")
            from .local_agent_mesh_failover import events_file_notifier, read_heartbeat

            notify = events_file_notifier(events_path) if events_path else None
            with _maintenance_lock(path):
                previous = read_heartbeat(path)
                stamp = time.time()
                if len(args) == 3 and args[0] == "begin":
                    minutes = MAINTENANCE_CAP_SECONDS // 60 if args[1] == "max" else int(args[1])
                    if operation_id is not None and previous.get("operation_id") == operation_id:
                        result = previous
                    else:
                        if maintenance_active(path, stamp):
                            raise ContractError("maintenance already active")
                        result = begin_maintenance(path, minutes, args[2], now=stamp,
                                                   operation_id=operation_id)
                        if notify is not None:
                            try:
                                notify(MAINTENANCE_BEGIN_EVENT, json.dumps(result))
                            except OSError:
                                end_maintenance(path)
                                raise
                elif args == ["end"]:
                    if operation_id is None or previous.get("operation_id") == operation_id:
                        end_maintenance(path)
                        if notify is not None and maintenance_bounds(previous) is not None:
                            notify(MAINTENANCE_END_EVENT, json.dumps({
                                "begin": previous["begin"], "ended_at": stamp,
                            }))
                    result = {"ended": True}
                else:
                    raise ContractError("usage: begin MINUTES|max deploy|restart | end | status")
    except (ContractError, ValueError, OSError, OverflowError):
        print("maintenance command failed", file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


__all__ = [
    "begin_maintenance", "delivery_confirmed", "end_maintenance", "main",
    "maintenance_active", "missed_beats", "stability_enabled", "stability_inputs",
]


if __name__ == "__main__":
    raise SystemExit(main())

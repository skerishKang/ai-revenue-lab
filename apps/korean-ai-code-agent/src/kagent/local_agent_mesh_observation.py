"""Read-only #9422 report from decision snapshots, supervisor logs and reviewed incidents."""
from __future__ import annotations

import argparse
import bisect
import json
import math
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .local_agent_mesh_failover import (
    DEFAULT_HEARTBEAT_STALE_SECONDS,
    EVENT_COM2_FAULT,
    EVENT_COM2_RESTORED,
)
from .local_agent_mesh_judgement import (
    MAINTENANCE_BEGIN_EVENT,
    MAINTENANCE_END_EVENT,
    maintenance_bounds,
)

RUN = re.compile(
    r"^MESH_FAILOVER_DECISION active=\S+ epoch=\d+ changed=\S+ events=(\S+) "
    r"ts=(\S+) stability=([01]) maintenance=([01]) reason="
)
EVENT_HEADER = re.compile(r"^=== (\S+) ([A-Z0-9_]+) ===$")
OBSERVATION_PERIOD = timedelta(weeks=1)
LOOKBACK_PERIOD = OBSERVATION_PERIOD * 2
RESTARTS_REQUIRED = 3


@dataclass(frozen=True)
class Observation:
    ts: float
    stable: bool
    held: bool
    faults: int
    restores: int


@dataclass(frozen=True)
class Maintenance:
    start: float
    expires: float
    ended: float | None

    def contains(self, ts: float) -> bool:
        return self.start <= ts <= self.expires and (self.ended is None or ts < self.ended)


def _timestamp(value) -> float:
    if type(value) not in (float, int) or not math.isfinite(value):
        raise ValueError("invalid timestamp")
    return float(value)


def _parse_date(value: str) -> float:
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        raise ValueError("a time zone is required")
    return stamp.timestamp()


def _utc(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, UTC)


def _read_observations(decision: Path, runs: list[Path]) -> list[Observation]:
    def make(ts, stable, held, events):
        if not isinstance(events, list):
            raise ValueError("invalid events")
        return Observation(_timestamp(ts), stable, held, events.count(EVENT_COM2_FAULT),
                           events.count(EVENT_COM2_RESTORED))

    observed = {}

    def keep(tick):
        if observed.setdefault(tick.ts, tick) != tick:
            raise ValueError("conflicting observations")

    for path in runs:
        with path.open(encoding="utf-8") as handle:
            for line in handle:
                match = RUN.match(line)
                if match:
                    events, ts, stable, held = match.groups()
                    keep(make(float(ts), stable == "1", held == "1", events.split(",")))
                elif line.startswith("MESH_FAILOVER_DECISION ") and " ts=" in line.partition(" reason=")[0]:
                    raise ValueError("invalid observation line")
    state = json.loads(decision.read_text(encoding="utf-8"))
    if state["schema"] != "padiem_mesh_failover/v1":
        raise ValueError("invalid decision snapshot")
    keep(make(state["ts"], state.get("stability") is True,
              state.get("maintenance_hold") is True, state["events"]))
    return sorted(observed.values(), key=lambda tick: tick.ts)


def _read_events(logs: list[Path]) -> tuple[list[Maintenance], set[tuple[float, str]]]:
    starts, ends = {}, {}
    transitions = set()
    for path in logs:
        with path.open(encoding="utf-8") as handle:
            for line in handle:
                match = EVENT_HEADER.fullmatch(line.rstrip("\n"))
                if not match:
                    continue
                ts, event = match.groups()
                if event in (EVENT_COM2_FAULT, EVENT_COM2_RESTORED):
                    transitions.add((_parse_date(ts + "Z"), event))
                elif event == MAINTENANCE_BEGIN_EVENT:
                    record = json.loads(next(handle, ""))
                    bounds = maintenance_bounds(record)
                    if bounds is None:
                        raise ValueError("invalid maintenance start")
                    start, expires = bounds
                    if starts.setdefault(start, expires) != expires:
                        raise ValueError("invalid maintenance start")
                elif event == MAINTENANCE_END_EVENT:
                    record = json.loads(next(handle, ""))
                    start = _timestamp(record["begin"])
                    ended = _timestamp(record["ended_at"])
                    if ended < start or ends.setdefault(start, ended) != ended:
                        raise ValueError("invalid maintenance end")
    return (
        [Maintenance(start, expires, ends.get(start)) for start, expires in sorted(starts.items())],
        transitions,
    )


def _read_incidents(path: Path) -> tuple[float, float, list[tuple[float, float | None]]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    reviewed_from = _parse_date(data["reviewed_from"])
    reviewed_until = _parse_date(data["reviewed_until"])
    if reviewed_until <= reviewed_from:
        raise ValueError("invalid review period")
    incidents = sorted((
        (_parse_date(row["start"]), None if row["end"] is None else _parse_date(row["end"]))
        for row in data["incidents"]
    ), key=lambda interval: interval[0])
    previous_end = float("-inf")
    for start, end in incidents:
        if start < previous_end or (end is not None and end <= start):
            raise ValueError("overlapping or invalid incidents")
        previous_end = float("inf") if end is None else end
    return reviewed_from, reviewed_until, incidents


def _covers(ticks: list[Observation], start: float, end: float, *, stable: bool = False) -> bool:
    # Reuse the decision freshness threshold for gaps and report boundaries.
    freshness = DEFAULT_HEARTBEAT_STALE_SECONDS
    times = [tick.ts for tick in ticks]
    left = bisect.bisect_right(times, start)
    right = bisect.bisect_right(times, end)
    recent = ticks[max(0, left - 1):right]
    return bool(
        recent and recent[0].ts <= start and end - recent[-1].ts <= freshness
        and all(b.ts - a.ts <= freshness for a, b in zip(recent, recent[1:]))
        and (not stable or all(tick.stable for tick in recent))
    )


def _verdict(failed: bool, observed: bool) -> str:
    if failed:
        return "fail"
    return "pass" if observed else "pending"


def report(decision: Path, runs: list[Path], events: list[Path],
           incidents_path: Path, as_of: float) -> dict:
    ticks = _read_observations(decision, runs)
    markers, transitions = _read_events(events)
    # The old event file has second-resolution timestamps. Before the first
    # dated pass it supplies counts, but cannot prove uninterrupted polling.
    history = [
        Observation(ts, False, False, int(event == EVENT_COM2_FAULT), int(event == EVENT_COM2_RESTORED))
        for ts, event in transitions if ts < math.floor(ticks[0].ts)
    ]
    reviewed_from, reviewed_until, intervals = _read_incidents(incidents_path)
    end = _utc(as_of)
    start = (end - LOOKBACK_PERIOD).timestamp()
    observation_start = (end - OBSERVATION_PERIOD).timestamp()
    decisions = history + ticks
    faults = [tick.ts for tick in decisions if tick.ts < as_of for _ in range(tick.faults)]

    incidents = []
    for began, ended in intervals:
        if began >= as_of or (ended is not None and ended <= start):
            continue
        judgement_count = sum(began <= ts and (ended is None or ts < ended) for ts in faults)
        incidents.append((began, ended, judgement_count))

    rows = {}
    day = _utc(start).replace(hour=0, minute=0, second=0, microsecond=0)
    while day < end:
        label = day.date().isoformat()
        rows[label] = {"day": label, "incidents": 0, "judgements": 0, "returns": 0,
                       "planned_restarts": 0, "judgements_during_maintenance": 0}
        day += timedelta(days=1)

    for marker in markers:
        if start <= marker.start < as_of:
            rows[_utc(marker.start).date().isoformat()]["planned_restarts"] += 1
    for began, _, _ in incidents:
        if began >= start:
            rows[_utc(began).date().isoformat()]["incidents"] += 1
    for tick in decisions:
        if start <= tick.ts < as_of:
            row = rows[_utc(tick.ts).date().isoformat()]
            row["judgements"] += tick.faults
            row["returns"] += tick.restores
            if tick.faults and (tick.held or any(marker.contains(tick.ts) for marker in markers)):
                row["judgements_during_maintenance"] += tick.faults

    recent = [incident for incident in incidents
              if incident[1] is None or incident[1] > observation_start]
    stable_week = _covers(ticks, observation_start, as_of, stable=True)
    reviewed_week = reviewed_from <= observation_start and reviewed_until >= as_of
    reviewed_fortnight = reviewed_from <= start and reviewed_until >= as_of
    duplicate = any(count > 1 for _, _, count in recent)
    unclassified = [
        ts for ts in faults if start <= ts and reviewed_from <= ts < reviewed_until
        and not any(begin <= ts and (finish is None or ts < finish) for begin, finish, _ in incidents)
    ]
    week_complete = stable_week and reviewed_week and all(
        began >= observation_start and ended is not None and ended <= as_of
        for began, ended, _ in recent
    )
    fortnight_complete = _covers(ticks, start, as_of) and reviewed_fortnight and all(
        began >= start and ended is not None and ended <= as_of
        for began, ended, _ in incidents
    )

    fault_during_maintenance = any(
        tick.faults and (tick.held or any(marker.contains(tick.ts) for marker in markers))
        for tick in decisions if observation_start <= tick.ts < as_of
    )
    clean_restarts = sum(
        marker.start >= observation_start and marker.ended is not None
        and marker.ended <= min(marker.expires, as_of)
        and not any(marker.contains(ts) for ts in faults)
        and any(tick.stable and tick.held and marker.contains(tick.ts) for tick in ticks)
        for marker in markers
    )
    total_incidents = sum(row["incidents"] for row in rows.values())
    total_faults = sum(row["judgements"] for row in rows.values())
    return {
        "as_of_utc": end.isoformat(),
        "days": list(rows.values()),
        "incident_details": [{
            "start_utc": _utc(began).isoformat(),
            "end_utc": _utc(ended).isoformat() if ended is not None else None,
            "judgements": count,
            "one_judgement": False if count > 1 else (
                count == 1 if ended is not None and ended <= as_of and _covers(ticks, began, ended)
                else None
            ),
        } for began, ended, count in incidents],
        "unclassified_judgements_14_days": len(unclassified),
        "judgements_14_days": total_faults,
        "incidents_14_days": total_incidents,
        "observed_clean_restarts_7_days": clean_restarts,
        "stop_after_second_judgement": duplicate,
        "criteria": {
            "one_judgement_per_incident_7_days": _verdict(
                duplicate or any(ts >= observation_start for ts in unclassified)
                or (week_complete and any(count != 1 for _, _, count in recent)),
                week_complete,
            ),
            "three_clean_restarts_7_days": _verdict(
                fault_during_maintenance, stable_week and clean_restarts >= RESTARTS_REQUIRED,
            ),
            "judgements_equal_incidents_14_days": _verdict(
                fortnight_complete and total_faults != total_incidents, fortnight_complete,
            ),
        },
    }


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        super().error("invalid report arguments")


def main(argv: list[str] | None = None) -> int:
    parser = _Parser(description=__doc__)
    parser.add_argument("--decision", type=Path, required=True)
    parser.add_argument("--runs", type=Path, action="append", required=True)
    parser.add_argument("--events", type=Path, action="append", required=True)
    parser.add_argument("--incidents", type=Path, required=True)
    parser.add_argument("--as-of", help="ISO 8601 time with a time zone; defaults to now")
    args = parser.parse_args(argv)
    try:
        as_of = _parse_date(args.as_of) if args.as_of else datetime.now(UTC).timestamp()
        result = report(args.decision, args.runs, args.events, args.incidents, as_of)
    except (OSError, ValueError, OverflowError, TypeError, KeyError, AttributeError):
        print(json.dumps({"error": "invalid_or_unreadable_input"}))
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

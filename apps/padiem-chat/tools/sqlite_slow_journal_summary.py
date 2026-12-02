#!/usr/bin/env python3
"""Where slow Chat SQLite statements spent their time, from the Chat journal.

Read-only: journal text comes in on stdin (or from files named on the command
line) and one report goes out on stdout. Nothing is fetched, written or run.

    journalctl -u <chat-unit> -o short-iso --no-pager \
        --since "2026-12-02 10:30:00 UTC" --until "2026-12-02 22:30:00 UTC" \
        --grep "sqlite_slow_execute|wal_checkpoint" \
        | python apps/padiem-chat/tools/sqlite_slow_journal_summary.py --window 04:00-05:00

Two line kinds are read (app/d1_sqlite.py, app/sqlite_write_phases.py and
app/local_cpython.py print them):

    sqlite_slow_execute request_id=<id> operation=<label> duration_ms=<n> [...]
    [local] wal_checkpoint busy=<n> log=<n> checkpointed=<n> duration_ms=<n>
    [local] wal_checkpoint_background reason=<r> busy=<n> log=<n> checkpointed=<n>
        primed=<0|1> checkpoint_ms=<n> prime_ms=<n>

A slow statement is one of three kinds:

* write: a transaction on the writer connection. Its time splits into "wait"
  (its turn inside the same process), "lock" (another process held the
  database write lock), "statement" and "commit". A commit marked
  checkpoint=1 ran the automatic checkpoint inside the request. A commit
  without the mark that is the first slow write after a checkpoint that left
  the next WAL to a request (an idle checkpoint line, a checkpoint=1 commit, or
  a background checkpoint with primed=0) is counted apart
  ("commit_after_checkpoint"): that commit most likely started a new WAL
  file. Writes under 50 ms are not in the journal, so this is an estimate.
* writer: another statement on the writer connection (no phases).
* read: a pooled read connection (query_ms / reader_setup_ms).

Times in the report are milliseconds. Hours and --window clock ranges are
local time at --utc-offset (default +09:00). Operation labels are counted only when they look like <verb>_<table>
or batch; anything else is summed under "other". The report holds labels,
times and counts - never request ids or journal text.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime, time, timedelta, timezone
import json
import re
import sys
from typing import Iterable, Iterator

SCHEMA = "sqlite-slow-journal-summary-v1"
DEFAULT_UTC_OFFSET = timedelta(hours=9)
#: Where a slow write's time went, in report order.
COMPONENTS = (
    "wait", "lock", "statement", "commit_checkpoint", "commit_after_checkpoint",
    "commit_other", "rest",
)
_STAMP = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:[+-]\d{2}:?\d{2}|Z))\s")
_FIELD = re.compile(r"\b([a-z_]{2,24})=(\S{1,96})")
_LABEL = re.compile(r"(?:batch|other|(?:select|insert|update|delete|replace)(?:_[a-z][a-z0-9_]{0,63})?)")
_SLOW = "sqlite_slow_execute "
_CHECKPOINT = "[local] wal_checkpoint "
_BACKGROUND = "[local] wal_checkpoint_background "


def _number(value: str | None) -> int:
    return int(value) if value is not None and value.isdigit() else 0


def _stamp(line: str) -> datetime | None:
    match = _STAMP.match(line)
    if match is None:
        return None
    text = match.group(1).replace("Z", "+00:00")
    text = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", text)
    try:
        value = datetime.fromisoformat(text)
    except ValueError:
        return None
    return value if value.tzinfo is not None else None


def parse(lines: Iterable[str]) -> Iterator[dict]:
    """One event per slow statement or idle checkpoint line, in input order."""

    for line in lines:
        if _SLOW in line:
            kind = "slow"
            body = line.split(_SLOW, 1)[1]
        elif _BACKGROUND in line:
            kind = "background"
            body = line.split(_BACKGROUND, 1)[1]
        elif _CHECKPOINT in line:
            kind = "checkpoint"
            body = line.split(_CHECKPOINT, 1)[1]
        else:
            continue
        fields = dict(_FIELD.findall(body))
        event = {"kind": kind, "at": _stamp(line)}
        if kind == "checkpoint":
            event.update(duration=_number(fields.get("duration_ms")),
                         busy=fields.get("busy") == "1")
            yield event
            continue
        if kind == "background":
            log, copied = fields.get("log", ""), fields.get("checkpointed", "")
            event.update(duration=_number(fields.get("checkpoint_ms")),
                         prime=_number(fields.get("prime_ms")),
                         busy=fields.get("busy") == "1", primed=fields.get("primed") == "1",
                         complete=log.isdigit() and log != "0" and log == copied)
            yield event
            continue
        label = fields.get("operation", "")
        event["operation"] = label if _LABEL.fullmatch(label) else "other"
        event["duration"] = _number(fields.get("duration_ms"))
        event["wait"] = _number(fields.get("wait_ms"))
        if "query_ms" in fields or "reader_setup_ms" in fields:
            event["type"] = "read"
        elif "lock_ms" in fields:
            event["type"] = "write"
            for key in ("lock", "statement", "commit"):
                event[key] = _number(fields.get(key + "_ms"))
            event["checkpoint"] = fields.get("checkpoint") == "1"
        else:
            event["type"] = "writer"
        yield event


def _components(event: dict, after_idle: bool) -> dict[str, int]:
    parts = dict.fromkeys(COMPONENTS, 0)
    parts["wait"] = event["wait"]
    if event["type"] != "write":
        parts["rest"] = event["duration"]
        return parts
    parts["lock"] = event["lock"]
    parts["statement"] = event["statement"]
    if event["checkpoint"]:
        parts["commit_checkpoint"] = event["commit"]
    elif after_idle:
        parts["commit_after_checkpoint"] = event["commit"]
    else:
        parts["commit_other"] = event["commit"]
    parts["rest"] = max(0, event["duration"] - event["lock"] - event["statement"] - event["commit"])
    return parts


def _window_name(window: tuple[time, time]) -> str:
    return window[0].strftime("%H:%M") + "-" + window[1].strftime("%H:%M")


def _in_windows(local: datetime | None, windows: list[tuple[time, time]]) -> list[str]:
    if local is None:
        return []
    clock = local.time()
    names = []
    for start, end in windows:
        inside = start <= clock < end if start <= end else (clock >= start or clock < end)
        if inside:
            names.append(_window_name((start, end)))
    return names


def _percentile(values: list[int], share: float) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    # share is at most 1, so the index stays inside the list.
    return ordered[int(round(share * (len(ordered) - 1)))]


def summarize(lines: Iterable[str], *, utc_offset: timedelta = DEFAULT_UTC_OFFSET,
              windows: list[tuple[time, time]] | None = None) -> dict:
    zone = timezone(utc_offset)
    windows = windows or []
    totals = defaultdict(lambda: dict.fromkeys(COMPONENTS, 0))
    counts = defaultdict(lambda: defaultdict(int))
    durations = defaultdict(list)
    hours = defaultdict(lambda: {"writes": 0, "reads": 0, "checkpoints": 0,
                                 "checkpoint_time": 0, **dict.fromkeys(COMPONENTS, 0)})
    operations = defaultdict(lambda: {"count": 0, "checkpoint": 0, "durations": []})
    checkpoints = {"count": 0, "busy": 0, "total": 0, "largest": 0}
    background = {"count": 0, "busy": 0, "complete": 0, "primed": 0, "total": 0,
                  "largest": 0, "prime_total": 0, "prime_largest": 0}
    first = last = None
    idle_since_write = False
    for event in parse(lines):
        local = event["at"].astimezone(zone) if event["at"] is not None else None
        if local is not None:
            first = local if first is None or local < first else first
            last = local if last is None or local > last else last
        hour = local.strftime("%Y-%m-%d %H") if local is not None else "undated"
        scopes = ["all"] + _in_windows(local, windows)
        if event["kind"] == "background":
            # Only a complete copy that did not start the next WAL itself
            # leaves the WAL start to the next request commit.
            if event["complete"] and not event["primed"]:
                idle_since_write = True
            background["count"] += 1
            background["busy"] += int(event["busy"])
            background["complete"] += int(event["complete"])
            background["primed"] += int(event["primed"])
            background["total"] += event["duration"]
            background["largest"] = max(background["largest"], event["duration"])
            background["prime_total"] += event["prime"]
            background["prime_largest"] = max(background["prime_largest"], event["prime"])
            hours[hour]["checkpoints"] += 1
            hours[hour]["checkpoint_time"] += event["duration"] + event["prime"]
            continue
        if event["kind"] == "checkpoint":
            idle_since_write = True
            checkpoints["count"] += 1
            checkpoints["busy"] += int(event["busy"])
            checkpoints["total"] += event["duration"]
            checkpoints["largest"] = max(checkpoints["largest"], event["duration"])
            hours[hour]["checkpoints"] += 1
            hours[hour]["checkpoint_time"] += event["duration"]
            continue
        if event["type"] == "read":
            hours[hour]["reads"] += 1
            for scope in scopes:
                counts[scope]["read"] += 1
                counts[scope]["read_time"] += event["duration"] + event["wait"]
            continue
        after_idle = event["type"] == "write" and idle_since_write and not event["checkpoint"]
        if event["type"] == "write":
            # A commit that checkpointed leaves the next WAL start to the next commit.
            idle_since_write = event["checkpoint"]
        parts = _components(event, after_idle)
        spent = sum(parts.values())
        hours[hour]["writes"] += 1
        for name, value in parts.items():
            hours[hour][name] += value
        for scope in scopes:
            counts[scope]["write"] += 1
            counts[scope]["checkpoint_commits"] += int(event.get("checkpoint", False))
            counts[scope]["after_idle_commits"] += int(after_idle)
            durations[scope].append(spent)
            for name, value in parts.items():
                totals[scope][name] += value
        operation = operations[event["operation"]]
        operation["count"] += 1
        operation["checkpoint"] += int(event.get("checkpoint", False))
        operation["durations"].append(spent)

    def scope_report(scope: str) -> dict:
        spent = sum(totals[scope].values())
        return {
            "writes": counts[scope]["write"],
            "write_time": spent,
            "p50": _percentile(durations[scope], 0.5),
            "p95": _percentile(durations[scope], 0.95),
            "largest": max(durations[scope], default=0),
            "checkpoint_commits": counts[scope]["checkpoint_commits"],
            "after_idle_commits": counts[scope]["after_idle_commits"],
            "reads": counts[scope]["read"],
            "read_time": counts[scope]["read_time"],
            "components": dict(totals[scope]),
            "components_share": {name: (round(100 * value / spent, 1) if spent else 0.0)
                                 for name, value in totals[scope].items()},
        }

    return {
        "schema": SCHEMA,
        "from": first.isoformat() if first else None,
        "to": last.isoformat() if last else None,
        "all": scope_report("all"),
        "windows": {_window_name(window): scope_report(_window_name(window)) for window in windows},
        "hours": {key: dict(value) for key, value in sorted(hours.items())},
        "operations": {
            name: {"count": row["count"], "total": sum(row["durations"]),
                   "p50": _percentile(row["durations"], 0.5),
                   "p95": _percentile(row["durations"], 0.95),
                   "largest": max(row["durations"], default=0),
                   "checkpoint_commits": row["checkpoint"]}
            for name, row in sorted(operations.items(), key=lambda item: -sum(item[1]["durations"]))
        },
        "idle_checkpoints": checkpoints,
        "background_checkpoints": background,
    }


def render(report: dict) -> str:
    out = [f"# SQLite slow statements {report['from']} .. {report['to']}", ""]

    def cause_table(title: str, scope: dict) -> None:
        out.append(f"## {title}: {scope['writes']} slow writes, {scope['write_time']} ms "
                   f"(p50 {scope['p50']}, p95 {scope['p95']}, max {scope['largest']}); "
                   f"checkpoint=1 commits {scope['checkpoint_commits']}, "
                   f"first commits after a checkpoint {scope['after_idle_commits']}; "
                   f"slow reads {scope['reads']} ({scope['read_time']} ms)")
        out.append("| cause | ms | share % |")
        out.append("|---|---:|---:|")
        for name in COMPONENTS:
            out.append(f"| {name} | {scope['components'][name]} | {scope['components_share'][name]} |")
        out.append("")

    cause_table("all", report["all"])
    for name, scope in report["windows"].items():
        cause_table("window " + name, scope)
    out.append("## by hour")
    out.append("| hour | writes | " + " | ".join(COMPONENTS) + " | reads | checkpoints | checkpoint ms |")
    out.append("|---|---:|" + "---:|" * len(COMPONENTS) + "---:|---:|---:|")
    for hour, row in report["hours"].items():
        out.append(f"| {hour} | {row['writes']} | " + " | ".join(str(row[name]) for name in COMPONENTS)
                   + f" | {row['reads']} | {row['checkpoints']} | {row['checkpoint_time']} |")
    out.append("")
    out.append("## by operation")
    out.append("| operation | count | total ms | p50 | p95 | max | checkpoint=1 |")
    out.append("|---|---:|---:|---:|---:|---:|---:|")
    for name, row in report["operations"].items():
        out.append(f"| {name} | {row['count']} | {row['total']} | {row['p50']} | "
                   f"{row['p95']} | {row['largest']} | {row['checkpoint_commits']} |")
    idle = report["idle_checkpoints"]
    out.append("")
    out.append(f"idle checkpoints: {idle['count']} (busy {idle['busy']}), "
               f"{idle['total']} ms total, max {idle['largest']} ms")
    back = report["background_checkpoints"]
    out.append(f"background checkpoints: {back['count']} (busy {back['busy']}, complete "
               f"{back['complete']}, next WAL started {back['primed']}), {back['total']} ms "
               f"total, max {back['largest']} ms; WAL starts {back['prime_total']} ms total, "
               f"max {back['prime_largest']} ms")
    return "\n".join(out) + "\n"


def _offset(text: str) -> timedelta:
    match = re.fullmatch(r"([+-])(\d{2}):?(\d{2})", text)
    if match is None:
        raise argparse.ArgumentTypeError("use +HH:MM")
    sign = -1 if match.group(1) == "-" else 1
    return sign * timedelta(hours=int(match.group(2)), minutes=int(match.group(3)))


def _window(text: str) -> tuple[time, time]:
    match = re.fullmatch(r"(\d{2}):(\d{2})-(\d{2}):(\d{2})", text)
    if match is None:
        raise argparse.ArgumentTypeError("use HH:MM-HH:MM")
    hour1, minute1, hour2, minute2 = (int(part) for part in match.groups())
    return time(hour1, minute1), time(hour2, minute2)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("files", nargs="*", help="journal text files (default: stdin)")
    parser.add_argument("--utc-offset", type=_offset, default=DEFAULT_UTC_OFFSET)
    parser.add_argument("--window", type=_window, action="append", default=[],
                        help="local clock range HH:MM-HH:MM reported apart (repeatable)")
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    options = parser.parse_args(argv)

    def lines() -> Iterator[str]:
        if not options.files:
            yield from sys.stdin
            return
        for name in options.files:
            with open(name, encoding="utf-8", errors="replace") as handle:
                yield from handle

    report = summarize(lines(), utc_offset=options.utc_offset, windows=options.window)
    text = json.dumps(report, ensure_ascii=False, indent=2) + "\n" if options.json else render(report)
    sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

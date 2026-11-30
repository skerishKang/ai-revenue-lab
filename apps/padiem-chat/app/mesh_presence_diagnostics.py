"""Presence reason tokens for the device_offline investigation.

Diagnostics only. Nothing in this module decides anything: the execution gate,
the device display and the poll keep their decisions exactly as they were. Every
value written here is a closed word or a count. A line never carries a device id
(only the six-character id the refusal lines already carry), an account
reference, a credential, a token, a secret or a path.

Lines go out at WARNING: the COM2 journal shows warnings from this package but
not its INFO lines (the queue journal holds device_unmapped warnings and no
generation_unresolved INFO lines for the same window), so an INFO line would
be written and never seen.
"""
from __future__ import annotations

import logging
import time
from collections import Counter
from datetime import datetime, timezone
from typing import Any, Callable, Mapping, Sequence

LOG = logging.getLogger("padiem_chat.diagnostics")
LOAD_OK = "ok"
LOAD_FAILED = "failed"
LOAD_NO_STORE = "no_store"
_SOURCES = ("mesh", "broker")
_ID_CHARS = 6


def short_id(device_id: str) -> str:
    """The six characters the refusal lines already show; same rule as device_id6."""
    if not isinstance(device_id, str) or not device_id:
        return ""
    tail = device_id.rsplit("/", 1)[-1].rsplit("@", 1)[-1]
    cleaned = "".join(ch for ch in tail if ch.isalnum() or ch in "-_.")
    return cleaned[-_ID_CHARS:] if cleaned else ""


def _instant(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _age_bucket(row: Mapping[str, Any], now: datetime) -> str:
    observed = _instant(row.get("received_at", row.get("observed_at")))
    if observed is None:
        return "unparsed"
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    age = (now - observed).total_seconds()
    if age < 0:
        return "future"
    # Buckets are fractions of the freshness limit the gate itself uses. The
    # import stays local: the PC layer is not part of the poll's import graph.
    from .claw_local_access_source import MESH_PRESENCE_MAX_AGE_SECONDS

    limit = MESH_PRESENCE_MAX_AGE_SECONDS
    if age <= limit / 3:
        return "within_third"
    if age <= limit * 2 / 3:
        return "within_two_thirds"
    if age <= limit:
        return "within_limit"
    return "over_limit"


def presence_facts(row: Any, *, load: str, device_id: str, now: datetime) -> dict[str, str]:
    """Closed-vocabulary facts about one receipt as it was read; never a value."""
    if load != LOAD_OK:
        return {"row": load, "key": "na", "age": "na", "source": "na",
                "connected": "na", "generation": "na"}
    if row is None:
        return {"row": "missing", "key": "na", "age": "na", "source": "na",
                "connected": "na", "generation": "na"}
    if not isinstance(row, Mapping):
        return {"row": "unreadable", "key": "na", "age": "na", "source": "na",
                "connected": "na", "generation": "na"}
    source = row.get("source")
    return {
        "row": "present",
        "key": "match" if row.get("device_id") == device_id else "miss",
        "age": _age_bucket(row, now),
        "source": source if source in _SOURCES else "other",
        "connected": "yes" if row.get("connected") is True else "no",
        "generation": "none" if row.get("credential_generation") is None else "set",
    }


def _words(facts: Mapping[str, str]) -> str:
    return " ".join(f"{key}={value}" for key, value in facts.items())


def _verdict(value: bool | None) -> str:
    if value is None:
        return "unknown"
    return "online" if value else "offline"


def gate_verdict(row: Any, *, device_id: str, now: datetime) -> bool | None:
    """The execution rule's answer as the gate reaches it (None when it never asks)."""
    if not isinstance(row, Mapping) or row.get("device_id") != device_id:
        return None
    from .claw_local_access_source import mesh_presence_online

    return mesh_presence_online(row, device_id=device_id, now=now)


def log_gate_offline(*, device_id: str, load: str, row: Any, now: datetime,
                     online: bool | None, auto_switched: bool) -> None:
    """The execution gate is about to refuse: say which fact made the call."""
    LOG.warning(
        "pc_gate_presence verdict=%s auto_switched=%s id6=%s %s",
        _verdict(online), "yes" if auto_switched else "no", short_id(device_id),
        _words(presence_facts(row, load=load, device_id=device_id, now=now)),
    )


def log_display_judgement(*, device_id: str, load: str, row: Any, now: datetime,
                          display: bool) -> None:
    """One line per PC in pc_devices: what the display said and what the gate would say."""
    gate = gate_verdict(row, device_id=device_id, now=now) if load == LOAD_OK else None
    LOG.warning(
        "pc_devices_presence display=%s gate=%s id6=%s %s",
        _verdict(display), _verdict(gate), short_id(device_id),
        _words(presence_facts(row, load=load, device_id=device_id, now=now)),
    )


def _counts(counter: Counter) -> str:
    if not counter:
        return "none"
    return ",".join(f"{key}:{counter[key]}" for key in sorted(counter))


class BeatTrace:
    """One summary line per minute for the presence beat carried by every poll.

    A poll arrives about twice a second, so one line per poll would bury the
    signal. Each minute's line counts what happened: polls received, beats
    (absent, recorded, error), what became of each presence entry (written,
    unmapped, write_failed, no_store), refusal codes, and the slowest beat and
    poll in milliseconds.
    """

    def __init__(self, clock: Callable[[], float] | None = None) -> None:
        self._clock = time.time if clock is None else clock
        self._minute: str | None = None
        self._reset()

    def _reset(self) -> None:
        self._polls = 0
        self._beat_states: Counter = Counter()
        self._outcomes: Counter = Counter()
        self._refused: Counter = Counter()
        self._beat_peak_latency = 0
        self._poll_peak_latency = 0

    def _roll(self) -> None:
        minute = datetime.fromtimestamp(self._clock(), timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
        if self._minute is not None and minute != self._minute:
            self.flush()
        self._minute = minute

    def poll_done(self, poll_ms: float) -> None:
        self._roll()
        self._polls += 1
        self._poll_peak_latency = max(self._poll_peak_latency, int(poll_ms))

    def beat(self, state: str, outcomes: Sequence[str], beat_ms: float) -> None:
        self._roll()
        self._beat_states[state] += 1
        self._outcomes.update(outcomes)
        self._beat_peak_latency = max(self._beat_peak_latency, int(beat_ms))

    def refused(self, code: str) -> None:
        self._roll()
        self._refused[code] += 1

    def flush(self) -> None:
        if self._minute is None or not (self._polls or self._beat_states or self._refused):
            return
        LOG.warning(
            "oracle_mesh_beat_minute minute=%s polls=%d absent=%d recorded=%d error=%d "
            "outcomes=%s refused=%s beat_ms_max=%d poll_ms_max=%d",
            self._minute, self._polls, self._beat_states["absent"],
            self._beat_states["recorded"], self._beat_states["error"],
            _counts(self._outcomes), _counts(self._refused),
            self._beat_peak_latency, self._poll_peak_latency,
        )
        self._reset()

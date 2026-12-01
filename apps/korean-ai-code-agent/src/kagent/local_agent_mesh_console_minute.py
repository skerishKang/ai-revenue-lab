"""One journal line a minute: what the PC console was used for.

MeshCentral's ``runcommand`` console takes one exchange per PC at a time, so what
holds it decides how fast a PC command feels. The phase lines show that an exchange
happened but not what it was for, and a helper acknowledgement prints none at all.
While the service loop runs, every console exchange the executor makes is counted
here and the totals of each finished minute are printed as one line:

    oracle-mesh-executor console_minute minute=2026-12-01T08:26Z exchanges=7 pcs=2
    busy_ms=12700 user=start:1,status:2,output:1,ack:1,control:0,read:0
    user_ms=start:3500,status:2400,output:1100,ack:800,control:0,read:0
    system=start:1,status:0,output:0,ack:0,control:0,read:1
    system_ms=start:4000,status:0,output:0,ack:0,control:0,read:900

(It is one line; it is wrapped here to fit.)

``user`` and ``system`` are the two ways a command runs on the PC. The kinds are:

* ``start``   - the exchange that starts a command. A synchronous command, and a
  short task that ends inside its launch, answer in this same exchange.
* ``status``  - a running task was asked whether it ended, and it had not.
* ``output``  - the status exchange that came back with the ended task's output.
* ``ack``     - the helper was told its result is stored.
* ``control`` - a stop, or a re-attachment to a job whose answer was lost.
* ``read``    - the read lane's own exchanges (path check, one-round-trip read,
  image preview).

An exchange is counted in the minute it returns, with the whole time its call
held the console. A call the port refused before asking the PC is not counted.
A minute with no exchange prints nothing.

Counting only: no command, output, path, PC name or id is kept or printed -
``pcs`` is how many different PCs were asked. Nothing here can change a result:
a failure to count or print is swallowed, and outside the service loop the
counter is off, so a test or a one-off run prints no line.
"""
from __future__ import annotations

import sys
import threading
import time
from contextlib import contextmanager
from typing import Any, Callable, Iterator, Optional

#: What the line starts with. Operators search the journal for this.
LINE_MARKER = "oracle-mesh-executor console_minute"
KINDS = ("start", "status", "output", "ack", "control", "read")
MODES = ("user", "system")
THREAD_NAME = "mesh-console-minute"


def _print_line(line: str) -> None:
    print(line, file=sys.stderr, flush=True)


class _Tally:
    """One minute: how many exchanges of each kind, how long they held the console."""

    __slots__ = ("counts", "spent", "pcs")

    def __init__(self) -> None:
        self.counts = {mode: dict.fromkeys(KINDS, 0) for mode in MODES}
        self.spent = {mode: dict.fromkeys(KINDS, 0) for mode in MODES}
        self.pcs: set[Any] = set()


def minute_line(key: int, tally: _Tally) -> str:
    """The journal line for one finished minute. Counts and durations only."""

    stamp = time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(key * 60))
    exchanges = sum(sum(tally.counts[mode].values()) for mode in MODES)
    busy = sum(sum(tally.spent[mode].values()) for mode in MODES)
    parts = [
        LINE_MARKER, "minute=" + stamp, "exchanges=%d" % exchanges,
        "pcs=%d" % len(tally.pcs), "busy_ms=%d" % busy,
    ]
    for mode in MODES:
        parts.append(mode + "=" + ",".join(
            "%s:%d" % (kind, tally.counts[mode][kind]) for kind in KINDS))
        parts.append(mode + "_ms=" + ",".join(
            "%s:%d" % (kind, tally.spent[mode][kind]) for kind in KINDS))
    return " ".join(parts)


class ConsoleMinute:
    """Counts console exchanges by the minute they return in."""

    def __init__(
        self, *, emit: Optional[Callable[[str], None]] = None,
        now: Optional[Callable[[], float]] = None,
    ) -> None:
        self._emit = emit or _print_line
        self._now = now or time.time
        self._lock = threading.Lock()
        self._open: dict[int, _Tally] = {}

    def record(self, kind: str, node_ref: Any, user_mode: Any, seconds: float) -> None:
        """Count one returned exchange. Never raises."""

        try:
            if kind not in KINDS:
                return
            mode = MODES[0] if user_mode is True else MODES[1]
            thousandths = max(0, round(float(seconds) * 1000))
            key = int(self._now() // 60)
            with self._lock:
                tally = self._open.get(key) or _Tally()
                tally.pcs.add(node_ref)
                tally.counts[mode][kind] += 1
                tally.spent[mode][kind] += thousandths
                # Kept only once it holds an exchange, so no empty minute is printed.
                self._open[key] = tally
        except Exception:
            pass

    def flush(self, *, everything: bool = False) -> int:
        """Print the line of every finished minute; return how many were printed.

        The minute still running is kept unless ``everything`` is asked for.
        """

        try:
            current = int(self._now() // 60)
            with self._lock:
                due = sorted(key for key in self._open if everything or key < current)
                closed = [(key, self._open.pop(key)) for key in due]
        except Exception:
            return 0
        printed = 0
        for key, tally in closed:
            try:
                self._emit(minute_line(key, tally))
                printed += 1
            except Exception:
                pass
        return printed


class _Seen:
    """What the call site knows about the exchange it is making."""

    __slots__ = ("kind",)

    def __init__(self, kind: str) -> None:
        self.kind = kind


_guard = threading.Lock()
_current: Optional[ConsoleMinute] = None


def active() -> bool:
    """True while a service loop is counting."""

    return _current is not None


@contextmanager
def console_exchange(kind: str, node_ref: Any, user_mode: Any = False) -> Iterator[_Seen]:
    """Count the console exchange made inside this block, once it returns.

    Enter it after the console lock, so only the exchange itself is timed. The
    yielded object's ``kind`` may be changed once the answer shows what the
    exchange was. A block that raises is not counted, and nothing is counted
    while no service loop is running.
    """

    seen = _Seen(kind)
    minute = _current
    if minute is None:
        # Off: not even the clock is read.
        yield seen
        return
    started = time.monotonic()
    yield seen
    minute.record(seen.kind, node_ref, user_mode, time.monotonic() - started)


def _until_next_minute(now: Callable[[], float]) -> float:
    """Seconds until just after the next minute begins."""

    return 60.5 - now() % 60


def _report(minute: ConsoleMinute, stop: threading.Event) -> None:
    while True:
        try:
            pause = _until_next_minute(minute._now)
        except Exception:
            pause = 60.0
        if stop.wait(pause):
            return
        minute.flush()


@contextmanager
def reporting(
    *, emit: Optional[Callable[[str], None]] = None,
    now: Optional[Callable[[], float]] = None,
) -> Iterator[ConsoleMinute]:
    """Count console exchanges while the block runs and print each finished minute.

    The service loop is the only caller. When the block ends the counter is off
    again and its thread has stopped, so nothing is printed afterwards.
    """

    global _current
    minute = ConsoleMinute(emit=emit, now=now)
    stop = threading.Event()
    thread: Optional[threading.Thread] = threading.Thread(
        target=_report, args=(minute, stop), name=THREAD_NAME, daemon=True)
    with _guard:
        previous, _current = _current, minute
    try:
        thread.start()
    except Exception:
        # Without the thread nothing would print the minutes: count nothing
        # instead, and let the service loop run exactly as before.
        thread = None
        with _guard:
            if _current is minute:
                _current = previous
    try:
        yield minute
    finally:
        with _guard:
            if _current is minute:
                _current = previous
        stop.set()
        if thread is not None:
            thread.join(1.0)


__all__ = [
    "KINDS",
    "LINE_MARKER",
    "MODES",
    "ConsoleMinute",
    "active",
    "console_exchange",
    "minute_line",
    "reporting",
]

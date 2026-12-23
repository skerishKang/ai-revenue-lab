"""Request-local wall-clock spans; fixed names, no request or SQL material."""
from __future__ import annotations

from contextvars import ContextVar
from functools import wraps
from threading import Lock
from time import perf_counter

#: The fixed stage names of the one request timing record. The connector
#: status checks are named one by one so a slow stage can be read from the
#: existing http_request record: the Control Plane Google connector read, the
#: dedicated Calendar presence read and the Engine Calendar READ grant read.
#: The common-login callback is split the same way, so the time it spends
#: outside the identity calls and SQLite reads reads from that same record.
STAGES = ('auth', 'edge', 'identity', 'p01', 'b14', 'queue',
          'sqlite_wait', 'sqlite_execute',
          'connector_google_state', 'connector_calendar_state',
          'connector_grant_state',
          'login_validate_flow', 'login_client_assertion', 'login_token_exchange',
          'login_account_resolve', 'login_profile_provision', 'login_session_issue',
          'login_after_issue')


class RequestTiming:
    def __init__(self):
        self._values = dict.fromkeys(STAGES, 0.0)
        self._lock = Lock()

    def add(self, stage, duration_ms):
        if stage not in self._values:
            return
        with self._lock:
            self._values[stage] += max(0.0, float(duration_ms))

    def snapshot(self):
        with self._lock:
            return {name: round(value, 3) for name, value in self._values.items()}


_CURRENT: ContextVar[RequestTiming | None] = ContextVar('chat_request_timing', default=None)


def start_timing():
    timing = RequestTiming()
    return timing, _CURRENT.set(timing)


def reset_timing(token):
    _CURRENT.reset(token)


def record_duration(stage: str, duration_ms: float) -> None:
    timing = _CURRENT.get()
    if timing is not None:
        timing.add(stage, duration_ms)


class _Measurement:
    """Do not rewrite exceptions: canonical errors can be frozen dataclasses.

    A generator context manager assigns ``exception.__traceback__`` on exit.
    Frozen exception objects reject that assignment, replacing their original
    status/code with a TypeError. A plain context manager propagates them intact.
    """
    __slots__ = ('stage', 'started')

    def __init__(self, stage):
        self.stage = stage

    def __enter__(self):
        self.started = perf_counter()

    def __exit__(self, error_type, error, traceback):
        record_duration(self.stage, (perf_counter() - self.started) * 1000)
        return False


def measure(stage: str):
    return _Measurement(stage)


def timed_async(stage: str):
    def decorate(function):
        @wraps(function)
        async def call(*args, **kwargs):
            with measure(stage):
                return await function(*args, **kwargs)
        return call
    return decorate

"""#52 - a console that answered nothing gives the PC's turn back at once.

The command journal showed it: a console that sent not one byte for the silent bound kept
the PC's console turn for tens of seconds more, while this host tried to stop it over the
terminal and swept for idle consoles - two steps that almost never confirmed anything - and
every command queued behind the silence on that PC waited those seconds too.

Three rules, all for one shape: the bound tripped with no byte and no pid line received.

* The console turn is handed back first. The stop and the idle-console reap that used to run
  inside the turn run afterwards on a helper thread, one PC at a time. Neither runs a
  ``runcommand``, so the one-command-per-console rule is untouched; each still names only
  this dispatch (its marker) or a console older than the reap's own minimum age. A
  command that did say something (bytes or a pid) is cleaned up exactly as before, inside
  its turn: the PC was running something of ours.
* The silent-timeout journal line carries ``received_bytes`` and ``pid=seen|absent``, so
  the next case tells "the PC never got the command" from "PowerShell stopped".
* A read-only command (the server's own ``read_only`` flag: list, read, search) that ended
  in such a silence is sent once more under a new dispatch id, so its marker, envelope and
  job object cannot be confused with the first attempt's. A command that can change the PC
  is never sent again: it may have run.
"""
from __future__ import annotations

import inspect
import secrets
import threading
from contextlib import contextmanager
from typing import Any, Callable

from . import local_agent_mesh_command_phases as phases
from .local_agent_mesh_silent_window import SILENT_TIMEOUT_BODY

_state = threading.local()
_cleanup_guard = threading.Lock()
_cleanup_locks: dict[str, threading.Lock] = {}


def _no_phase(name: str, **fields: Any) -> None:
    return None


def relay_phase(observer: Callable[..., Any] | None) -> Callable[..., None]:
    """The port's phase callback: fields reach an observer that takes keywords.

    Any other observer gets the name alone, as it always did. Instrumentation never
    alters command execution, so an observer that raises is ignored.
    """
    if not callable(observer):
        return _no_phase
    try:
        takes_fields = any(parameter.kind is inspect.Parameter.VAR_KEYWORD
                           for parameter in inspect.signature(observer).parameters.values())
    except (TypeError, ValueError):
        takes_fields = False

    def phase(name: str, **fields: Any) -> None:
        try:
            if fields and takes_fields:
                observer(name, **fields)
            else:
                observer(name)
        except Exception:
            pass

    return phase


def silent_fields(chunks: list[bytes], recorded_pid: int | None, dispatch_id: str | None) -> dict:
    """What the silent-timeout line says about the silence: bytes, pid, where cleanup runs."""
    fields: dict[str, Any] = {
        "received_bytes": sum(len(chunk) for chunk in chunks),
        "pid": "seen" if recorded_pid is not None else "absent",
    }
    if dispatch_id is not None and getattr(_state, "zero_silence", None) == dispatch_id:
        fields["cleanup"] = "after_turn"
    return fields


def stop_or_defer(port: Any, chunks: list[bytes], node_ref: str | None,
                  dispatch_id: str | None, phase: Callable[..., None],
                  recorded_pid: int | None) -> bool:
    """The silence's stop: inside the turn when the PC said anything, after it otherwise.

    Deferring needs a turn that hands back (``turn_released_cleanup``); without one the
    stop runs where it always ran.
    """
    pending = getattr(_state, "pending", None)
    if pending is not None and dispatch_id is not None and not chunks and recorded_pid is None:
        pending.append(lambda: port._stop_on_pc(node_ref, dispatch_id, phase, recorded_pid=None))
        _state.zero_silence = dispatch_id
        return False
    return port._stop_on_pc(node_ref, dispatch_id, phase, recorded_pid=recorded_pid)


def reap_deferred(port: Any, node_ref: str, dispatch_id: str | None,
                  keep_dispatch_ids: tuple[str, ...], phase: Callable[..., None]) -> bool:
    """True when this silence's idle-console reap moved after the turn; False runs it now."""
    pending = getattr(_state, "pending", None)
    if pending is None or dispatch_id is None or getattr(_state, "zero_silence", None) != dispatch_id:
        return False
    pending.append(lambda: port._reap_idle_console(
        node_ref=node_ref, dispatch_id=dispatch_id,
        keep_dispatch_ids=keep_dispatch_ids, phase=phase,
    ))
    return True


def _cleanup_lock(node_ref: str) -> threading.Lock:
    with _cleanup_guard:
        return _cleanup_locks.setdefault(node_ref, threading.Lock())


def _run_jobs(node_ref: str, jobs: list[Callable[[], Any]]) -> None:
    # One PC's cleanups run one after another, never two terminal sessions at once.
    with _cleanup_lock(node_ref):
        for job in jobs:
            try:
                job()
            except Exception:
                pass


def _start_after_turn(node_ref: str, jobs: list[Callable[[], Any]]) -> None:
    threading.Thread(target=_run_jobs, args=(node_ref, jobs),
                     name="pc-silent-cleanup", daemon=True).start()


@contextmanager
def turn_released_cleanup(node_ref: str):
    """Around one console turn: what a zero-byte silence moved out runs once it is handed back.

    Enter it outside the console line, so its exit comes after the line is left.
    """
    outer = (getattr(_state, "pending", None), getattr(_state, "zero_silence", None))
    jobs: list[Callable[[], Any]] = []
    _state.pending, _state.zero_silence = jobs, None
    try:
        yield
    finally:
        silenced = _state.zero_silence
        _state.pending, _state.zero_silence = outer
        _state.last_zero_silence = silenced
        if jobs:
            _start_after_turn(str(node_ref or ""), jobs)


def _sends_again(dispatch: Any, outcome: Any, silenced: str | None, options: dict) -> bool:
    if getattr(dispatch, "kind", None) != "command" or getattr(dispatch, "read_only", False) is not True:
        return False
    if getattr(dispatch, "user_mode", False) or getattr(dispatch, "shell_detached", None) is True:
        return False
    if silenced is None or silenced != options.get("dispatch_id"):
        return False
    if getattr(outcome, "termination", None) != "timed_out" or getattr(outcome, "output", None) != SILENT_TIMEOUT_BODY:
        return False
    stopped = options.get("cancel_probe")
    try:
        return not (callable(stopped) and stopped())
    except Exception:
        return False


def run_with_silent_retry(executor: Any, dispatch: Any, run_turn: Callable[[dict], Any],
                          options: dict) -> Any:
    """One console turn; a read-only command whose console said nothing goes once more."""
    _state.last_zero_silence = None
    first = run_turn(options)
    silenced, _state.last_zero_silence = getattr(_state, "last_zero_silence", None), None
    if not _sends_again(dispatch, first, silenced, options):
        return first
    retry_id = "dsp_" + secrets.token_hex(16)
    relay_phase(options.get("phase_observer"))(phases.SILENT_RETRY, retry_dispatch_id=retry_id)
    lock = getattr(executor, "_active_lock", None)
    carriers = getattr(executor, "_active_helper_carriers", None)
    if lock is not None and isinstance(carriers, set):
        # Another worker's sweep protects the dispatches this connector is running.
        with lock:
            carriers.add(retry_id)
    try:
        return run_turn({**options, "dispatch_id": retry_id})
    finally:
        if lock is not None and isinstance(carriers, set):
            with lock:
                carriers.discard(retry_id)


__all__ = [
    "reap_deferred",
    "relay_phase",
    "run_with_silent_retry",
    "silent_fields",
    "stop_or_defer",
    "turn_released_cleanup",
]

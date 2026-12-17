"""Lease and console ownership for one background dispatch."""

from __future__ import annotations

import logging
from contextlib import ExitStack, nullcontext

from .local_agent_mesh_console_minute import console_exchange
from .local_agent_mesh_silent_release import run_with_silent_retry, turn_released_cleanup
from .local_agent_session_request import session_material
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)


def _console(executor, node_ref):
    """The PC's console line when the executor runs concurrently; no wait otherwise."""
    factory = getattr(executor, "_console_lock", None)
    return factory(node_ref) if callable(factory) else nullcontext()


class _Stacked:
    """Reusable ``with`` over several locks, taken in order and left in reverse."""

    def __init__(self, *locks):
        self._locks, self._open = locks, []

    def __enter__(self):
        with ExitStack() as stack:
            for lock in self._locks:
                stack.enter_context(lock)
            self._open.append(stack.pop_all())
        return self

    def __exit__(self, *exc):
        return self._open.pop().__exit__(*exc)


def _stop_reader(probe):
    """Ordinary lane stop reading: only a confirmed True stops (#105).

    The executor's stop probe raises when the server gave no confirmed answer.
    This lane keeps its former reading - an unreadable answer is not an owner's
    stop - so the raise is False here; the browser send gate never uses this.
    """

    def stopped() -> bool:
        if not callable(probe):
            return False
        try:
            return probe() is True
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="local_agent_oracle_background_shell",
                stage="stop_reader", exc=exc)
            return False

    return stopped


def run_dispatch_command(executor, dispatch, *, renew_path, reconnect=False, **options):
    user_mode = getattr(dispatch, "user_mode", False) is True  # for the console minute line only
    if getattr(dispatch, "shell_detached", None) is not True:
        def one_turn(turn_options):
            # #52: the cleanup a zero-byte silence moved out starts after the console
            # line is left, so the context sits outside it.
            with turn_released_cleanup(dispatch.node_ref), _console(executor, dispatch.node_ref), \
                    console_exchange("start", dispatch.node_ref, user_mode):
                return executor._command_port.run_command(**turn_options)
        return run_with_silent_retry(executor, dispatch, one_turn, options)
    from .local_agent_mesh_concurrency import detached_console_turn
    from .local_agent_meshcentral_detached import run_detached_shell

    proof = {"dispatch_id": dispatch.dispatch_id, "nonce": dispatch.nonce}
    lease = None
    if getattr(dispatch, "system_shell_detached", False):
        from .local_agent_meshcentral_system_shell import SystemShellLease
        from .local_agent_oracle_mesh_executor import RENEW_INTERVAL_SECONDS, RENEW_RETRY_SECONDS

        lease = SystemShellLease(
            dispatch, lambda fields: executor._post(renew_path, {**proof, **fields}),
            interval=RENEW_INTERVAL_SECONDS, retry=RENEW_RETRY_SECONDS,
        )

    def release_console():
        if lease is not None:
            return lease.refresh(console_released=True)
        try:
            status, body = executor._post(renew_path, {**proof, "console_released": True})
        except Exception:
            return False
        return status == 200 and isinstance(body, dict) and body.get("console_released") is True

    carrier_id = options.get("dispatch_id") or dispatch.dispatch_id
    return run_detached_shell(
        executor._command_port, node_ref=dispatch.node_ref, dispatch_id=carrier_id,
        nonce=dispatch.nonce, command=options["command"],
        console_lock=_Stacked(
            detached_console_turn(dispatch.node_ref),
            executor._node_execution_lock(dispatch),
            _console(executor, dispatch.node_ref),
        ),
        on_started=release_console,
        cancel_probe=_stop_reader(options.get("cancel_probe")), phase_observer=options["phase_observer"],
        keep_dispatch_ids=tuple(dict.fromkeys((carrier_id, dispatch.dispatch_id, *executor.active_dispatch_ids()))),
        user_mode=user_mode,
        **({"system_lease": lease, "reconnect": reconnect} if lease is not None else {}),
    )


def run_background_with_console(executor, dispatch, *, cancel_probe, reconnect=False):
    system_detached = getattr(dispatch, "system_shell_detached", False) is True
    if reconnect and (not system_detached or dispatch.shell_detached is not True
                      or dispatch.user_mode or not dispatch.background or dispatch.kind != "command"):
        return {"termination": "no_reply", "exit_code": None, "body": b""}
    # The SYSTEM job's status exchange carries the accepted lease to the PC.
    # An independent renewer would keep the queue alive even if that delivery stopped.
    renewer = None if system_detached else executor.start_lease_renewal(dispatch)
    # A detached shell locks for individual console exchanges. Short MCP shells
    # serialize their whole exchange. Other user commands retain their helper
    # and session locking behavior.
    is_session = session_material(dispatch.command_text) is not None
    detached = dispatch.shell_detached
    shares_console = detached is False or not (dispatch.user_mode and not is_session)
    lock = executor._node_execution_lock(dispatch) if detached is not True and shares_console else None
    acquired = lock is None
    caller_stop = _stop_reader(cancel_probe)
    owner_stop = executor._owner_stop_reader(dispatch)
    try:
        while not acquired:
            acquired = lock.acquire(timeout=0.2)
            if not acquired and (caller_stop() or owner_stop()):
                return {"termination": "cancelled", "exit_code": None, "body": b""}
        if not reconnect and (caller_stop() or owner_stop()):
            return {"termination": "cancelled", "exit_code": None, "body": b""}
        executor._mark_active(dispatch)
        if dispatch.kind == "command":
            outcome = executor._execute_command(
                dispatch, additional_cancel_probe=cancel_probe, **({"reconnect": True} if reconnect else {}),
            )
        else:
            outcome = executor._execute_read(dispatch)
        result = {"termination": outcome.termination, "exit_code": outcome.exit_code, "body": outcome.body}
        if getattr(outcome, "helper_receipt", None) is not None:
            result["helper_receipt"] = outcome.helper_receipt
        return result
    finally:
        executor._clear_active(dispatch)
        if acquired and lock is not None:
            lock.release()
        if renewer is not None:
            renewer.set()

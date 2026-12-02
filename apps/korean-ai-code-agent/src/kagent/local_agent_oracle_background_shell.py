"""Lease and console ownership for one background dispatch."""

from __future__ import annotations

from contextlib import ExitStack, nullcontext

from .local_agent_mesh_console_minute import console_exchange
from .local_agent_mesh_silent_release import run_with_silent_retry, turn_released_cleanup
from .local_agent_session_request import session_material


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


def run_dispatch_command(executor, dispatch, *, renew_path, **options):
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

    def release_console():
        try:
            status, body = executor._post(renew_path, {
                "dispatch_id": dispatch.dispatch_id, "nonce": dispatch.nonce,
                "console_released": True,
            })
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
        cancel_probe=options["cancel_probe"], phase_observer=options["phase_observer"],
        keep_dispatch_ids=tuple(dict.fromkeys((carrier_id, dispatch.dispatch_id, *executor.active_dispatch_ids()))),
        user_mode=user_mode,
    )


def run_background_with_console(executor, dispatch, *, cancel_probe):
    renewer = executor.start_lease_renewal(dispatch)
    # A detached shell locks for individual console exchanges. Short MCP shells
    # serialize their whole exchange. Other user commands retain their helper
    # and session locking behavior.
    is_session = session_material(dispatch.command_text) is not None
    detached = dispatch.shell_detached
    shares_console = detached is False or not (dispatch.user_mode and not is_session)
    lock = executor._node_execution_lock(dispatch) if detached is not True and shares_console else None
    acquired = lock is None
    try:
        while not acquired:
            acquired = lock.acquire(timeout=0.2)
            if not acquired and (cancel_probe() or executor._cancel_probe(dispatch)()):
                return {"termination": "cancelled", "exit_code": None, "body": b""}
        if cancel_probe() or executor._cancel_probe(dispatch)():
            return {"termination": "cancelled", "exit_code": None, "body": b""}
        executor._mark_active(dispatch)
        if dispatch.kind == "command":
            outcome = executor._execute_command(dispatch, additional_cancel_probe=cancel_probe)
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

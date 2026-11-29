"""Lease and console ownership for one background dispatch."""

from __future__ import annotations

from .local_agent_session_request import session_material


def run_dispatch_command(executor, dispatch, *, renew_path, **options):
    if getattr(dispatch, "shell_detached", None) is not True:
        return executor._command_port.run_command(**options)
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
        console_lock=executor._node_execution_lock(dispatch), on_started=release_console,
        cancel_probe=options["cancel_probe"], phase_observer=options["phase_observer"],
        keep_dispatch_ids=tuple(dict.fromkeys((carrier_id, dispatch.dispatch_id, *executor.active_dispatch_ids()))),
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

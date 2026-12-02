"""Read one page of a running detached PC job's output (#9124 item 11 part 2).

The server asks for a byte range of a job that is still running. The executor
answers with one short console exchange that runs the page script for that job's
folder, and hands the reply to the server, which verifies it (padiem_ai_core
pc_detached_page). Only the poll projection can name a page, and a page request
never runs its command text.

This module holds the executor-side pieces that do not need the executor class.
The executor file is held at its size cap, so it only wires these in.
"""

from __future__ import annotations

from padiem_ai_core.pc_detached_page import valid_page_request

from .local_agent_mesh_console_minute import console_exchange
from .local_agent_meshcentral_detached import (
    STATUS_EXCHANGE_TIMEOUT_SECONDS,
    detached_output_page_script,
)
from .local_agent_meshcentral_dispatch_job import checked_dispatch_id

PAGE_KEYS = frozenset({"job_id", "offset", "length"})


class OutputPageRefused(ValueError):
    """The poll's page projection is not a page request the executor may run."""


def polled_output_page(supplied, *, kind: str, background: bool, read_only: bool) -> dict | None:
    """Return the checked page request, or None when the poll named no page."""
    if supplied is None:
        return None
    if (kind != "command" or background or read_only is not True
            or not isinstance(supplied, dict) or set(supplied) != PAGE_KEYS
            or not valid_page_request(supplied["offset"], supplied["length"])):
        raise OutputPageRefused("invalid output page dispatch")
    try:
        job_id = checked_dispatch_id(supplied["job_id"])
    except ValueError as exc:
        raise OutputPageRefused("invalid output page dispatch") from exc
    return {"job_id": job_id, "offset": supplied["offset"], "length": supplied["length"]}


def polled_page_of(dispatch: dict, background: bool, read_only: bool, leg) -> dict | None:
    """The checked page request of a poll reply; a malformed one is the channel's refusal."""
    try:
        return polled_output_page(dispatch.get("page"), kind=dispatch.get("kind"),
                                  background=background, read_only=read_only)
    except OutputPageRefused as exc:
        from .local_agent_oracle_mesh_executor import OracleMeshChannelRefused

        raise OracleMeshChannelRefused("invalid output page dispatch", leg=leg) from exc


def run_output_page(executor, *, node_ref: str, page: dict) -> tuple[str, int | None, bytes]:
    """One page as one exchange on the PC console. Returns (termination, exit code, body).

    The exchange is the kind a status probe makes: the same console line, the same
    timeout bound, no lease and no command text. The body is the reply the PC
    printed, for the server to verify. Every failure is an answer, never a raise.
    """
    if getattr(executor, "_command_port", None) is None:
        raise OutputPageRefused("command execution is not configured")
    script = detached_output_page_script(page["job_id"], page["offset"], page["length"])
    try:
        with executor._console_lock(node_ref), console_exchange("read", node_ref):
            observed = executor._command_port.run_command(
                node_ref=node_ref, command=script,
                timeout_seconds=STATUS_EXCHANGE_TIMEOUT_SECONDS, reap_idle_on_timeout=False,
            )
    except Exception as exc:
        if type(exc).__name__ == "MeshCentralCommandRefused":
            return ("not_executed", None, b"")
        return ("no_reply", None, b"")
    termination = getattr(observed, "termination", "no_reply")
    if termination not in ("exited", "no_exit_code"):
        return (termination, None, b"")
    return ("exited", 0, bytes(getattr(observed, "output", b"") or b""))


def output_page_outcome(executor, dispatch):
    """The executor's outcome for one page dispatch: one exchange, the reply as the body."""
    from .local_agent_oracle_mesh_executor import OracleMeshExecutionOutcome

    termination, exit_code, body = run_output_page(
        executor, node_ref=dispatch.node_ref, page=dispatch.output_page,
    )
    return OracleMeshExecutionOutcome(termination=termination, exit_code=exit_code, body=body)

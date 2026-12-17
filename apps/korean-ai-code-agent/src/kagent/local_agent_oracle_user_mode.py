"""User-session command execution and named-job cleanup for the mesh executor.

The executor keeps result interpretation and public method names; this module owns the
PowerShell client preparation and invocation without importing executor classes.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
import time
from contextlib import nullcontext
from dataclasses import dataclass
from typing import Any, Callable

from . import local_agent_mesh_command_phases as phases
from .local_agent_mesh_console_minute import console_exchange
from .local_agent_mesh_user_heartbeat import strip_helper_reply_progress
from .local_agent_oracle_background_shell import _console
from .local_agent_user_helper_guards import USER_SESSION_UNAVAILABLE
from .local_agent_session_request import (
    SessionRequestRefused,
    input_has_parts,
    prepare_session_command,
    session_input_parts,
    session_transport_failure,
)
from .local_agent_user_helper_outcome import parse_session_helper_outcome


@dataclass(frozen=True, slots=True)
class UserModeRun:
    material: dict
    shell_name: str
    status_scope: str | None
    request_id: str
    termination: str
    output: bytes
    phase: Callable[[str], None]
    helper_receipt: tuple[str, str] | None = None


def run_user_mode_command(
    executor, dispatch, *, additional_cancel_probe, outcome_type, channel_refused,
) -> UserModeRun | Any:
    """Prepare and run one user-mode client, returning data or an early outcome."""
    self = executor
    if self._command_port is None:
        raise channel_refused("command execution is not configured")
    raw = getattr(dispatch, "command_text", "") or ""
    try:
        mat = json.loads(raw)
        if not isinstance(mat, dict):
            raise ValueError("not object")
    except Exception:
        return outcome_type(
            termination="not_executed", exit_code=None,
            body=json.dumps({"ok": False, "error_code": USER_SESSION_UNAVAILABLE,
                              "detail": "user mode request unavailable"},
                             ensure_ascii=True).encode("utf-8"),
        )
    status_scope = mat.get("session_scope") if mat.get("shell") == "session" else None
    has_parts = mat.get("shell") == "session" and input_has_parts(mat)
    if mat.get("shell") == "session":
        if not getattr(self, "_session_enabled", False):
            return self._session_refused("pc_session_unsupported")
        try:
            command = prepare_session_command(
                mat, dispatch_id=dispatch.dispatch_id,
                text=dispatch.session_input_text, background=dispatch.background,
            )
        except SessionRequestRefused as exc:
            return self._session_refused(exc.code)
        mat = {key: value for key, value in mat.items()
               if key not in {"session_input", "session_scope"}}
        mat["command"] = command
    req_id = _request_id(dispatch)
    if has_parts:
        for part_id, part in session_input_parts(
            mat["command"], dispatch_id=dispatch.dispatch_id, text=dispatch.session_input_text,
        ):
            staged = _run_pipe_client(
                self, dispatch, material={**mat, "command": part}, req_id=part_id,
                status_scope=None, additional_cancel_probe=additional_cancel_probe,
                outcome_type=outcome_type,
            )
            if not isinstance(staged, UserModeRun) or staged.termination not in {"exited", "no_exit_code"}:
                return staged
            checked = parse_session_helper_outcome(staged.output, staged.material, None, part_id)
            if checked.termination != "exited" or checked.exit_code != 0:
                return checked
            if checked.body.partition(b"\n")[2]:
                return self._session_refused("pc_session_input_uncertain")
    return _run_pipe_client(
        self, dispatch, material=mat, req_id=req_id, status_scope=status_scope,
        additional_cancel_probe=additional_cancel_probe, outcome_type=outcome_type,
    )


_PIPE_COMPLETED = ("exited", "no_exit_code")
_ATTACHABLE_SHELLS = {"powershell", "cmd", "bash"}


def _pipe_request(dispatch, material, request_id):
    timeout_s = material.get("timeout_seconds")
    return {
        "request_id": request_id,
        "shell": material["shell"] if isinstance(material.get("shell"), str) else "whoami",
        "command": material["command"] if isinstance(material.get("command"), str) else "",
        "cwd": material["cwd"] if isinstance(material.get("cwd"), str) else None,
        "distro": material["distro"] if isinstance(material.get("distro"), str) else None,
        "timeout_seconds": timeout_s if type(timeout_s) is int else 30,  # tier-limit-keep: 4 도우미 실행 상한이 아닌 요청 서명·클라이언트 응답 백스톱 기본값
        "cancel_poll_url": getattr(dispatch, "cancel_poll_url", None),
        "cancel_token": getattr(dispatch, "cancel_token", None),
        "dispatch_id": dispatch.dispatch_id,
    }


def _request_id(dispatch):
    return f"req_{dispatch.dispatch_id.removeprefix('dsp_')[:32].ljust(32, '0')}"  # tier-limit-keep: 3 도우미 파이프 request_id 규격


def _run_pipe_client(self, dispatch, *, material, req_id, status_scope,
                     additional_cancel_probe, outcome_type):
    request = _pipe_request(dispatch, material, req_id)
    shell = request["shell"]
    nonce = getattr(dispatch, "nonce", "")
    scope = hashlib.sha256(nonce.encode()).hexdigest() if shell in _ATTACHABLE_SHELLS and nonce else None
    try:
        script = self.build_user_helper_pipe_client_ps(
            **request, job_scope=scope, job_action="start" if scope else None,
            emit_transport_heartbeat=getattr(dispatch, "shell_detached", False) is not True,
        )
    except Exception:
        return outcome_type(
            termination="not_executed", exit_code=None,
            body=json.dumps({"ok": False, "error_code": USER_SESSION_UNAVAILABLE,
                             "detail": "user mode client unavailable"}, ensure_ascii=True).encode("utf-8"),
        )

    # #105: this lane reads an unconfirmed stop answer as "no stop" (former
    # meaning); only the browser send decision treats it as a refusal.
    owner_cancel = self._owner_stop_reader(dispatch)

    def cancelled():
        return ((callable(additional_cancel_probe) and additional_cancel_probe()) or owner_cancel())

    started = time.monotonic()
    self._trace_command(dispatch, phases.START, started)
    seen_phase = False

    def phase(name, **fields):
        nonlocal seen_phase
        seen_phase = True
        self._trace_command(dispatch, name, started, **fields)

    try:
        observed = self._run_command_port(
            dispatch, node_ref=dispatch.node_ref, command=script, timeout_seconds=None,
            cancel_probe=cancelled, phase_observer=phase, dispatch_id=dispatch.dispatch_id,
            deliver_as_file=True,
        )
    except Exception:
        observed = None
    handed_over = observed is not None or seen_phase
    frame = _pipe_frame(observed, req_id)
    receipt = _terminal_receipt(frame, scope)
    if scope and handed_over and not receipt:
        observed, frame, receipt = _recover_pipe(
            self, dispatch, request, scope, observed, frame, cancelled, phase,
        )

    if observed is None:
        self._trace_command(dispatch, phases.ERROR, started, error_type="port_failed")
        return outcome_type(
            termination="exited", exit_code=1,
            body=json.dumps({
                "ok": False,
                "error_code": session_transport_failure(material, handed_over=handed_over),
                "detail": ("요청이 PC에 전달된 뒤 응답을 잃었습니다." if handed_over
                           else "helper pipe is not available"),
                "execution": "unknown" if handed_over else "not_started",
                "retry_safe": not handed_over,
            }, ensure_ascii=True).encode("utf-8"),
        )
    term = "cancelled" if receipt and frame["status"] == "cancelled" else observed.termination
    out = getattr(observed, "output", b"") or b""
    if not isinstance(out, (bytes, bytearray)):
        out = str(out).encode("utf-8", "replace")
    self._trace_command(dispatch, phases.RESULT, started, termination=term, output_bytes=len(out))
    return UserModeRun(material, shell, status_scope, req_id, term, bytes(out), phase, receipt)


def _recover_pipe(self, dispatch, request, scope, observed, frame, cancelled, phase):
    term = getattr(observed, "termination", None)
    status = frame.get("status")
    if term in _PIPE_COMPLETED and status not in ("attachment_lost", "stop_pending") and "job_receipt" not in frame:
        return observed, frame, None
    action = "stop" if term == "cancelled" or status == "stop_pending" or cancelled() else "attach"
    try:
        result = _control_exchange(self, dispatch, request, scope, action, phase=phase, cancel_probe=cancelled)
        reply = _pipe_frame(result, request["request_id"])
        if action == "attach" and (getattr(result, "termination", None) == "cancelled"
                                   or reply.get("status") == "stop_pending"):
            action = "stop"
            result = _control_exchange(self, dispatch, request, scope, action, phase=phase)
            reply = _pipe_frame(result, request["request_id"])
        receipt = _terminal_receipt(reply, scope)
        if receipt:
            return result, reply, receipt
        if term == "cancelled" and action == "stop" and reply.get("status") == "legacy_helper":
            # For the previous helper, dropping the command pipe was the stop.
            return observed, frame, None
    except Exception:
        pass
    return None, {}, None


def _control_exchange(self, dispatch, request, scope, action, *, token="", phase=None, cancel_probe=None):
    # A new carrier belongs to this exchange. The request ID and claim are
    # always the ones used to start the child.
    detached_attach = dispatch.shell_detached is True and action == "attach"
    command = self.build_user_helper_pipe_client_ps(
        **request, job_scope=scope, job_action=action, job_receipt=token,
        emit_transport_heartbeat=not detached_attach,
    )
    options = {
        "node_ref": dispatch.node_ref,
        "command": command,
        "timeout_seconds": None,
        "cancel_probe": cancel_probe if action == "attach" else None,
        "phase_observer": phase,
        "dispatch_id": "dsp_" + secrets.token_hex(16),
        "deliver_as_file": True,
    }
    if detached_attach:
        carrier_id = options["dispatch_id"]
        with self._active_lock:
            self._active_helper_carriers.add(carrier_id)
        try:
            return self._run_command_port(dispatch, **options)
        finally:
            with self._active_lock:
                self._active_helper_carriers.discard(carrier_id)

    # Stop and delivery receipts are short pipe exchanges. They may race the
    # detached console polls, or arrive after the original dispatch lock ended.
    use_lock = dispatch.shell_detached is True or action == "ack"
    lock = self._node_execution_lock(dispatch) if use_lock else nullcontext()
    # This direct port call shares the PC console with launches from every worker.
    kind = "ack" if action == "ack" else "control"  # for the console minute line only
    with lock, _console(self, dispatch.node_ref), console_exchange(kind, dispatch.node_ref, True):
        keep = self.active_dispatch_ids() if hasattr(self, "_active_lock") else ()
        return self._command_port.run_command(**options, keep_dispatch_ids=(dispatch.dispatch_id, *keep))


def _pipe_frame(observed, req_id):
    if getattr(observed, "termination", None) not in _PIPE_COMPLETED:
        return {}
    try:
        reply = json.loads(strip_helper_reply_progress(observed.output))
        if isinstance(reply, dict) and reply.get("request_id") == req_id:
            return reply
    except (AttributeError, TypeError, ValueError):
        pass
    return {}


def parse_user_helper_receipt(value):
    if (isinstance(value, (list, tuple)) and len(value) == 2
            and all(isinstance(item, str) for item in value)
            and re.fullmatch("[0-9a-f]{64}", value[0]) and re.fullmatch("[0-9a-f]{32}", value[1])):
        return tuple(value)
    return None


def _terminal_receipt(reply, scope):
    receipt = parse_user_helper_receipt((scope, reply.get("job_receipt")))
    if not receipt or reply.get("status") not in ("ok", "error", "cancelled"):
        return None
    if reply["status"] == "ok" and type(reply.get("exit_code")) is not int:
        return None
    try:
        for stream in ("stdout_b64", "stderr_b64"):
            base64.b64decode(reply[stream], validate=True)
    except (KeyError, ValueError, TypeError):
        return None
    return receipt


def acknowledge_user_mode_result(self, dispatch, receipt):
    """Release the helper spool once Chat confirms the result is stored."""
    if self._command_port is None:
        return
    scope, token = receipt
    try:
        material = json.loads(dispatch.command_text)
        request = _pipe_request(dispatch, material, _request_id(dispatch))
        _control_exchange(self, dispatch, request, scope, "ack", token=token)
    except Exception:
        # A lost acknowledgement leaves the helper's copy available.
        pass


def end_user_mode_job(
    executor, dispatch, phase: Callable[[str], None],
) -> bool:
    """End the stopped user-mode dispatch's named job, best effort and never raised."""
    self = executor
    dispatch_id = getattr(dispatch, "dispatch_id", None)
    node_ref = getattr(dispatch, "node_ref", None)
    if not dispatch_id or not node_ref or self._command_port is None:
        return False
    ender = getattr(self._command_port, "end_dispatch_job", None)
    if not callable(ender):
        return False
    try:
        return bool(ender(
            node_ref=node_ref, dispatch_id=dispatch_id, phase_observer=phase,
        ))
    except Exception:
        return False

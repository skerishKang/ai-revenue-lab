"""Validate file-tool receipt input before command dispatch; no new authority."""

from __future__ import annotations

from typing import Any


def command_file_receipt_reference(
    wire: dict[str, Any], tool_call_ref: str | None,
    file_retry_fingerprint: str | None, *, trusted_owner: Any,
    files_target: dict[str, Any] | None, shell_retry_fingerprint: str | None,
    session_input_receipt: Any, shell_input: bool,
) -> str | None:
    if file_retry_fingerprint is None:
        return None
    from padiem_ai_core.pc_file_receipts import keyed_file_reference

    if (trusted_owner is None or files_target is None or shell_retry_fingerprint is not None
            or session_input_receipt is not None or shell_input):
        raise ValueError("file receipt conflicts with shell or owner authority")
    return keyed_file_reference(wire["run_id"], tool_call_ref, file_retry_fingerprint)

"""Durable, owner-scoped file receipt checks shared by Mesh dispatch staging."""

from __future__ import annotations

from typing import Any

from .history_errors import HistoryError


def validate_file_receipt(
    retain_file_receipt: bool, retain_shell_receipt: bool, tool_call_ref: str | None,
    kind: str, run_id: str, tool_request_ref: str, request_fingerprint: str,
) -> str | None:
    if type(retain_file_receipt) is not bool or (retain_file_receipt and (
        retain_shell_receipt or tool_call_ref is not None or kind not in {"read", "command"}
    )):
        raise HistoryError("invalid retained file receipt")
    if not retain_file_receipt:
        return None
    from padiem_ai_core.pc_file_receipts import keyed_file_job_id, keyed_file_reference

    try:
        keyed_job_id = keyed_file_job_id(run_id)
        if keyed_file_reference(run_id, tool_request_ref, request_fingerprint) != tool_request_ref:
            raise ValueError("mismatched receipt")
    except ValueError as exc:
        raise HistoryError("invalid retained file receipt") from exc
    return keyed_job_id


def retained_file_dispatch(
    row: dict[str, Any], keyed_job_id: str | None, fields: dict[str, Any],
) -> dict[str, Any]:
    if row.get("dispatch_id") != keyed_job_id or any(
        row.get(key) != fields[key] for key in (
            "kind", "tool_request_ref", "request_fingerprint", "account_ref",
            "workspace_ref", "device_id", "node_ref",
        )
    ):
        raise HistoryError("pc_file_retry_conflict")
    return dict(row)

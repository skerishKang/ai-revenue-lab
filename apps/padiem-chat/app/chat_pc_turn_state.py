"""Shared Chat turn-state decisions for the PC orchestration routes.

The PC lane, the model-first JSON response and the NDJSON stream all derive
their public turn state from the same structured fields so a confirmation
question, an in-progress save, and a failed turn never disagree.
"""
from __future__ import annotations

from typing import Any, Mapping


def orchestration_turn_status(orchestration_data: Any, answer: Any) -> str:
    from .harness_tool_rules import turn_status_fields

    pc_outcome = (
        orchestration_data.get("pc_outcome")
        if isinstance(orchestration_data, Mapping) else None
    )
    if pc_outcome in {"needs_confirmation", "needs_info"}:
        return "needs_confirmation"
    if pc_outcome in {"failed", "forbidden", "plan_incomplete", "stopped"}:
        return "failed"
    return turn_status_fields(answer).get("turn_status", "complete")


def model_first_turn_state(outcome: Any, reason: Any, *,
                           still_pending: bool, no_result_code: str):
    """Closed state values shared by the model-first JSON and stream writers."""
    pending = still_pending or getattr(outcome, "turn_status", None) == "in_progress"
    needs_confirmation = getattr(outcome, "turn_status", None) == "needs_confirmation"
    verdict_failed = bool(getattr(outcome, "failed", False))
    lane_failed = verdict_failed or (
        reason == no_result_code and not pending and not needs_confirmation
    )
    error_code = (
        getattr(outcome, "error_code", None)
        or (no_result_code if lane_failed else None)
    )
    turn_status = (
        "failed" if lane_failed else
        "needs_confirmation" if needs_confirmation else
        "in_progress" if pending else "complete"
    )
    return pending, needs_confirmation, lane_failed, error_code, turn_status



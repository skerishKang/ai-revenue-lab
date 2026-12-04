"""#9422: owner-verified PC tool response when a standby epoch replaced a claim.

No work is submitted or automatically retried. Only the existing authorised
job-status path may call this helper, AFTER owner and dispatch checks.
"""
from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
import time
from typing import Mapping

ENABLED = "PADIEM_MESH_FAILOVER_WIRING"
CODE = "pc_failover_result_unconfirmed"
TEXT = "PC 작업의 결과를 확인하지 못했습니다. 다시 시도해 주세요."
MUTATION = " 다시 하기 전에 실제로 바뀌었는지 먼저 확인해 주세요."


def _time(value) -> float | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except (ValueError, OverflowError):
        return None


def result_for_prior_claim(
    dispatch: Mapping, private: Mapping, *,
    environ: Mapping[str, str] | None = None, clock=time.time,
) -> dict | None:
    env = os.environ if environ is None else environ
    if env.get(ENABLED) != "1" or env.get("MESH_FAILOVER_LOCAL_TARGET") != "oracle":
        return None
    if dispatch.get("state") != "pending" or not dispatch.get("nonce_sha256"):
        return None
    path = env.get("MESH_FAILOVER_STATE_PATH", "").strip()
    if not path:
        return None
    try:
        state = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError):
        return None
    if not isinstance(state, dict) or state.get("schema") != "padiem_mesh_failover/v1":
        return None
    if (state.get("active_target") != "oracle"
            or state.get("route_target") != "oracle"
            or state.get("local_target") != "oracle"
            or state.get("local_can_execute") is not True):
        return None
    epoch = state.get("epoch")
    transition = state.get("epoch_changed_at")
    checked = state.get("ts")
    if (type(epoch) is not int or epoch <= 0
            or type(transition) not in (int, float)
            or type(checked) not in (int, float)):
        return None
    now = clock()
    if not 0 <= now - checked <= 180 or transition <= 0 or transition > checked:  # tier-limit-keep: 1 stale supervisor proof must never authorize a PC command
        return None
    created = _time(dispatch.get("created_at"))
    if created is not None and created >= transition:
        return None
    operation = private.get("job_operation")
    op = operation.get("op") if isinstance(operation, dict) else None
    mutating = (op in {"shell", "write", "edit", "delete", "move", "rename", "desktop"}
                or dispatch.get("kind") in {"command", "desktop"}
                and dispatch.get("read_only") not in (True, 1))
    return {
        "status": "failed",
        "termination": "unconfirmed",
        "exit_code": None,
        "code": CODE,
        "retryable": False,
        "automatic_retry": False,
        "answer": TEXT + (MUTATION if mutating else ""),
        "output": "",
        "output_ref": None,
        "eof": True,
    }

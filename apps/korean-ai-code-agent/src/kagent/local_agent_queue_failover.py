"""#9422: identify pre-epoch PC dispatches without re-executing them.

The existing standby supervisor is authoritative for the epoch and connection.
This is a no-op until the already default-off failover wiring is enabled.
"""
from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
import time

from .local_agent_mesh_failover import DEFAULT_HEARTBEAT_STALE_SECONDS

UNCONFIRMED_READ = "PC 작업의 결과를 확인하지 못했습니다. 다시 시도해 주세요."
UNCONFIRMED_MUTATION = (
    UNCONFIRMED_READ + " 다시 하기 전에 실제로 바뀌었는지 먼저 확인해 주세요."
)
CODE = "pc_failover_result_unconfirmed"


def _timestamp(value: object) -> float | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except (ValueError, OverflowError):
        return None


def active_epoch_change(
    environ: dict[str, str] | None = None,
    *,
    clock=time.time,
) -> float | None:
    env = os.environ if environ is None else environ
    if env.get("PADIEM_MESH_FAILOVER_WIRING") != "1":
        return None
    if env.get("MESH_FAILOVER_LOCAL_TARGET") != "oracle":
        return None
    state_path = env.get("MESH_FAILOVER_STATE_PATH", "").strip()
    if not state_path:
        return None
    try:
        state = json.loads(Path(state_path).read_text(encoding="utf-8"))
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
    stamp = state.get("ts")
    if (type(epoch) is not int or epoch <= 0
            or type(transition) not in (int, float)
            or type(stamp) not in (int, float)):
        return None
    age = clock() - stamp
    if not 0 <= age <= DEFAULT_HEARTBEAT_STALE_SECONDS:
        return None
    if transition > stamp or transition <= 0:
        return None
    return float(transition)


def is_prior_claim(dispatch, environ: dict[str, str] | None = None,
                   *, clock=time.time) -> bool:
    started = active_epoch_change(environ, clock=clock)
    if started is None:
        return False
    created = _timestamp(getattr(dispatch, "created_at", None))
    # An older sender that omitted created_at cannot prove a claimed command
    # was created AFTER the new epoch: fail closed rather than execute it.
    return created is None or created < started


def outcome_text(dispatch) -> str:
    kind = getattr(dispatch, "kind", None)
    # A shell/desktop command warrants the double-execution warning even
    # when its caller claimed it would only read. This is about side effects.
    if kind in ("command", "desktop"):
        return UNCONFIRMED_MUTATION
    if kind == "read" or getattr(dispatch, "read_only", False) is True:
        return UNCONFIRMED_READ
    return UNCONFIRMED_MUTATION

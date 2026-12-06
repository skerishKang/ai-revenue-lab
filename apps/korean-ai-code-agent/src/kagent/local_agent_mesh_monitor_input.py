"""#9422: the independent monitor's verdict as a corroborating input.

Roles, kept apart on purpose:

* The monitor (``scripts/ops/oracle_com2_monitor``) is the outside view. It probes
  the public Chat and Mesh addresses and alerts a human. It never moves anything.
* The failover supervisor is the only authority over route, claim and epoch.

The monitor's persisted state is read here as one more fact for that authority,
only when ``MESH_FAILOVER_MONITOR_STATE_PATH`` names it:

* a CONFIRMED fault of the public Mesh address (the monitor already waited for
  its own consecutive failures) counts as one more unusable observation of the
  primary, so it goes through the same confirmation window and the same ordered
  handoff as any other fault;
* a monitor that is not clearly healthy holds the automatic failback, because
  returning to a primary whose public paths are unproven is the riskier move;
* a missing, unreadable or old verdict is "unknown": it never starts a switch;
* a verdict whose only reasons are about the heartbeat means the public addresses
  answered while the heartbeat channel is silent (``heartbeat_silent``); the
  steadier judgement then waits for a longer silence before it counts a fault.

The monitor alone can never move the route. The state schema is the monitor's own.
"""
from __future__ import annotations

import time
from typing import Callable

from .local_agent_mesh_failover import read_heartbeat

MONITOR_SCHEMA = "padiem_com2_monitor/v1"
# Three of the monitor's own five-minute passes; an older verdict says nothing.
MONITOR_FRESH_SECONDS = 900  # tier-limit-keep: 2 an old verdict must not start or hold a switch

HEALTHY = "healthy"
PENDING = "pending"
FAULT = "fault"
MESH_FAULT = "mesh_fault"
HEARTBEAT_SILENT = "heartbeat_silent"
UNKNOWN = "unknown"


def read_monitor_verdict(
    path: str, *, clock: Callable[[], float] = time.time,
) -> str:
    """One of healthy, pending, fault, mesh_fault, heartbeat_silent or unknown."""
    if not isinstance(path, str) or not path.strip():
        return UNKNOWN
    state = read_heartbeat(path)
    checked = state.get("last_check")
    if (state.get("schema") != MONITOR_SCHEMA
            or type(checked) not in (int, float) or isinstance(checked, bool)):
        return UNKNOWN
    age = clock() - checked
    if not 0 <= age <= MONITOR_FRESH_SECONDS:
        return UNKNOWN
    status = state.get("status")
    if status == HEALTHY:
        return HEALTHY
    if status not in (PENDING, FAULT):
        return UNKNOWN
    reasons = [r.strip() for r in str(state.get("last_error", "")).split(",") if r.strip()]
    # The public addresses answered; only the heartbeat channel is silent.
    if reasons and all(reason.startswith("heartbeat_") for reason in reasons):
        return HEARTBEAT_SILENT
    if status == PENDING:
        return PENDING
    if any(reason.startswith("mesh_") for reason in reasons):
        return MESH_FAULT
    return FAULT


def monitor_inputs(verdict: str) -> tuple[bool, bool]:
    """(counts as a primary fault, holds the automatic failback)."""
    return verdict == MESH_FAULT, verdict != HEALTHY


__all__ = ["monitor_inputs", "read_monitor_verdict"]

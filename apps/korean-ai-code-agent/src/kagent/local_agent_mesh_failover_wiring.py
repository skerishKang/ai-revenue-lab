"""Opt-in consumers of the existing standby failover decision.

No new controller or monitor is created. A missing, malformed or stale decision
must never grant a new claim. Route delivery is disabled unless explicitly
configured, and delegates to the existing forward owner's transport.
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from typing import Any, Callable, Mapping

from .contracts import ContractError
from .local_agent_mesh_failover import (
    ACTIVE_ORACLE,
    DEFAULT_HEARTBEAT_STALE_SECONDS,
    decision_file_claim_gate,
)

WIRING_ENABLED = "PADIEM_MESH_FAILOVER_WIRING"
ROUTE_ENABLED = "PADIEM_MESH_FAILOVER_ROUTE_DELIVERY"
DECISION_SCHEMA = "padiem_mesh_failover/v1"


def _enabled(env: Mapping[str, str], key: str) -> bool:
    raw = str(env.get(key, "")).strip()
    if raw not in ("", "0", "1"):
        raise ContractError(f"{key} must be 0 or 1")
    return raw == "1"


def configured_claim_gate(
    environ: Mapping[str, str],
    *,
    clock: Callable[[], float] = time.time,
) -> Callable[[], bool] | None:
    """Guard NEW claims; the executor resends held results before this gate.

    The route must already point here and the supervisor must have observed
    a connected device. A past or regressed epoch never authorizes execution.

    A host is either the standby (decision file) or the primary (lease file).
    """
    from .local_agent_mesh_primary_lease import LEASE_ENABLED, primary_lease_gate

    primary = _enabled(environ, LEASE_ENABLED)
    standby = _enabled(environ, WIRING_ENABLED)
    if primary and standby:
        raise ContractError("a host is either the standby or the primary, never both")
    if primary:
        return primary_lease_gate(environ, clock=clock)
    if not standby:
        return None
    ordered_delivery = _enabled(environ, ROUTE_ENABLED)
    target = str(environ.get("MESH_FAILOVER_LOCAL_TARGET", "")).strip()
    state_path = str(environ.get("MESH_FAILOVER_STATE_PATH", "")).strip()
    if target != ACTIVE_ORACLE or not state_path:
        raise ContractError("standby claim gate requires local target and state path")

    target_gate = decision_file_claim_gate(state_path, target)
    latest_epoch = 0
    # #9124: every worker of the pool asks this one gate. Comparing with the latest
    # epoch and raising it is one step, so two workers that read the file at nearly
    # the same time can never lower it again.
    epoch_guard = threading.Lock()

    def gate() -> bool:
        nonlocal latest_epoch
        if not target_gate():
            return False
        try:
            with open(state_path, "r", encoding="utf-8") as handle:
                state = json.load(handle)
        except (OSError, ValueError, UnicodeError):
            return False
        if not isinstance(state, dict) or state.get("schema") != DECISION_SCHEMA:
            return False
        epoch = state.get("epoch")
        if type(epoch) is not int or epoch <= 0:
            return False
        with epoch_guard:
            if epoch < latest_epoch:
                return False
            latest_epoch = epoch
        if ordered_delivery:
            if type(state.get("handoff_verified_epoch")) is not int:
                return False
            if state["handoff_verified_epoch"] != epoch:
                return False
            if state.get("handoff_pending") is True:
                return False
        stamp = state.get("ts")
        if type(stamp) not in (int, float):
            return False
        age = clock() - stamp
        if not 0 <= age <= DEFAULT_HEARTBEAT_STALE_SECONDS:
            return False
        return (
            state.get("active_target") == target
            and state.get("route_target") == target
            and state.get("local_target") == target
            and state.get("local_can_execute") is True
        )

    return gate


def configured_route_delivery(
    environ: Mapping[str, str],
    *,
    runner: Callable[..., Any] | None = None,
) -> Callable[[dict[str, Any]], None] | None:
    """Send the persisted route intent to an approved transport executable.

    This runs on the standby, *not* the host that owns the agent's SSH
    forward. The operator-provided executable must deliver the intent to that
    owner, then confirm application. It must be idempotent by epoch. Neither
    credentials nor the supervisor's tunnel arguments are transmitted here.
    """
    if not _enabled(environ, ROUTE_ENABLED):
        return None
    command = str(environ.get("PADIEM_MESH_ROUTE_COMMAND", "")).strip()
    if not command or not os.path.isabs(command):
        raise ContractError("route delivery requires an absolute transport command")
    execute = runner if runner is not None else subprocess.run

    def deliver(state: dict[str, Any]) -> None:
        if not isinstance(state, dict) or state.get("schema") != DECISION_SCHEMA:
            raise ContractError("route delivery decision is invalid")
        target = state.get("route_target")
        epoch = state.get("epoch")
        route = state.get("connection_route")
        if (
            target not in ("oracle", "com2")
            or type(epoch) is not int or epoch <= 0
            or not isinstance(route, dict)
            or route.get("target") != target
        ):
            raise ContractError("route delivery needs a complete route decision")
        request: dict[str, Any] = {"route_target": target, "epoch": epoch}
        if "route_generation" in state:
            # The ordered handoff orders route moves within one epoch by it.
            generation = state["route_generation"]
            if type(generation) is not int or generation < 0:
                raise ContractError("route delivery needs a complete route decision")
            request["route_generation"] = generation
        try:
            result = execute(
                [command], input=json.dumps(request), text=True, capture_output=True,
                timeout=DEFAULT_HEARTBEAT_STALE_SECONDS,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise ContractError("route delivery unavailable") from None
        if result.returncode != 0:
            raise ContractError("route delivery refused")

    return deliver

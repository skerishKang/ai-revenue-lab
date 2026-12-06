"""Opt-in, fail-closed route handoff before committing a claim epoch.

The route-intent epoch is the already committed epoch; it is *not* advanced
until a verified fence, an acknowledged route and a fresh target device probe
all agree. The default-off legacy supervisor is untouched.
"""
from __future__ import annotations

import json
import os
import subprocess
from typing import Any, Callable, Mapping

from .contracts import ContractError

FENCE_COMMAND = "PADIEM_MESH_FENCE_COMMAND"


def configured_fence_check(
    environ: Mapping[str, str],
    *,
    runner: Callable[..., Any] = subprocess.run,
) -> Callable[[str, int], bool]:
    """Independently verify that the previous command owner is fenced.

    Absence of an approved verifier NEVER means that a host is fenced. The
    verifier's exit status is its authoritative acknowledgement; no token,
    host or route arguments are passed on the command line.

    PADIEM_MESH_FENCE_MODE=primary_lease adds the built-in proof from the
    standby's own records (lease expiry for a takeover, the closed standby gate
    for a failback). When an approved command is also configured, BOTH must agree.
    """
    from .local_agent_mesh_primary_lease import (
        FENCE_MODE, FENCE_MODE_PRIMARY_LEASE, lease_expiry_fence,
    )

    mode = str(environ.get(FENCE_MODE, "")).strip()
    if mode not in ("", FENCE_MODE_PRIMARY_LEASE):
        raise ContractError("fence mode must be empty or primary_lease")
    external = _configured_command_fence(environ, runner=runner)
    if mode != FENCE_MODE_PRIMARY_LEASE:
        return external
    state_path = str(environ.get("MESH_FAILOVER_STATE_PATH", "")).strip()
    if not state_path:
        raise ContractError("the primary lease fence needs the decision state path")
    built_in = lease_expiry_fence(state_path)

    def verify_lease(target: str, epoch: int) -> bool:
        return built_in(target, epoch) and (
            not str(environ.get(FENCE_COMMAND, "")).strip() or external(target, epoch)
        )

    return verify_lease


def _configured_command_fence(
    environ: Mapping[str, str],
    *,
    runner: Callable[..., Any] = subprocess.run,
) -> Callable[[str, int], bool]:
    path = str(environ.get(FENCE_COMMAND, "")).strip()
    if not path:
        return lambda _target, _epoch: False
    if not os.path.isabs(path):
        raise ContractError("fencing verifier must have an absolute path")

    def verify(target: str, epoch: int) -> bool:
        if target not in ("com2", "oracle") or type(epoch) is not int or epoch < 1:
            return False
        from .local_agent_mesh_failover import DEFAULT_HEARTBEAT_STALE_SECONDS

        try:
            result = runner(
                [path],
                input=json.dumps({"route_target": target, "epoch": epoch}),
                capture_output=True,
                text=True,
                timeout=DEFAULT_HEARTBEAT_STALE_SECONDS,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        return result.returncode == 0

    return verify


def run_ordered_handoff(supervisor: Any) -> Any:
    """Stage -> verified fence -> apply route -> reconnect -> commit epoch.

    The caller is one existing supervisor timer pass. The next pass reloads
    the acknowledged intent from the same durable decision file; a crash or
    a failed route delivery therefore cannot fabricate a newer claim epoch.
    """
    from .local_agent_mesh_failover import (
        heartbeat_age_seconds,
        read_heartbeat,
    )

    controller = supervisor.controller
    if (type(supervisor.minimum_connected_devices) is not int
            or supervisor.minimum_connected_devices < 1):
        raise ContractError("minimum connected device count must be positive")
    if supervisor.route_delivery is None or supervisor.fence_check is None:
        raise ContractError("ordered handoff requires route and fence verifiers")

    def fenced(target: str, epoch: int) -> bool:
        try:
            return supervisor.fence_check(target, epoch) is True
        except (OSError, ValueError, ContractError, subprocess.TimeoutExpired):
            return False

    previous = read_heartbeat(supervisor.state_path)
    pending_ack = (
        previous.get("handoff_pending") is True
        and previous.get("handoff_route_acked") is True
        and previous.get("handoff_route_target") == controller.route_target
        and previous.get("route_target") == controller.route_target
        and previous.get("epoch") == controller.epoch
    )
    acknowledged = bool(
        pending_ack and fenced(controller.route_target, controller.epoch)
    )
    try:
        connected = supervisor.presence.connected_device_ids()
        if not isinstance(connected, (set, frozenset)):
            connected = frozenset()
    except (OSError, ValueError, ContractError, subprocess.TimeoutExpired):
        connected = frozenset()

    oracle_connected = supervisor.device_id in connected
    oracle_count = len(connected)
    com2_restored = supervisor._com2_restored()
    com2_connected = supervisor._com2_device_connected()
    primary_heartbeat = read_heartbeat(supervisor.heartbeat_path)
    reported = primary_heartbeat.get("connected_device_count")
    if type(reported) is int and reported >= 0:
        com2_count = reported
    else:
        # Existing heartbeat verifies the requested target's presence only.
        com2_count = 1 if com2_connected else 0
    age = heartbeat_age_seconds(supervisor.heartbeat_path, now=supervisor.now())
    judgement = supervisor.judgement_kwargs(com2_restored)

    decision = controller.evaluate(
        com2_restored=com2_restored,
        com2_device_connected=com2_connected,
        oracle_device_connected=oracle_connected,
        com2_heartbeat_age_seconds=age,
        ordered_handoff=True,
        route_acknowledged=acknowledged,
        oracle_connected_count=oracle_count,
        com2_connected_count=com2_count,
        minimum_connected_devices=supervisor.minimum_connected_devices,
        **judgement,
    )
    supervisor._persist(
        decision,
        com2_restored=com2_restored,
        com2_device_connected=com2_connected,
        heartbeat_age=age,
    )
    if decision.events:
        for event in decision.events:
            supervisor._emit(event, decision)
        supervisor._last_events = decision.events

    if not controller.handoff_pending:
        return decision

    current = read_heartbeat(supervisor.state_path)
    if current.get("handoff_route_acked") is True:
        if not fenced(decision.route_target, decision.epoch):
            raise ContractError("old work owner fencing proof expired")
        return decision

    if supervisor.stability:
        from .local_agent_mesh_judgement import delivery_confirmed

        # Judged is not switched: while the primary looks steady, or a planned
        # restart is announced, nothing is applied and nothing moves.
        if not delivery_confirmed(current, supervisor.now()):
            return decision

    # This independent approval MUST prove that the former executor cannot
    # accept a command. An unreachable primary is not itself that proof.
    if not fenced(decision.route_target, decision.epoch):
        raise ContractError("old work owner not confirmed fenced")
    if current.get("active_target") is not None:
        raise ContractError("route intent must close all claim gates")
    if supervisor.stability:
        # Recorded BEFORE the attempt: a route that was tried is no longer "never applied".
        current["handoff_delivery_attempted"] = True
        marker = supervisor.state_path + ".attempt.tmp"
        with open(marker, "w", encoding="utf-8") as handle:
            json.dump(current, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
        os.replace(marker, supervisor.state_path)
    supervisor.route_delivery(current)  # exit 0 must confirm actual application

    # Persist the acknowledgement atomically. A later timer pass must make a
    # NEW presence observation before it can increment the fencing epoch.
    after = read_heartbeat(supervisor.state_path)
    if (after.get("epoch") != decision.epoch
            or after.get("route_target") != decision.route_target
            or after.get("handoff_pending") is not True
            or after.get("active_target") is not None):
        raise ContractError("pending route changed during delivery")
    after["handoff_route_acked"] = True
    temporary = supervisor.state_path + ".route-ack.tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(after, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
    os.replace(temporary, supervisor.state_path)
    return decision

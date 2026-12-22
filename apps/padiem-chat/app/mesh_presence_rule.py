"""The one Mesh presence online rule, shared by display and execution.

This module has no kagent import. The queue service imports Chat modules with
only the queue folder and the linked app package on its path, so anything the
queue reaches must not pull in packages the queue environment does not install.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping

from padiem_ai_core.pc_device_identity import is_pc_device_id

__all__ = [
    "MESH_PRESENCE_MAX_AGE_SECONDS",
    "mesh_presence_connected",
    "mesh_presence_online",
    "presence_online",
]

# The server's own Mesh heartbeat staleness bound (#5462,
# ``kagent.local_agent_mesh_failover.DEFAULT_HEARTBEAT_STALE_SECONDS``). A Mesh
# presence receipt older than this is not liveness: the failover controller
# already stops treating such a heartbeat as proof of execution, so the ONLINE
# projection refuses at exactly the same age.
MESH_PRESENCE_MAX_AGE_SECONDS = 180


def _parse_iso(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed


def _aware(value: Any, field_name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware")
    return value.astimezone(timezone.utc)


def presence_online(row: Any, *, device_id: str, now: datetime) -> bool:
    """The one PC online rule, shared by display and execution.

    A receipt is online only when it names the exact PC, says connected, comes
    from the Mesh-only source (source ``mesh``) with no Broker credential
    generation, and was received inside the one staleness bound. Callers must
    first verify the owner/device against the deployment map. The receipt
    grants nothing by itself.
    """
    if (not is_pc_device_id(device_id) or not isinstance(row, Mapping)
            or row.get("source") != "mesh"
            or row.get("credential_generation") is not None):
        return False
    observed = _parse_iso(row.get("received_at", row.get("observed_at")))
    if (row.get("device_id") != device_id or row.get("connected") is not True
            or observed is None):
        return False
    return 0 <= (_aware(now, "now") - observed).total_seconds() <= MESH_PRESENCE_MAX_AGE_SECONDS


def mesh_presence_online(row: Any, *, device_id: str, now: datetime) -> bool:
    """Backward-compatible name for :func:`presence_online`."""
    return presence_online(row, device_id=device_id, now=now)


def mesh_presence_connected(row: Any, *, device_id: str, now: datetime) -> bool:
    """Display/listing name for the same :func:`presence_online` rule.

    Display must not be more lenient than execution: a Broker receipt or a
    receipt with a credential generation reads offline here too.
    """
    return presence_online(row, device_id=device_id, now=now)

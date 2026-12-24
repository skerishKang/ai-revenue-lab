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
    "JUDGED_BY_HELPER",
    "MESH_PRESENCE_MAX_AGE_SECONDS",
    "choose_presence",
    "freshness_reference",
    "judged_by_helper",
    "mesh_presence_connected",
    "mesh_presence_online",
    "presence_online",
]

# The server's own Mesh heartbeat staleness bound (#5462,
# ``kagent.local_agent_mesh_failover.DEFAULT_HEARTBEAT_STALE_SECONDS``). A Mesh
# presence receipt older than this is not liveness: the failover controller
# already stops treating such a heartbeat as proof of execution, so the ONLINE
# projection refuses at exactly the same age.
#
# The helper's own requests are judged with the same number. An idle helper asks about
# every 20 seconds. When one request fails it knocks again at once, and when that fails
# too it rests 60 to 120 seconds, so one restart of Chat or the queue can leave a gap of
# about 150 seconds on a PC that never stopped running. 180 covers that gap; a PC that was
# switched off or fell asleep reads offline after the same three minutes as before.
MESH_PRESENCE_MAX_AGE_SECONDS = 180

#: ``judged_by`` of a row that speaks for the helper's own requests, not the executor's receipt.
JUDGED_BY_HELPER = "helper"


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


def _stamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def judged_by_helper(row: Any) -> bool:
    """Whether this row is the helper's word, so no old-path evidence may overrule it."""
    return isinstance(row, Mapping) and row.get("judged_by") == JUDGED_BY_HELPER


def choose_presence(receipt: Any, *, device_id: str, direct: bool, asked_at: datetime | None,
                    now: datetime) -> Any:
    """The one place that says which of a PC's two records is believed.

    A PC that holds a live direct-path key (``direct``) is judged only by when its helper last
    asked for work or reported on it (``asked_at``): the executor's receipt says that the remote
    management agent answers, which is neither needed for nor proof of the direct path. Every
    other PC keeps its receipt, unchanged. The receipt lends a direct PC only what the helper's
    requests cannot say: the owner accounts, and the last contact when no request is known.
    """
    if not direct:
        return receipt
    known = receipt if isinstance(receipt, Mapping) else {}
    moment = _aware(now, "now")
    asked = None if asked_at is None else min(_aware(asked_at, "asked_at"), moment)
    connected = (asked is not None
                 and (moment - asked).total_seconds() <= MESH_PRESENCE_MAX_AGE_SECONDS)
    return {
        "device_id": device_id,
        "connected": connected,
        "received_at": _stamp(moment if asked is None else asked),
        "credential_generation": None,
        "source": "mesh",
        "last_connected_at": known.get("last_connected_at") if asked is None else _stamp(asked),
        "account_refs": known.get("account_refs"),
        "judged_by": JUDGED_BY_HELPER,
    }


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


def freshness_reference(receipt: Mapping[str, Any], *, requested: datetime,
                        read_at: datetime) -> datetime:
    """The clock the freshness rule measures this receipt against.

    The request's start is earlier than the read: the queue calls in between take
    seconds, and a beat that landed in that gap is newer than the start. Measured
    against the start it reads as a negative age, which the rule refuses. Such a
    receipt is measured against its own time, but only when it was written before
    this read. A receipt newer than the read itself stays a refusal.
    """
    observed = _parse_iso(receipt.get("received_at", receipt.get("observed_at")))
    if observed is not None and requested < observed <= read_at:
        return observed
    return requested


def mesh_presence_online(row: Any, *, device_id: str, now: datetime) -> bool:
    """Backward-compatible name for :func:`presence_online`."""
    return presence_online(row, device_id=device_id, now=now)


def mesh_presence_connected(row: Any, *, device_id: str, now: datetime) -> bool:
    """Display/listing name for the same :func:`presence_online` rule.

    Display must not be more lenient than execution: a Broker receipt or a
    receipt with a credential generation reads offline here too.
    """
    return presence_online(row, device_id=device_id, now=now)

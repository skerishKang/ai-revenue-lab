"""#9422: primary-side claim lease and the matching takeover fence proof.

The standby cannot reach into the primary, and the primary is the one host that
may still be running when the standby decides to take over. "The old owner
stopped accepting new work" therefore has to be enforced BY the old owner, from
information it holds locally. This module is the missing independent fence:

* The standby is the only authority. A grant is DERIVED from the existing
  supervisor decision; no second state machine exists. It names the holder the
  decision allows (the primary, or nobody) together with the decision epoch.
* The grant travels back to the primary as the acknowledgement of the heartbeat
  delivery and is applied to a local lease file. The executor's claim gate reads
  that file on every poll: it opens only while the lease names the primary, the
  epoch never went backwards and the lease is younger than its own duration,
  measured on the primary's clock alone.
* Silence closes the gate. A primary that stops receiving grants stops claiming
  new work by itself, with no inbound path and no clock shared with the standby.
* The standby proves the primary is fenced from its OWN ledger of the last grant
  it issued: the lease has certainly expired once that grant is older than the
  lease, the delivery allowance and a margin.

Trade-off, stated plainly: with the lease on, a standby (or receiver) that stays
unreachable for longer than the lease stops NEW claims on the primary. The
switch is off by default for that reason.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from typing import Any, Callable, Mapping

from .contracts import ContractError
from .local_agent_mesh_failover import (
    ACTIVE_COM2,
    ACTIVE_ORACLE,
    DEFAULT_HEARTBEAT_STALE_SECONDS,
    read_heartbeat,
)

LEASE_ENABLED = "PADIEM_MESH_PRIMARY_LEASE"
LEASE_PATH = "MESH_PRIMARY_LEASE_PATH"
FENCE_MODE = "PADIEM_MESH_FENCE_MODE"
FENCE_MODE_PRIMARY_LEASE = "primary_lease"
DECISION_SCHEMA = "padiem_mesh_failover/v1"
LEASE_SCHEMA = "padiem_mesh_primary_lease/v1"
LEDGER_SCHEMA = "padiem_mesh_primary_grants/v1"

# How long a grant keeps the primary's gate open after the primary applied it.
LEASE_SECONDS = 90  # tier-limit-keep: 2 a lease that outlives the takeover fence lets both hosts claim
# Longest a grant may take to travel from the standby to the primary's lease file.
GRANT_DELIVERY_SECONDS = 30  # tier-limit-keep: 2 the fence proof must outlast the slowest delivery
# Extra wait before the standby calls the primary fenced.
FENCE_MARGIN_SECONDS = 30  # tier-limit-keep: 2 absorbs scheduling jitter between the two hosts
# A lease cannot be configured longer than the standby's own staleness window.
LEASE_CEILING_SECONDS = DEFAULT_HEARTBEAT_STALE_SECONDS  # tier-limit-keep: 2 bounds the lease below the takeover trigger
MAX_GRANT_BYTES = 4096  # tier-limit-keep: 1 a grant is a tiny control record; anything larger is refused unread

if LEASE_SECONDS + GRANT_DELIVERY_SECONDS + FENCE_MARGIN_SECONDS > LEASE_CEILING_SECONDS:
    raise ContractError("the fence proof must finish inside the standby staleness window")


def _enabled(env: Mapping[str, str], key: str) -> bool:
    raw = str(env.get(key, "")).strip()
    if raw not in ("", "0", "1"):
        raise ContractError(f"{key} must be 0 or 1")
    return raw == "1"


def _number(value: Any) -> bool:
    return type(value) in (int, float) and not isinstance(value, bool)


def _write_json(path: str, payload: dict[str, Any]) -> None:
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
    os.replace(temporary, path)


def ledger_path_for(state_path: str) -> str:
    return state_path + ".primary-grants"


def primary_may_hold(decision: Mapping[str, Any]) -> bool:
    """Whether the decision lets the primary claim new work right now.

    Both targets must name the primary, no handoff may be pending and the epoch
    must be a real fencing token. A stale decision is NOT a reason to revoke: a
    stalled supervisor cannot take over either, so the primary keeps working.
    """
    epoch = decision.get("epoch")
    return (
        decision.get("schema") == DECISION_SCHEMA
        and decision.get("active_target") == ACTIVE_COM2
        and decision.get("route_target") == ACTIVE_COM2
        and decision.get("handoff_pending") is not True
        and type(epoch) is int and epoch > 0
    )


def issue_grant(
    state_path: str, *, clock: Callable[[], float] = time.time,
    lease_seconds: int = LEASE_SECONDS,
) -> dict[str, Any]:
    """Standby side: derive the grant from the decision and ledger the issue time."""
    if not isinstance(state_path, str) or not state_path.strip():
        raise ContractError("the decision state path is required")
    if type(lease_seconds) is not int or not 1 <= lease_seconds <= LEASE_CEILING_SECONDS:
        raise ContractError("the lease duration is outside the allowed window")
    decision = read_heartbeat(state_path)
    epoch = decision.get("epoch")
    epoch = epoch if type(epoch) is int and epoch > 0 else 0
    holder = ACTIVE_COM2 if primary_may_hold(decision) else None
    grant = {
        "schema": LEASE_SCHEMA, "holder": holder, "epoch": epoch,
        "lease_seconds": lease_seconds,
    }
    if holder is not None:
        _write_json(ledger_path_for(state_path), {
            "schema": LEDGER_SCHEMA, "last_grant_at": clock(),
            "last_grant_epoch": epoch, "lease_seconds": lease_seconds,
        })
    return grant


def _valid_lease(record: Mapping[str, Any]) -> bool:
    return (
        record.get("schema") == LEASE_SCHEMA
        and record.get("holder") in (ACTIVE_COM2, None)
        and type(record.get("epoch")) is int and record["epoch"] >= 0
        and type(record.get("lease_seconds")) is int
        and 1 <= record["lease_seconds"] <= LEASE_CEILING_SECONDS
    )


def apply_grant(
    lease_path: str, grant: Mapping[str, Any], *,
    clock: Callable[[], float] = time.time,
) -> dict[str, Any]:
    """Primary side: store a grant. A lower epoch than the stored one is refused."""
    if not isinstance(lease_path, str) or not lease_path.strip():
        raise ContractError("the lease path is required")
    if not isinstance(grant, Mapping) or not _valid_lease(grant):
        raise ContractError("the grant is invalid")
    existing = read_heartbeat(lease_path)
    if _valid_lease(existing) and existing["epoch"] > grant["epoch"]:
        raise ContractError("the grant epoch went backwards")
    record = {
        "schema": LEASE_SCHEMA, "holder": grant["holder"], "epoch": grant["epoch"],
        "lease_seconds": grant["lease_seconds"], "applied_at": clock(),
    }
    _write_json(lease_path, record)
    return record


def primary_lease_gate(
    environ: Mapping[str, str], *, clock: Callable[[], float] = time.time,
) -> Callable[[], bool]:
    """Executor claim gate for the primary. Anything unreadable or old is closed."""
    lease_path = str(environ.get(LEASE_PATH, "")).strip()
    if not lease_path:
        raise ContractError("the primary lease needs its lease path")
    latest_epoch = 0
    guard = threading.Lock()

    def gate() -> bool:
        nonlocal latest_epoch
        record = read_heartbeat(lease_path)
        if not _valid_lease(record) or not _number(record.get("applied_at")):
            return False
        with guard:
            if record["epoch"] < latest_epoch:
                return False
            latest_epoch = record["epoch"]
        if record["holder"] != ACTIVE_COM2:
            return False
        age = clock() - record["applied_at"]
        return 0 <= age <= record["lease_seconds"]

    return gate


def lease_expiry_fence(
    state_path: str, *, clock: Callable[[], float] = time.time,
) -> Callable[[str, int], bool]:
    """The previous owner is fenced, proven from the standby's own records.

    Takeover (target is the standby): the primary is fenced once its last lease
    has certainly expired and the decision no longer grants it another. No ledger
    means the lease was never in force, which proves nothing.

    Failback (target is the primary): the previous owner is the standby itself.
    Its executor gate reads the same fresh decision, which must now show the
    handoff pending with nobody entitled to claim. A claim already in flight is
    refused at the gate's recheck after the poll, so nothing new can start there.
    """
    ledger_path = ledger_path_for(state_path)

    def verify(target: str, epoch: int) -> bool:
        if type(epoch) is not int or epoch < 1:
            return False
        if target == ACTIVE_COM2:
            decision = read_heartbeat(state_path)
            stamp = decision.get("ts")
            return (
                decision.get("schema") == DECISION_SCHEMA
                and decision.get("route_target") == ACTIVE_COM2
                and decision.get("handoff_pending") is True
                and decision.get("active_target") is None
                and _number(stamp)
                and 0 <= clock() - stamp <= DEFAULT_HEARTBEAT_STALE_SECONDS
            )
        if target != ACTIVE_ORACLE:
            return False
        if primary_may_hold(read_heartbeat(state_path)):
            return False
        ledger = read_heartbeat(ledger_path)
        issued = ledger.get("last_grant_at")
        duration = ledger.get("lease_seconds")
        if (ledger.get("schema") != LEDGER_SCHEMA or not _number(issued)
                or type(duration) is not int
                or not 1 <= duration <= LEASE_CEILING_SECONDS):
            return False
        elapsed = clock() - issued
        return elapsed >= duration + GRANT_DELIVERY_SECONDS + FENCE_MARGIN_SECONDS

    return verify


def main(argv: list[str] | None = None, environ: Mapping[str, str] | None = None,
         stdin: Any = None) -> int:
    """grant (standby), apply (primary), status (primary). One JSON line out."""
    args = list(sys.argv[1:] if argv is None else argv)
    env = os.environ if environ is None else environ
    source = sys.stdin if stdin is None else stdin
    try:
        if len(args) != 1 or args[0] not in ("grant", "apply", "status"):
            raise ContractError("usage: grant | apply | status")
        if args[0] == "grant":
            result = issue_grant(str(env.get("MESH_FAILOVER_STATE_PATH", "")).strip())
        else:
            lease_path = str(env.get(LEASE_PATH, "")).strip()
            if args[0] == "status":
                record = read_heartbeat(lease_path) if lease_path else {}
                age = (time.time() - record["applied_at"]
                       if _number(record.get("applied_at")) else None)
                result = {"holder": record.get("holder"), "epoch": record.get("epoch"),
                          "age_seconds": age, "valid": _valid_lease(record)}
            else:
                raw = source.read(MAX_GRANT_BYTES + 1)
                if len(raw) > MAX_GRANT_BYTES:
                    raise ContractError("the grant is too large")
                try:
                    grant = json.loads(raw)
                except ValueError:
                    raise ContractError("the grant is not JSON") from None
                result = apply_grant(lease_path, grant)
    except ContractError as exc:
        print(f"primary-lease refused: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


__all__ = [
    "apply_grant", "issue_grant", "lease_expiry_fence", "ledger_path_for",
    "main", "primary_lease_gate", "primary_may_hold",
]


if __name__ == "__main__":
    raise SystemExit(main())

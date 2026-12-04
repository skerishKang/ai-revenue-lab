# Stage 2 (#9422): existing standby failover wiring

This change is code-only and **disabled by default**. Nothing here installs,
restarts, reconfigures, fails over or deploys a production service.

## Existing standby setup

The standby already runs padiem-mesh-failover.timer and
padiem-com2-monitor.timer. **Do not create duplicate timers or controllers.**
The existing supervisor writes a decision containing active_target,
route_target, local_can_execute, epoch, ts and, when routes are configured,
connection_route. The installed code predates current main. The standby has
no confirmed live queue database. Its old runtime's authenticated MeshCentral
device inspection requires httpx, which was not installed in that environment.

## Opt-in behavior

Executor: PADIEM_MESH_FAILOVER_WIRING=0 (or unset) preserves the historical
behavior. Enabling 1 requires the existing MESH_FAILOVER_STATE_PATH and
MESH_FAILOVER_LOCAL_TARGET=oracle. Before a NEW claim, the executor's existing
claim_gate rejects missing/corrupt/stale decisions, decreasing epochs, any
disagreement among active_target/route_target/local_target, or
local_can_execute other than true. Held results still resend BEFORE the gate.

Transport: PADIEM_MESH_FAILOVER_ROUTE_DELIVERY=0 (or unset) is inert.
Enabling 1 requires configured route targets and an absolute
PADIEM_MESH_ROUTE_COMMAND. The existing supervisor first persists its
decision, then invokes that operator-approved executable with only the
route_target and epoch as a JSON object on stdin. No credentials or tunnel
arguments are sent. The executable must deliver intent to the machine that
OWNS the existing SSH forward, apply it idempotently by epoch, reject replayed
epochs, and acknowledge actual application; failures retry on the next tick.

There is **no verified installed route-delivery adapter** or authenticated
transport to the forward owner in the repository. The standby cannot assume
it can initiate a connection into a NAT-bound forward owner. Leave the
route-delivery flag off until that separately approved adapter exists.
This does not yet prove end-to-end automatic takeover.

The route can change before the standby sees a PC. The executor remains closed
until the supervisor observes local_can_execute=true. Queue identity,
primary-side fencing and duplicate-work safety need further end-to-end tests.

## Bring standby to the exact approved main version (NOT EXECUTED)

1. In a separate staging checkout, resolve the approved origin/main full SHA.
   Compare its module blobs with installed files using git hash-object and
   git show. Save existing release SHA/blob identifiers for rollback.
2. Build a **separate candidate release** from that SHA on Linux storage and
   a separate Python virtual environment. Install the applicable local
   packages and httpx explicitly; the code-agent package currently declares
   an empty dependencies list. With the **service interpreter**, import
   kagent.local_agent_mesh_failover,
   kagent.local_agent_oracle_mesh_executor and httpx.
3. Preserve the existing service account, environment files, device identity,
   credentials, monitoring schedule and timer units. Diff each installed
   systemd service against a candidate. Do not overwrite the existing units
   with generic examples. Never print environment-file values.
4. Only in an separately approved maintenance window, select the candidate
   versioned release and restart the **existing** supervisor and executor
   services, leaving both new flags 0. Validate code hashes, health,
   device counts and persisted epoch and target fields.
5. Enable the claim gate separately from the route delivery only after
   transport acknowledgment, queue handoff and rollback drills pass.
   Activation requires a separate approval. None is performed in this PR.

Rollback (proposal only): set both flags to 0, restore the saved installed
release pointer and prior unit configuration, restart the approved services,
and verify monotonic epoch and single active claim owner. Never force
rollbacks by deleting live decisions or held result files.

The example systemd drop-ins document the **existing units**, not new ones.
Their flags remain 0. An existing EnvironmentFile may override Environment;
inspect the effective configuration before any approved activation.

## Data ownership remains out of scope

There is no confirmed standby queue database or live queue service.
Snapshot replication, backup restore, or explicit fail-and-user-retry
strategies are compared in the PR. None is implemented here. A healthy
standby executor alone does not guarantee preservation of in-flight tasks.

## Safety and tests

Tests cover disabled flags, malformed/stale/epoch-regressed state,
route/claim disagreement, absent local PC, failed transport and credential-free
delivery payloads. Existing executor resend-first behavior is preserved.
No production SSH forwarding, service restart, queue write or failover occurs.

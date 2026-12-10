# #9422 — Ordered MeshCentral takeover and dedicated-tunnel migration

Status: **code and design only**. No live server, PC, DNS, Cloudflare, agent,
service, queue or credential changes. Separate CTO approval is required for
installation, activation and failover drills.

## 1. Verified starting point

- The installed agent uses one WebSocket/DNS server name.
- The primary runs a **shared Cloudflare Tunnel** that routes that name to its
  private MeshCentral service. Three unrelated services also depend on that
  same tunnel. A separate Chat tunnel does not host MeshCentral.
- The standby has no installed cloudflared executable, service, config or
  running connector. Its one registered device is currently disconnected.
- The agentserver public-key identity and device-group MeshID match on both
  servers, but the primary has six registered devices and the standby only one.
- Two replicas of the **same tunnel** connected to different MeshCentral
  origins can distribute PC WebSockets between servers. Never run them
  together in this configuration.

## 2. Move the primary MeshCentral ingress to a dedicated tunnel (NOT RUN)

1. Privately inventory the active hostname route, tunnel ingress priority,
   certificate checks, WebSocket counts and unrelated services. Back up
   operator-managed settings outside the repository without exposing IDs,
   tokens, private keys, domain names or endpoint addresses.
2. Create a new **MeshCentral-only primary tunnel**, limited to one private
   MeshCentral TLS service and an explicit deny-by-default catch-all.
   Verify it using an isolated **test hostname**, not the production agent
   hostname. Leave the original shared tunnel intact throughout preparation.
3. In a separate approved maintenance window, stop admission of new PC jobs,
   drain outstanding work, and switch **only the MeshCentral hostname route**
   to the new primary tunnel. Check the route owner, agent-server identity,
   device-group membership and reconnected unique device IDs.
4. Drain the original WebSocket route. Remove **only** its obsolete MeshCentral
   ingress after the new route is confirmed; preserve the other three
   ingresses and the separately operated Chat tunnel. The existing shared
   tunnel service **must not be stopped as a migration shortcut**.
5. **Rollback:** if the new primary dedicated route cannot be verified,
   restore the MeshCentral hostname route to the original shared tunnel,
   restore its one MeshCentral ingress if already removed, confirm old
   connection health, then stop only the new dedicated connector. Do not
   touch the unrelated three ingresses.

**Estimated downtime:** no actual reconnect time has been measured.
Plan an operator-attended maintenance window of roughly **15–30 minutes**.
The intended MeshCentral reconnect interruption may range from **tens of
seconds to several minutes** under favorable conditions, with no guaranteed
upper bound; validate it by a separately approved isolated rehearsal.
The other three services should remain available if the change is limited
to the MeshCentral hostname route.

## 3. Install standby cloudflared, separate tunnel, default STOPPED (NOT RUN)

1. Stage a verified cloudflared release with a distinct least-privilege
   Cloudflare tunnel identity. Store the token/credential under the
   existing secret manager; do not embed it in command arguments, logs or
   GitHub.
2. Prepare a standby-only private MeshCentral ingress and deny fallback.
   Verify agent identity, group, registration, revocations and authorization
   state before any real agent connects. Do not move or open private
   certificate keys; those require a separate security approval.
3. Create a service supervised by existing operations, configured
   **disabled and stopped by default**. Keep production agent DNS pointed
   only to the primary's dedicated route.
4. Use an isolated test endpoint and pre-approved test agent to check the
   standby MeshCentral listener, TLS and group state, without exposing
   production endpoints or running duplicate origins of one tunnel.
5. Configure **two distinct tunnels** under a provably single-active
   Cloudflare hostname selection policy, ideally health-checked
   active/passive routing. Do **not** start two cloudflared replicas
   sharing one tunnel ID but reaching two different MeshCentral servers.

**Failover timing:** standby connector startup, provider routing,
WebSocket disconnect and reconnect can take tens of seconds to minutes.
No measured guarantee exists. A primary that is unreachable cannot be
proven fenced just because a remote stop request fails. Abort automatic
takeover without independent and enforceable fencing.

## 4. Route command and independent fencing adapter

PADIEM_MESH_ROUTE_COMMAND receives only these three fields on stdin:

~~~json
{"route_target":"oracle","epoch":33,"route_generation":1}
~~~

- The example epoch is the **current committed claim epoch**. Route intent
  is distinct from committing the next claim epoch.
- Because the epoch does not move with a route intent, one epoch can carry a
  route to the standby, back and to the standby again. **route_generation**
  grows by one on every route move and never goes back; the route command
  orders intents by it (kagent.local_agent_mesh_route_command).
- **PADIEM_MESH_FENCE_COMMAND** is a new optional absolute-path verifier.
  It consumes a two-field JSON (route_target, epoch) and returns success **only if an
  independently enforced prior-owner claim fence/lease is confirmed**.
  If absent, relative, untrusted, timed out or failed, it refuses to prove
  fencing. The route adapter cannot use a missing heartbeat as proof.
- The route adapter controls a privately configured provider route and
  standby connector. It verifies that **only one MeshCentral origin is
  eligible** and that the provider has actually applied the route.
  It must be idempotent for the same committed epoch and target, reject
  conflicting or stale intents and return code 0 only after application
  is verified. It passes no server/PC addresses, IDs, credentials or keys
  through the JSON interface.
- Nonzero means unknown/failed: no epoch commit or claim. Timeout, route
  overlap, missing standby connector, failed provider health, invalid
  credentials, stale epoch and no fencing proof all fail closed.
  A verified route acknowledgement does **not** prove reconnection.
- Neither command grants queue ownership, installs agents, syncs device
  groups, replays uncertain PC work or updates job receipts.
- A production adapter must **enforce** the old-owner fence for the
  duration of the takeover, not merely run an unprotected check once.
  No provider adapter or independent primary-side fencing authority
  is deployed by this PR. These are mandatory blockers for live activation.

## 5. New ordered, fail-closed code path

Both existing flags, PADIEM_MESH_FAILOVER_WIRING and
PADIEM_MESH_FAILOVER_ROUTE_DELIVERY, remain **0 by default**.
The old disabled-mode behavior and its tests are preserved.
An explicitly configured route-delivery adapter selects the new ordered
handoff path. The opted-in executor claim gate requires a persisted
handoff_verified_epoch equal to the current epoch.

1. Confirm the primary failure (or confirmed primary restoration) using
   the existing consecutive-observation thresholds. Persist the requested
   route with handoff_pending=true and active_target=null, **without
   increasing epoch**.
2. Verify that the old owner cannot accept new work via the independent,
   approved fencing check. Missing or failed proof leaves the route
   unapplied and the epoch unchanged.
3. Apply the requested active-only Cloudflare route via
   PADIEM_MESH_ROUTE_COMMAND and record a durable ack. Nonzero status or
   interrupted application keeps active_target=null and epoch unchanged.
4. On a **subsequent** supervisor observation, recheck fencing and actual
   device presence on the destination MeshCentral. Require the configured
   minimum number of **distinct connected device IDs** and the selected
   requested device; default minimum is **1**, overridable via
   MESH_FAILOVER_MIN_CONNECTED_DEVICES. For failback, require a fresh
   primary heartbeat showing the requested target device connected.
   Existing older primary heartbeats prove only that **one** target;
   a minimum above one requires trustworthy connected_device_count
   evidence from the primary, otherwise no takeover.
5. Only after those checks increase the monotonically persisted claim
   epoch **once**, set active_target to the destination and publish
   handoff_verified_epoch equal to the new epoch. The gate may then
   admit new work. Never auto-replay a result-unconfirmed old command.

The route-ack state persists across separate systemd timer invocations.
The adapter must re-verify the fence before claiming; restart cannot
invent an earlier ACK. The identical ordered sequence applies to failback.

**Deployment guard:** do not enable only one failover flag against an old
unverified decision. Do not enable either in operations until the live
provider route, primary-side enforced fence/lease, device registration
reconciliation, replay fencing and negative reconnection drills have been
separately approved and demonstrated. This PR changes code only, with
deterministic fake adapters and fake device observations for tests.

## 6. Failback and rollback plan (NOT RUN)

1. Block new standby work and reconcile accepted job receipts, already
   completed operations and result-unconfirmed requests.
2. Confirm primary health, authentication, authorization, device-group
   and registration/revocation consistency.
3. Verify the standby claim fence, disable its active route, and make
   the primary dedicated tunnel the **sole active MeshCentral origin**.
   Preserve unrelated shared-tunnel services.
4. Observe primary MeshCentral connection IDs and required device count.
   Require a fresh, verified primary health/connection heartbeat.
5. Commit the **next** fencing epoch to the primary only after route and
   device proof. Any uncertain status leaves the operation closed and
   escalates to manual recovery.

Rollback of primary MeshCentral hostname segregation is independent of
failback claim ownership. Never reset, delete or decrement a production
epoch to force failback.

## 7. CTO approvals still required

- Create a dedicated primary MeshCentral tunnel and move its ingress
  **without stopping** the shared tunnel's three other services.
- Install and protect the standby's distinct cloudflared connector
  (disabled/stopped normally), and define provider-side single-active
  switch/rollback authority and acknowledgements.
- Implement and independently verify old-owner claim fencing/lease,
  including primary-side enforcement when a primary host is unreachable.
- Reconcile standby device registrations, group privileges, revoked agents
  and PC identity to the primary's current source of truth.
- Run isolated failover, device-reconnect, partial-connect, route-ACK
  failure, split-connector and failback drills with preserved receipts.
- Separately approve deployment, maintenance windows, operational
  restart procedures and activation of either opt-in flag.

**No working automatic failover is asserted by unit-test success.**

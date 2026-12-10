# Stage 2 (#9422): existing standby failover wiring

This original stage-2 wiring change was code-only and **disabled by default**.
The subsequently approved standby **source-only release upgrade** and its
execution evidence are recorded below. Both failover switches remain off.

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
route_target, epoch and route_generation as a JSON object on stdin. No
credentials or tunnel arguments are sent. The executable must deliver intent
to the machine that OWNS the existing SSH forward, apply it idempotently per
route generation, reject an older generation, a lower epoch or one generation
naming two routes (kagent.local_agent_mesh_route_command), and acknowledge
actual application; failures retry on the next tick.

There is **no verified installed route-delivery adapter** or authenticated
transport to the forward owner in the repository. The standby cannot assume
it can initiate a connection into a NAT-bound forward owner. Leave the
route-delivery flag off until that separately approved adapter exists.
This does not yet prove end-to-end automatic takeover.

The route can change before the standby sees a PC. The executor remains closed
until the supervisor observes local_can_execute=true. Queue identity,
primary-side fencing and duplicate-work safety need further end-to-end tests.

## Original approved release-upgrade proposal (see executed record below)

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

---

## 2026-12-04 standby version upgrade — approved and applied

This upgrade was approved separately after the read-only temporary checkout.
Only a new versioned source tree, separate virtualenv and two existing service
path overrides were created. The original installed source, existing virtualenv,
secret EnvironmentFiles, persisted decision/epoch, monitor unit and heartbeat
receiver were **not** modified. No actual failover or live job was performed.

**Approved source commit:** f085fdaefd0f3fd72bcac7d75637c1c26925418b.

### Actual launch mechanics and release differences

- The installed executor service's main process is a **waiting Bash wrapper**,
  not an active Python process. Every 15 seconds the wrapper reads the existing
  persisted decision and only replaces itself with the virtualenv executor
  when active_target is oracle and local_can_execute is true.
- The installed supervisor is an existing timer-driven oneshot, launched from
  the existing virtualenv. The independent monitor uses the system Python and
  has **identical source bytes** to the pinned commit; leave it untouched.
- The installed source root is a plain source directory, **not a Git checkout**.
  Hash matching found 79 changed Python modules and 69 newly required modules
  (none removed) relative to the pinned kagent package. See the full,
  repository-relative filename inventory in
  [STANDBY_KAGENT_MODULE_DELTA_9422.md](STANDBY_KAGENT_MODULE_DELTA_9422.md).
- Executor blob: installed a1f6d76e50f2, pinned 3015015da88a.
  Supervisor blob: installed b0e9f9f49197, pinned 914a1d828439.
  Monitor blob: both b82241bb21fb.
- The installed Python virtualenv is **3.11.15**. Its inspected package
  list contains **httpx 0.28.1**, httpcore 1.0.9 and anyio 4.15.1. It lacks
  cryptography; this does not prevent the two requested main module imports,
  but an encrypted snapshot *sender* would need its separately approved
  cryptographic runtime.
- A temporary checkout at the **exact** pinned SHA passed imports for the
  supervisor, executor, claim wiring, queue handoff and httpx with the
  **existing virtualenv**. The optional cryptography import failed.
  The temporary checkout was deleted successfully. This does not validate
  execution, connectivity or a **newly built** candidate virtualenv.

Do not publish the private host paths, host/address, credentials or any
environment-file values. The variables below must be supplied privately from
the verified systemd unit inventory. No example changes an existing env file.

### A. Candidate preparation (executed under approval)

Use a **new versioned release directory**; leave the installed source,
virtualenv and existing waiting wrapper intact. The following commands are
templates for an approved session and **have not been run**.

~~~bash
set -euo pipefail
TARGET_SHA=f085fdaefd0f3fd72bcac7d75637c1c26925418b

# Supply real values only in a private approved shell:
# REPO_URL, RELEASES_ROOT, LEGACY_CLAIM_WRAPPER, LEGACY_VENV_PYTHON
: "$REPO_URL"; : "$RELEASES_ROOT"
: "$LEGACY_CLAIM_WRAPPER"; : "$LEGACY_VENV_PYTHON"
test -n "$REPO_URL" && test -n "$RELEASES_ROOT"
test -f "$LEGACY_CLAIM_WRAPPER" && test -x "$LEGACY_VENV_PYTHON"

candidate="$RELEASES_ROOT/$TARGET_SHA"
test ! -e "$candidate"
mkdir -p "$candidate/repo"
git -C "$candidate/repo" init -q
git -C "$candidate/repo" remote add origin "$REPO_URL"
git -C "$candidate/repo" sparse-checkout init --cone
git -C "$candidate/repo" sparse-checkout set   apps/korean-ai-code-agent packages/padiem-ai-core packages/padiem-control-plane
git -C "$candidate/repo" -c protocol.version=2 fetch   --depth=1 --filter=blob:none --no-tags origin "$TARGET_SHA"
git -C "$candidate/repo" checkout --detach -q "$TARGET_SHA"
test "$(git -C "$candidate/repo" rev-parse HEAD)" = "$TARGET_SHA"

python3.11 -m venv "$candidate/venv"
export PIP_CACHE_DIR="$candidate/pip-cache"
"$candidate/venv/bin/python" -m pip install --no-input 'httpx==0.28.1'
"$candidate/venv/bin/python" -m pip install --no-input --no-deps \
  "$candidate/repo/apps/korean-ai-code-agent"
~~~

If package installation or import checks fail, stop **before any unit change**.
The exact Python version, release permissions, local package imports and
dependency lock need to be verified for the candidate; the existing venv
is never updated in place.

### B. Preserve the existing waiting gate in new, versioned launchers

The installed waiting wrapper hardcodes the **old** virtualenv Python path.
Merely setting PYTHONPATH or copying an executor module would keep running the
old interpreter. Copy the wrapper into the **candidate**, replace exactly its
one executor Python invocation, then set the candidate PYTHONPATH and force
the opt-in controls off. Leave the original wrapper unmodified.

~~~bash
export CANDIDATE="$candidate"
export LEGACY_CLAIM_WRAPPER LEGACY_VENV_PYTHON
python3.11 -B - <<'PY'
import os
from pathlib import Path
import shlex

root = Path(os.environ["CANDIDATE"])
source = root / "repo/apps/korean-ai-code-agent/src"
core = root / "repo/packages/padiem-ai-core"
control = root / "repo/packages/padiem-control-plane"
venv_python = root / "venv/bin/python"
pythonpath = shlex.quote(":".join(map(str, (source, core, control))))
installed_wrapper = Path(os.environ["LEGACY_CLAIM_WRAPPER"])
text = installed_wrapper.read_text(encoding="utf-8")
old = ("exec " + os.environ["LEGACY_VENV_PYTHON"]
       + " -m kagent.local_agent_oracle_mesh_executor")
new = ("exec " + shlex.quote(str(venv_python))
       + " -m kagent.local_agent_oracle_mesh_executor")
if text.count(old) != 1 or not text.startswith("#!"):
    raise SystemExit("wrapper_drift: refuse the replacement")
text = text.replace(old, new)
first, sep, rest = text.partition("\n")
if not sep:
    raise SystemExit("wrapper_missing_newline")
text = (first + "\n"
        + "export PYTHONPATH=" + pythonpath + "\n"
        + "export PADIEM_MESH_FAILOVER_WIRING=0\n"
        + "export PADIEM_MESH_FAILOVER_ROUTE_DELIVERY=0\n" + rest)
candidate_wrapper = root / "claim-wait.sh"
candidate_wrapper.write_text(text, encoding="utf-8")
candidate_wrapper.chmod(0o700)

supervisor = root / "failover-start.sh"
supervisor.write_text(
    "#!/usr/bin/env bash\nset -euo pipefail\n"
    + "export PYTHONPATH=" + pythonpath + "\n"
    + "export PADIEM_MESH_FAILOVER_ROUTE_DELIVERY=0\n"
    + "export PADIEM_MESH_FAILOVER_WIRING=0\n"
    + "exec " + shlex.quote(str(venv_python))
    + " -m kagent.local_agent_mesh_failover\n",
    encoding="utf-8",
)
supervisor.chmod(0o700)
PY

bash -n "$candidate/claim-wait.sh" "$candidate/failover-start.sh"
candidate_source="$candidate/repo/apps/korean-ai-code-agent/src"
candidate_paths="$candidate_source:$candidate/repo/packages/padiem-ai-core:$candidate/repo/packages/padiem-control-plane"
PYTHONPATH="$candidate_paths" PYTHONDONTWRITEBYTECODE=1 \
  "$candidate/venv/bin/python" -B -c \
  'import kagent.local_agent_mesh_failover, kagent.local_agent_oracle_mesh_executor, kagent.local_agent_mesh_failover_wiring, kagent.local_agent_queue_failover'
~~~

**Do not run the waiting wrapper as a smoke test.** It would enter its
real infinite polling loop and may launch the live executor if the state
changes. Validate its Bash syntax and the imported modules only.

### C. Go/no-go check before the proposed service-path switch

Use private paths for the **existing** decision and received heartbeat
files and the existing configured stale limit (normally 180 seconds). Stop
if the primary is not the active/route target, the local executor is
eligible to run, or the heartbeat is stale. Do not reset state, epoch,
heartbeat, alarm counts or secret environment files.

~~~bash
: "$STANDBY_DECISION_FILE"; : "$STANDBY_HEARTBEAT_FILE"
: "$STANDBY_HEARTBEAT_STALE_SECONDS"
export STANDBY_DECISION_FILE STANDBY_HEARTBEAT_FILE
export STANDBY_HEARTBEAT_STALE_SECONDS
python3.11 -B - <<'PY'
import json, os, time
from pathlib import Path
state = json.loads(
    Path(os.environ["STANDBY_DECISION_FILE"]).read_text(encoding="utf-8"))
heartbeat = Path(os.environ["STANDBY_HEARTBEAT_FILE"])
limit = int(os.environ["STANDBY_HEARTBEAT_STALE_SECONDS"])
if not (state.get("active_target") == "com2"
        and state.get("route_target") == "com2"
        and state.get("local_can_execute") is False
        and heartbeat.is_file()
        and 0 <= time.time() - heartbeat.stat().st_mtime < limit):
    raise SystemExit("standby_preflight_not_safe")
print("STANDBY_PREFLIGHT=PASS")
PY
~~~

No change is authorized if this guard fails or the monitoring/heartbeat
receiver is unhealthy.

### D. Switch **service paths only**, never the secret env files

Only **after** separate deployment approval, register versioned launcher
paths as drop-ins for the two existing services. The source directory and
old virtualenv stay on disk. Ensure the candidate path has no whitespace
(systemd ExecStart is a command line), and supply SYSTEMD_UNIT_DIR privately
from the installed unit inventory.

~~~bash
: "$SYSTEMD_UNIT_DIR"
test -n "$SYSTEMD_UNIT_DIR"
case "$candidate" in *" "*|*'	'*) echo "candidate_path_refused"; exit 2;; esac

exec_drop="$SYSTEMD_UNIT_DIR/padiem-oracle-mesh-executor.service.d/90-pinned-release.conf"
super_drop="$SYSTEMD_UNIT_DIR/padiem-mesh-failover.service.d/90-pinned-release.conf"
test ! -e "$exec_drop" && test ! -e "$super_drop"

# Stage exactly the two permitted service-path overrides in the versioned
# candidate before stopping the periodic controller.
exec_cfg="$candidate/padiem-oracle-mesh-executor-90.conf"
super_cfg="$candidate/padiem-mesh-failover-90.conf"
printf '[Service]\nWorkingDirectory=%s\nExecStart=\nExecStart=%s\n' \
  "$candidate_source" "$candidate/claim-wait.sh" > "$exec_cfg"
printf '[Service]\nWorkingDirectory=%s\nExecStart=\nExecStart=%s\n' \
  "$candidate_source" "$candidate/failover-start.sh" > "$super_cfg"

# Do not pause the independent monitor or the heartbeat SSH receiver.
sudo -n systemctl stop padiem-mesh-failover.timer
sudo -n install -d -m 0755 "$(dirname "$exec_drop")" "$(dirname "$super_drop")"
sudo -n install -m 0644 "$exec_cfg" "$exec_drop"
sudo -n install -m 0644 "$super_cfg" "$super_drop"
sudo -n systemctl daemon-reload
sudo -n systemctl restart padiem-oracle-mesh-executor.service
sudo -n systemctl start padiem-mesh-failover.service
sudo -n systemctl start padiem-mesh-failover.timer
sudo systemctl is-active --quiet padiem-oracle-mesh-executor.service
sudo systemctl is-active --quiet padiem-mesh-failover.timer
sudo systemctl is-active --quiet padiem-com2-monitor.timer
~~~

The unit EnvironmentFile entries are inherited **unchanged**.
The versioned scripts export PYTHONPATH and the explicit zero-valued flags
after systemd reads those files. The independent monitor already matches
the pinned commit, so **do not restart** its service or timer. The existing
heartbeat SSH receiver must also remain untouched.

Do not claim readiness solely from systemd active status: the executor
service is expected to be the waiting wrapper while the primary is healthy.
After the switch, verify service ExecStart/WorkingDirectory, a new successful
supervisor oneshot, persisted epoch and targets, heartbeat age, and the
unchanged monitor health. Never run an actual PC command during this stage.

### E. Proposed immediate rollback — keep the old release intact

If the new import, unit start, heartbeat age or decision checks fail,
restore the original service paths by **disabling only the two new drop-ins**.
The original service definitions, installed source, virtualenv and
EnvironmentFile are still present. Do not delete or restore old decision
state; epoch must remain monotonic.

~~~bash
sudo systemctl stop padiem-mesh-failover.timer
if test -f "$exec_drop"; then
  sudo mv "$exec_drop" "$exec_drop.disabled"
fi
if test -f "$super_drop"; then
  sudo mv "$super_drop" "$super_drop.disabled"
fi
sudo systemctl daemon-reload
sudo systemctl restart padiem-oracle-mesh-executor.service
sudo systemctl start padiem-mesh-failover.service
sudo systemctl start padiem-mesh-failover.timer
sudo systemctl is-active --quiet padiem-oracle-mesh-executor.service
sudo systemctl is-active --quiet padiem-mesh-failover.timer
sudo systemctl is-active --quiet padiem-com2-monitor.timer
~~~

Use an approved maintenance window with an independent operator ready to
abort. These rollback commands were **not** executed: the approved release switch
passed its postchecks. They remain the tested logical reverse of the two
overrides, with the original service definitions and source still intact.

### F. Disruption and false-failover controls

| Component | Expected disruption if the proposed procedure is approved | Control |
| --- | --- | --- |
| Heartbeat SSH receiver | **None**: no receiver/SSH service change | Check received heartbeat age before and after |
| Monitor | **None**: deployed monitor code already matches pinned main; no restart | Leave the existing 5-minute timer and persisted alarm state untouched |
| Supervisor | 1-minute timer intentionally paused during the drop-in switch; possible missed decision pass | Check primary healthy and age below configured stale limit; keep the pause short and restart timer even on rollback |
| Waiting executor | Shell wrapper restarts; it normally sleeps for 15-second intervals | Preserve the original wait condition; do not run the executor directly as a smoke test |
| Claim/route | Both optional wiring switches remain **off** | Do not activate route transport, queue handoff or new-claim authority in this upgrade |

The reference supervisor's defaults are a **180-second** stale heartbeat
and **two consecutive** fault confirmations. The monitor separately
uses a stale heartbeat check and **two consecutive failed observations**
on its existing 5-minute timer; these are not the same decision loop.
Actual configuration may override the defaults.

A paused supervisor is not proof of a failed primary, but a heartbeat that
becomes genuinely stale during the pause can affect the next decision.
A lengthy pause delays legitimate failover; an unverified heartbeat can
produce an incorrect fault assumption. Abort rather than editing the
heartbeat, state or failure counter. Keep the independent monitor and
heartbeat receiver running at all times.

**Gate for the later approval:** versioned candidate import, dependency
inventory, waiting-wrapper parity, unit override diff, read-only device
visibility, persisted epoch stability, healthy heartbeat, exact rollback
and double-claim prevention must all be checked. This completed source upgrade is **not** a queue recovery or live failover
rehearsal. Both opt-in failover switches remain disabled.

### G. Approved execution evidence (2026-12-04, KST)

| Event | Actual time/result |
| --- | --- |
| Initial guarded preflight | 21:42:44: heartbeat 36.1 seconds old; epoch 33, primary active/route, standby execution false, timers active |
| Candidate source and new virtualenv | 21:43:39–21:44:13: exact pinned SHA; Python 3.11.15, httpx 0.28.1, code-agent package; four imports passed |
| Candidate launchers and default-off assertions | 21:46:23: original waiting control flow preserved; both opt-in flags explicitly 0 in each launcher |
| Immediate pre-cutover guard | 21:49:53: heartbeat 34.0 seconds old; epoch 33, primary route/claim, standby execution false |
| Supervisor timer stopped | 21:49:53 |
| Executor service restarted onto candidate launcher | 21:49:55 |
| New supervisor one-pass completed | 21:50:00; successful |
| Supervisor timer resumed | 21:50:00; **6.4 seconds** paused |
| Immediate state/heartbeat | Epoch 33; primary claim and route retained; standby execution false; heartbeat 40.4 seconds old; secret EnvironmentFile metadata unchanged |
| Subsequent supervisor timer tick | 21:52:00; successful, epoch 33 |
| Subsequent monitor timer tick | 21:51:28; **healthy**, consecutive failures 0 |
| Primary PC connector inventory | Read-only device availability check succeeded |
| Rollback | **Not required / not executed** |

**Preflight correction:** a first safeguarded cutover attempt stopped
*before* changing units or stopping timers because the monitor's protected
EnvironmentFile did not grant read permission. The successful cutover
compared filesystem metadata (size, modification nanoseconds, inode and
mode) rather than reading any secret values. The metadata was unchanged
after the unit reload and restart. No environment file was edited.

**Exact applied command differences from the earlier proposal:**
- The checkout was built with Git init + cone sparse-checkout + pinned
  filtered fetch rather than a full clone; the checked HEAD exactly
  matched the approved SHA.
- The candidate Python package was installed with --no-deps after
  installing the necessary httpx dependency, instead of modifying the
  existing virtualenv.
- The two new launcher scripts each explicitly export **both** failover
  switches as 0.
- The two drop-in fragments were staged inside the versioned candidate
  and installed with noninteractive sudo install, not piped through tee.
- The stop/restart/one-pass/resume sequence ran as one guarded SSH command
  with automatic drop-in disable/rollback on failure; all operational
  checks passed, so the rollback branch was not run.
- The independent monitor unit and heartbeat receiver were never
  restarted. No decision state, epoch or received heartbeat file was
  edited.

**Operational conclusion:** the standby is running the pinned release's
waiting wrapper and supervisor under the new virtualenv and source tree;
it is deliberately **not claiming** the primary's work. This is not
a demonstration that full automatic queue/PC failover is available.


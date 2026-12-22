# COM2 Chat scheduled lane (systemd timer)

The Cloudflare Chat Worker has a source-declared daily cron (`17 3 * * *`): `worker.py`
`Default.scheduled()` runs `run_account_deletion_audit_retention` and
`run_scheduled_automation_source` (the Claw automation tick stays behind its explicit switch).
This folder prepares the COM2 host replacement — `oneshot` services run by `systemd` timers —
without installing, starting or enabling anything.

**Status: package only.** Nothing here runs on a host until the CTO applies it, and applying it
never starts the timer.

## Reuse, not a second scheduler

| Piece | Source |
| --- | --- |
| The tick itself | `python -m app.local_cron --once` (`apps/padiem-chat/app/local_cron.py`), started by `run-cron.sh` with the instant the script started in `CHAT_CRON_STARTED_AT` |
| Entry gate | `PADIEM_CHAT_CPYTHON_HOST=1` (opened by #6356: the host mode no longer needs `PADIEM_LOCAL_DEV`) |
| Automation switch | `PADIEM_CHAT_AUTOMATION_SCHEDULER_ENABLED` — the same gate `worker.py` reads |
| Config validation | `check_config_cron.py` mirrors `deploy/host-com2/chat/check_config*.py` (booleans only) |
| Injection seam | the `automation_store` / `identity_authority` / `discovery` keywords of `run_scheduled_automation_source` (#6213); the COM2 host will pass its own stores when the P01 transport lands |

The tick reports its honest state instead of pretending to run:

- With the automation switch off: `CHAT_LOCAL_CRON=SKIPPED reason=automation_scheduler_disabled`
  (the same line as before; nothing is opened or called).
- Switch on, no enabled rule: `CHAT_LOCAL_CRON=IDLE reason=no_enabled_rules`; the identity,
  engine, history and push services are not called.
- Switch on, rules due at the observed minute: the existing
  `compose_scheduled_automation_execution` chain runs (same discovery, claim, occurrence_key
  dedup, P01 adapter, history and push) and the line adds only counts:
  `CHAT_LOCAL_CRON=RAN 실행 n·건너뜀 n·실패 n`. No rule id, account or content appears in the
  line or the logs; skipped reasons are logged as bounded code counts only.
- The observed minute is the instant `run-cron.sh` started the tick (`CHAT_CRON_STARTED_AT`,
  truncated to the minute), not the moment Python finished starting. A timer that fires at
  `09:00:58` and a Python process that is ready at `09:01:05` still evaluate the `09:00` rule.
  Missing, empty or malformed values fall back to the wall clock at tick time.
- Minutes the host was down are never replayed: the first observed minute is the tick's own
  start minute. Minutes that pass while the *same* process is still working are queued after the
  round that ran long finishes and evaluated in order, one round per minute; the existing
  `occurrence_key` still decides whether a run already exists (`occurrence_already_exists`).
  The service's `TimeoutStartSec` (`START_TIMEOUT` per profile) bounds the whole process: when it
  expires systemd sends SIGTERM to the unit's control group (then SIGKILL after `TimeoutStopSec`)
  and the oneshot fails, so the minutes not reached yet are not replayed by this tick.
- Enabled rules that are not due at an observed minute are not skips: they are only logged as
  `not_due_at_observed_minute`. With nothing to execute the tick prints
  `CHAT_LOCAL_CRON=IDLE reason=nothing_due`; `RAN` appears only when a rule was due.
- Skip reasons and counts are logged at INFO as `local_automation_tick reasons=<code>=<count> ...`
  on the child's stderr, so the journal shows why a tick skipped (the CLI entry configures that
  level). No rule id, account or content is logged.
- The tick never applies migrations. If the local ledger is behind the migrations directory it
  changes nothing and prints `CHAT_LOCAL_CRON=NOT_CONFIGURED reason=migrations_pending`; the
  connection uses the same `sqlite_settings` writer policy (lock wait included) as the server.
- A revoked owner or withdrawn membership is skipped as `owner_membership_inactive`; a failed
  owner verification is skipped as `owner_verification_failed`; only a rule that itself has no
  owner reference is recorded as `owner_reference_missing` (never recorded as "no owner").
- Without a local data directory (dev/tests) the historical probe is unchanged:
  `CHAT_LOCAL_CRON=NOT_CONFIGURED reason=p01_engine_transport_unbound` or
  `CHAT_LOCAL_CRON=P01_ENGINE_CONNECTED transport=loopback_http`.

## Enabling the scheduled execution (COM2)

Names only — the values stay in the host env file (`/opt/padiem/chat-com2/.env`).

Required for the switch, entry and existing execution chain:

- `PADIEM_CHAT_CPYTHON_HOST`
- `PADIEM_CHAT_AUTOMATION_SCHEDULER_ENABLED` (keep it off until the checks below pass)
- `PADIEM_CHAT_LOCAL_DATA_DIR`
- `PADIEM_CHAT_PUBLIC_BASE_URL`
- `PADIEM_CHAT_SESSION_SECRET`
- `PC_QUEUE_ORIGIN`
- `PADIEM_CHAT_LOCAL_IDENTITY_RPC_ORIGIN`, `PADIEM_CHAT_LOCAL_IDENTITY_RPC_SECRET`
- `PADIEM_CHAT_LOCAL_P01_ENGINE_ORIGIN`, `PADIEM_CHAT_LOCAL_P01_CALLER_ID`,
  `PADIEM_CHAT_LOCAL_P01_ENGINE_CREDENTIAL`

Optional device notifications keep the existing `not_configured` behavior when absent:
`PADIEM_PUSH_VAPID_PRIVATE_KEY`, `PADIEM_PUSH_VAPID_PUBLIC_KEY`, `PADIEM_PUSH_VAPID_SUBJECT`.

Order:

1. Keep the switch off and run `check_config_cron.py`; it prints a stable boolean reason, and any
   missing required scheduler setting is named exactly after `reason=missing:` (comma-separated
   variable names, never values). Fix every named setting; while the switch is still off the next
   expected refusal is `reason=automation_scheduler_disabled`.
2. Apply the reviewed package with `install-cron.sh` (see Install above). Installing never starts
   or enables the timer.
3. Turn `PADIEM_CHAT_AUTOMATION_SCHEDULER_ENABLED` on in the host env file, then run one tick
   manually as a one-shot service — no timer needs to be enabled:
   `sudo systemctl start padiem-chat-cron-com2.service` (oneshot; it runs `check_config_cron.py`
   first, uses the same env file and lock). A direct equivalent is
   `cd /opt/padiem/chat-com2 && venv/bin/python -m app.local_cron --once` (a direct call carries no
   `CHAT_CRON_STARTED_AT`, so its observed minute is the wall clock when the tick starts).
   Confirm the journal shows the expected `CHAT_LOCAL_CRON=` line and exit status 0.
4. Start the timer (`sudo systemctl start padiem-chat-cron-com2.timer`).

To turn it off again, stop the timer first (`sudo systemctl stop padiem-chat-cron-com2.timer`),
and turn `PADIEM_CHAT_AUTOMATION_SCHEDULER_ENABLED` off in the host env file. With the switch off,
`run_once` returns the unchanged `SKIPPED reason=automation_scheduler_disabled` line and makes no
store, identity, engine or push call.

## Files

| File | Purpose |
| --- | --- |
| `profiles/staging.conf`, `profiles/production.conf` | the only difference between the two hosts: app/data root, env file, queue port, unit name |
| `padiem-chat-cron.service.template`, `padiem-chat-cron.timer.template` | systemd templates, rendered by the installer |
| `run-cron.sh` | one tick with an overlap lock (`flock -n`), START/END journal markers and the start instant it hands the tick as `CHAT_CRON_STARTED_AT` |
| `check_config_cron.py` | `ExecCondition`: fails closed when the profile or env shape is wrong |
| `install-cron.sh` | dry-run by default; `--apply` writes units and copies the scripts. Never starts or enables |
| `status-cron.sh` | read-only timer/service/last-tick status |
| `cron.env.example` | names only; the values live in the host env file |
| `cron_parity.json` | the Worker-task ↔ timer-job manifest the parity test reads (automation tick and expired-purge/retention jobs) |

## Profiles

| | staging | production |
| --- | --- | --- |
| Unit | `padiem-chat-cron-staging` | `padiem-chat-cron-com2` |
| App root | `/opt/padiem/chat-staging` | `/opt/padiem/chat-com2` |
| Data root | `/mnt/d/padiem/chat-staging` | `/mnt/d/padiem/chat-com2` |
| Env file | `/opt/padiem/chat-staging/.env` | `/opt/padiem/chat-com2/.env` |
| Queue | `http://127.0.0.1:8830` (staging queue) | `http://127.0.0.1:8797` (COM2 queue) |

The staging timer must never point at the production data root or the 8797 queue;
`check_config_cron.py` refuses both, and so does the production profile in reverse.

## Schedule

`wrangler.toml` declares the daily retention cron `[triggers] crons = ["17 3 * * *"]`. The
deployed trigger remains dashboard-owned and is confirmed at cutover, so this package does not
copy or guess the deployed period: `CRON_SCHEDULE` must be supplied at install time and must equal
the deployed trigger read from the dashboard at cutover. Without it the installer refuses:
`CRON_INSTALL=REFUSED reason=CRON_SCHEDULE_REQUIRED`.

A staging timer may run faster than production; only the production value has to match Cloudflare.

Cloudflare cron expressions are UTC. The timer therefore carries `Timezone=UTC`, so the expression
copied from the dashboard keeps the same wall clock instead of shifting by the host's KST offset
(+9h). `Timezone=` needs systemd ≥ 240 (Ubuntu 20.04+). `cron_parity.json` keeps the Worker's
scheduled lane and this package 1:1, and `.github/tests/test_com2_cron_parity_261031.py` fails when
they drift.

## Overlap

Two different overlaps exist and only one is prevented locally:

| Overlap | Prevention |
| --- | --- |
| A COM2 tick still running when the next one fires | `run-cron.sh` takes `flock -n` on `/run/padiem-chat-cron/<profile>.lock` and exits 0 with `CHAT_CRON_RUN=SKIPPED reason=previous_run_active`. `Type=oneshot` is the second guard: systemd will not start the same unit twice. The minutes the running process passed through are picked up inside that same process after its current round finishes, so the skipped timer fire does not drop them |
| A Cloudflare tick running while the COM2 timer ticks | **not preventable by this package.** Order of operations below is the only guarantee |

## Cutover order (no double tick)

1. **Cloudflare side off.** `wrangler.toml` declares the daily retention cron and the automation
   flag is false, so there are two independent levers and both are checked:
   - Worker variable `PADIEM_CHAT_AUTOMATION_SCHEDULER_ENABLED` is absent or `false` — the scheduled
     handler returns before it touches automation storage. In source the flag is commented out
     (`wrangler.toml` `[vars]`), so read the **deployed** value, do not assume it.
   - the dashboard cron trigger is removed/disabled by the owner of the Cloudflare account.
   Confirmation: no new `claw_runs` / `claw_occurrences` rows attributable to the Worker for one
   observation window (10 minutes), plus the deployed flag readback.
2. **COM2 timer on.** `sudo systemctl start padiem-chat-cron-<profile>.timer` (the installer never
   enables or starts it). Confirmation: `status-cron.sh` shows the timer active and the journal
   shows one `CHAT_CRON_TICK=START` → `CHAT_CRON_TICK=END status=0` pair with a `CHAT_LOCAL_CRON=`
   marker.
3. **Rollback.** `sudo systemctl stop padiem-chat-cron-<profile>.timer` first, then restore the
   Cloudflare trigger and the Worker flag by the normal reviewed deploy. Never restore Cloudflare
   while the COM2 timer is still active.

`status-cron.sh` never changes state; it prints the timer state, the service state and the last
journal lines so both sides of step 1 and 2 can be recorded as evidence.

## Install (not performed by this package)

```bash
sudo bash deploy/host-com2/cron/install-cron.sh --profile staging \
  --schedule '*-*-* *:00/15:00' --dry-run
sudo bash deploy/host-com2/cron/install-cron.sh --profile staging \
  --schedule '*-*-* *:00/15:00' --apply
```

`--apply` writes `/etc/systemd/system/padiem-chat-cron-<profile>.{service,timer}`, copies
`run-cron.sh` / `check_config_cron.py` / `status-cron.sh` into the app root, and runs
`daemon-reload`. It never starts, never enables, never touches Cloudflare, and never edits the env
file it references.

## The expired_purge job (COM2-only, not installed)

`expired_purge` is the second timer job in `cron_parity.json`. Its own `app.expired_purge` entry is
COM2-only (`com2_only_entries`) — `worker.py` declares no scheduled handler for it — while its
`run-expired-purge.sh` also runs `app.retention_purge`, the COM2 replacement for the Worker's daily
account-deletion audit-retention handler. Its unit name comes from the profile's own
`PURGE_UNIT_NAME` (`padiem-chat-expired-purge-staging` / `padiem-chat-expired-purge-com2`),
rendered from the same templates and the same UTC `CRON_SCHEDULE` rule as the automation tick.

| Piece | Source |
| --- | --- |
| The pass itself | `python -m app.expired_purge --once` (`apps/padiem-chat/app/expired_purge.py`) |
| Entry gate | the same CPython-host contract as `app.local_cron` (`PADIEM_CHAT_CPYTHON_HOST=1`, or `PADIEM_LOCAL_DEV=1` for a dev host) |
| What it sheds | one bounded batch (default 1000 rows, `PADIEM_CHAT_EXPIRED_PURGE_BATCH`) of expired one-shot rows per target table, past a grace period (default 7 days, `PADIEM_CHAT_EXPIRED_PURGE_GRACE_DAYS`) |
| Output | `CHAT_EXPIRED_PURGE=ok|dry_run detail={<table>: <rows>}` — table names and row counts only, never row content or identifiers |

**Status: not installed.** The templates, the `run-expired-purge.sh` lock wrapper and the installer
render lines exist so the COM2 lane can later install them; nothing here has been applied, started
or enabled on any host. See `docs/operations/EXPIRED_PURGE_20261103.md` for the survey behind the
target list and the install order.

## Not done here

- No install, no start, no enable on any host.
- No Cloudflare change (the trigger and the Worker flag are read-only facts for this package).
- No new engine, table or migration: the tick reuses `compose_scheduled_automation_execution`,
  the existing P01 engine transport and the existing history/push stores.
- No new scheduler logic: the timer only calls the existing `app.local_cron` entry.
- The expired_purge timer is not enabled either: the job is packaged for the COM2 lane to install.

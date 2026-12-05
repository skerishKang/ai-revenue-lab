# #9378 — COM2 server health notices for Chat and Lovetree

Status: code and package only. This change does not install, start or enable
anything, and sends no notice. Installation waits until the Lovetree health
response carries `status` and the CTO approves.

## What runs

One oneshot checker (`deploy/host-com2/chat/health.py`, installed to
`/opt/padiem/chat-com2/health.py`) runs from the existing five-minute timer.

| Site | Default | URL | Healthy body |
| --- | --- | --- | --- |
| Chat | on | `http://127.0.0.1:8798/health` | `{"status":"ok"}` with HTTP 200 |
| Lovetree | **off** | `http://127.0.0.1:8790/healthz` | `{"status":"ok"}` with HTTP 200 |

The unit's default `ExecStart` names the Chat target only. Lovetree is checked
— and can alert — only when `/etc/padiem/com2-health.env` sets
`PADIEM_HEALTH_TARGET_LOVETREE=http://127.0.0.1:8790/healthz`. Without the
switch the checker makes no Lovetree request and sends no Lovetree notice, even
though `PADIEM_OPS_NOTIFY_KEY_LOVETREE` already exists in the environment.

The deployment readiness probes (`deploy/host-com2/deploy_from_main.sh` calling
`health.py --url`) keep their original meaning: `--url` alone is a pure read.
It prints the legacy verdict line, writes no state file and sends no notice.

## Alert policy

- Three consecutive failures (15 minutes at the five-minute cadence) send one
  `server_health_down` notice per site.
- A recovery after that sends one `server_health_recovered` notice.
- While a site stays down, another notice is sent at most once every six hours.
- A notice that cannot be sent is retried on later runs with the same notice
  id; the ingress outbox deduplicates it.
- A notice failure never changes the health verdict or the exit code, and a
  missing key only means "no notice".
- If the state file cannot be written, the check still runs; without stored
  state no boundary can be reached, so nothing is sent and the journal keeps
  the verdict.

The notice body carries exactly `site`, `kind`, `audience`, `title`,
`source_id`. The title is a fixed Korean label, the source id is derived from
the site, kind and episode start, and no URL path, folder, key, host name or
person is included.

## State

`StateDirectory=padiem-chat-com2-health` creates
`/var/lib/padiem-chat-com2-health` owned by the service user `padiem-chat`;
the checker writes `state.json` there with an atomic replace. The file holds
one entry per site: failure count, up/down, episode start, last alert time and
a pending notice id. A corrupt file is treated as empty.

## Environment file

The service reads one operator-owned file, `/etc/padiem/com2-health.env`
(root:root, mode 0600). It holds only the names this checker uses:

- `PADIEM_OPS_NOTIFY_KEY_CHAT` — **new key name; not created by this change.**
  It must be set with the same value in the production Chat ingress
  environment and in this file. Until it exists, the Chat check runs and
  records `ALERT=no_key`.
- `PADIEM_OPS_NOTIFY_KEY_LOVETREE` — existing name, reused for the Lovetree
  site; the same value must also exist in the Chat ingress environment.
- `PADIEM_HEALTH_TARGET_LOVETREE` — optional Lovetree switch (see above).
- `PADIEM_OPS_NOTIFY_URL` — optional override of the notice address. Default
  `https://chat.padiem.net/api/ops/notify-event`. Only `https`, or loopback
  `http` for tests, is accepted.

The Chat runtime environment `/opt/padiem/chat-com2/.env` is **not** read by
this service. The installer never creates or rewrites
`/etc/padiem/com2-health.env`; the CTO creates it with the values.

## Chat side

The ingress `/api/ops/notify-event` now includes the kinds
`server_health_down` and `server_health_recovered` and the site `chat` (key
`PADIEM_OPS_NOTIFY_KEY_CHAT`). Server-health kinds are accepted for `chat` and
`lovetree` only, and the `chat` site carries only those kinds. The existing
title (80 characters), printable-character and source-id
(`[A-Za-z0-9_-]{1,128}`) rules are unchanged. The ops link for the `chat` site
is `https://chat.padiem.net/admin#ops-inbox`.

Delivery is the existing outbox: the inbound event is stored, then sent to the
configured channels (Telegram, Discord, e-mail) with per-channel receipts and
retries; the admin view is Chat's `/admin#ops-inbox`.

## Automatic installation on the next release

`deploy/chat-release/release_chat.ps1` runs
`deploy/host-com2/deploy_from_main.sh`, whose `deploy_chat()` calls
`bash deploy/host-com2/chat/install.sh --apply`. That installer already copies
`health.py` and the unit files and runs `daemon-reload`; it never starts or
enables units. So the next release can update this unit without a separate
manual step.

Even when that happens automatically:

- the default unit checks Chat only, so no Lovetree request happens before the
  switch is set and no false "Lovetree down" notice can fire;
- no environment file is created by the installer, so the Chat runtime `.env`
  is not read and no key value is exposed; with no key file the checker only
  records `ALERT=no_key`;
- the readiness probe path (`--url`) stays a pure read with no state and no
  notice.

## Install (not performed here)

1. Merge and deploy the Chat ingress change; confirm a service-key POST with a
   `server_health_down` body is accepted (a test key is fine).
2. Wait until the Lovetree `/healthz` response includes `status`. Only then
   create `/etc/padiem/com2-health.env` (0600 root:root) with
   `PADIEM_OPS_NOTIFY_KEY_CHAT`, `PADIEM_OPS_NOTIFY_KEY_LOVETREE` and
   `PADIEM_HEALTH_TARGET_LOVETREE=http://127.0.0.1:8790/healthz`.
   The same key values must exist in the Chat ingress environment.
3. Install the reviewed package (`install.sh --apply`, or the next release
   path above). It installs `health.py` and the unit files, never starts or
   enables them.
4. `systemctl daemon-reload` and confirm the timer is active:
   `systemctl list-timers padiem-chat-com2-health.timer`.
5. Read the journal after two ticks:
   `journalctl -u padiem-chat-com2-health.service -n 10`. Each line is
   `CHAT_COM2_HEALTH=PASS|FAIL SITE=… STATUS=… ALERT=…`. With the switch still
   absent, only `SITE=chat` appears.

## Rollback

Restore the previous `health.py` and unit file, `systemctl daemon-reload`, and
optionally remove `/var/lib/padiem-chat-com2-health`. The timer and the Chat
service are untouched. `/etc/padiem/com2-health.env` is operator-owned and is
left in place.

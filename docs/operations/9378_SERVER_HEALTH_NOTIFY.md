# #9378 — COM2 server health notices for Chat and Lovetree

Status: code and package only. This change does not install, start or enable
anything, and sends no notice. Installation waits until the Lovetree health
response carries `status` and the CTO approves.

## What runs

One oneshot checker (`deploy/host-com2/chat/health.py`, installed to
`/opt/padiem/chat-com2/health.py`) checks two loopback targets per timer tick:

| Site | URL | Healthy body |
| --- | --- | --- |
| Chat | `http://127.0.0.1:8798/health` | `{"status":"ok"}` with HTTP 200 |
| Lovetree | `http://127.0.0.1:8790/healthz` | `{"status":"ok"}` with HTTP 200 |

The existing timer `padiem-chat-com2-health.timer` keeps its five-minute
cadence; the unit name and timer are unchanged.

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

## Environment names

The unit reads `EnvironmentFile=-/opt/padiem/chat-com2/.env` (systemd reads it
as root; the checker prints no value).

- `PADIEM_OPS_NOTIFY_KEY_LOVETREE` — existing name, reused for the Lovetree
  site. The same name must exist in the Chat ingress environment.
- `PADIEM_OPS_NOTIFY_KEY_CHAT` — **new key name; not created by this change.**
  It must be set with the same value in the production Chat ingress
  environment and in this host's environment file before the Chat site can
  send. Until it exists, the Chat check runs and records `ALERT=no_key`.
- `PADIEM_OPS_NOTIFY_URL` — optional override of the notice address. Default
  `https://chat.padiem.net/api/ops/notify-event`. Only `https`, or loopback
  `http` for tests, is accepted.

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

## Install (not performed here)

1. Merge and deploy the Chat ingress change; confirm a service-key POST with a
   `server_health_down` body is accepted (a test key is fine).
2. Wait until the Lovetree `/healthz` response includes `status`.
3. Add `PADIEM_OPS_NOTIFY_KEY_CHAT` (and the existing
   `PADIEM_OPS_NOTIFY_KEY_LOVETREE`) to the production Chat environment and to
   `/opt/padiem/chat-com2/.env`; keep mode 0600 root:root.
4. Install the reviewed package: `deploy/host-com2/chat/install.sh --apply`
   installs `health.py` and the unit files; it never starts or enables units.
5. `systemctl daemon-reload` and confirm the timer is active:
   `systemctl list-timers padiem-chat-com2-health.timer`.
6. Read the journal after two ticks:
   `journalctl -u padiem-chat-com2-health.service -n 10`. Each line is
   `CHAT_COM2_HEALTH=PASS|FAIL SITE=… STATUS=… ALERT=…`.
7. To prove delivery, trigger one real alert only with CTO approval; otherwise
   leave the test notice to a later maintenance window.

## Rollback

Restore the previous `health.py` and unit file, `systemctl daemon-reload`, and
optionally remove `/var/lib/padiem-chat-com2-health`. The timer and the Chat
service are untouched.

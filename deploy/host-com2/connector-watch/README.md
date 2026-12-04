# COM2 connector watch (#82)

Owner standard 4: **a stop is known within ten minutes.** The GitHub-side watch
(`.github/workflows/connector-lane-watch.yml`, #6140) reads the lane's status route and
Chat's health from one runner region. This unit watches the two things that exist only
on the executor's own machine, plus a **second vantage** on Chat:

| read | source | why it cannot come from GitHub |
|---|---|---|
| process alive / restarted | `systemctl show ActiveState,NRestarts,ExecMainStatus` | systemd state is host-local |
| watchdog restarts (#6099, exit 87) | the same properties | the exit code is host-local |
| `line_blocked_total` / `line_cleared_total` (#6106) | the executor's own journal line | the counters never leave the process |
| Chat health | `GET http://127.0.0.1:8798/health` from the operations host | the public address answers 403 to this probe |
| queue lane state | `POST http://127.0.0.1:8797/api/claw/connector/mesh-reads/lane-status` + `/health`, when `PC_QUEUE_BACKEND=com2` | the queue binds loopback, so only this host can read it |

After the cutover the queue is the live store. The host then asks it with the same
read-only secret the GitHub-side watch uses, and judges with the **same module**
(`connector_lane_watch.py`, installed beside this script by `install.sh`) so a rule
cannot drift between the two watchers.

Verdict: one `HOST_WATCH=<ok|unknown|stall> ... reasons=...` line in the journal, and a
notification **only when the state word changes**. The notifier reuses the names the
Chat worker already uses (`B66_ALERT_TELEGRAM_BOT_TOKEN` / `_CHAT_ID`,
`B66_ALERT_DISCORD_WEBHOOK_URL`), and can also send one Resend mail with
`B66_ALERT_EMAIL_TO`, `PADIEM_RESEND_API_KEY` and `PADIEM_RESEND_EMAIL_FROM` — all
three are needed, otherwise mail is skipped. With none configured it prints and reports
`HOST_WATCH_NOTIFY=not_configured` — it never claims to have told anybody. When channels
do go out the `HOST_WATCH_NOTIFY=` line names only the channels (`telegram,discord,email`),
never their tokens, keys or addresses. A failed channel never changes the verdict.

Alongside the verdict the watch prints one count line for the refused exchanges in the
same journal window:

```
HOST_WATCH_REFUSALS chat=0 queue=3 unattributed=0 window_minutes=5
```

`chat` and `queue` are the legs the executor named when it asked; `unattributed` is a
refusal printed without a leg, which is what an installed executor older than the field
produces — counted as unknown rather than guessed at, because guessing is how the
2026-10-30 cutover attempt read an edge bot block as a Worker failure. These are counts of
lines in text that was read, so `0` is a real zero, not `unknown`.

Facts that keep the verdict honest:
- `unknown` is not health: an unread counter, an unreadable systemd state, an absent
  health answer are all `unknown`, and `unknown` never becomes `ok`.
- a restart is a stall **only** when the last exit status is 87 (the #6099 watchdog).
  A deploy restart is reported and is not a stop.
- nothing here restarts, writes or claims anything in the lane.

Extra units: `CONNECTOR_WATCH_SERVICES` takes comma-separated `unit` or `unit=address` items; each unit is judged by its ActiveState and its address must answer 200, and it is told only when its own state word changes. Empty (the default) watches nothing extra.

## What it needs before it can tell anyone

A watch that runs is not the same as a watch that can tell somebody. Check these in the
installed `/opt/padiem/connector-watch/.env` (names only here; the values live on the host):

- **Chat health is read from inside the operations host:** `CONNECTOR_WATCH_CHAT_HEALTH_URL=http://127.0.0.1:8798/health`.
  The public hostname answers 403 to this non-browser probe, so a `.env` that still points
  at it reports `chat=unknown reason=chat_health_403` on every run and the state cannot
  become `ok`.
- **It tells somebody only through a notifier channel:** `B66_ALERT_TELEGRAM_BOT_TOKEN` with
  `B66_ALERT_TELEGRAM_CHAT_ID`, and/or `B66_ALERT_DISCORD_WEBHOOK_URL`, and/or mail with
  all of `B66_ALERT_EMAIL_TO`, `PADIEM_RESEND_API_KEY` and `PADIEM_RESEND_EMAIL_FROM`.
  With none of them set it prints the verdict and `HOST_WATCH_NOTIFY=not_configured` and
  tells nobody; the journal is then the only place a stop shows. A mail that fails does
  not stop the other channels and does not change the verdict or exit code.
- **The queue checks are off by default:** `queue`, `pc` and `queue_counts` are read only
  with `PC_QUEUE_BACKEND=com2`, `CONNECTOR_WATCH_READ_SECRET` and
  `CONNECTOR_WATCH_DEVICE_IDS` all set.

This watch cannot see one PC whose agent answers nothing while the executor keeps claiming
and ending its commands (nothing is left unclaimed, so there is no queue age to read). The
executor reports that case itself (#9378): after three failure signs in a row on one PC (a
silent command leaves one or two: the silence, and a sweep of that PC that gets no answer) it
posts one `agent_stall` notice to Chat's `/api/ops/notify-event`, and posts nothing more
until a command on that PC ends some other way than a timeout or no reply. It needs
`PADIEM_OPS_NOTIFY_KEY_PC` in the executor's environment file **and** the same name in
Chat's environment file (the key values must match); without it in the executor nothing is
sent. The address is `PADIEM_MESH_CHAT_ORIGIN`, which defaults to the public Chat address.

## Install (on COM2, WSL2, as root)

```bash
# from a checkout of this repository
cd deploy/host-com2/connector-watch
./install.sh                 # creates the user, installs units, enables the timer
$EDITOR /opt/padiem/connector-watch/.env   # fill the notifier names
systemctl start padiem-connector-watch.service
journalctl -u padiem-connector-watch.service -n 20
```

The installer refuses while the unit is active, and it will not overwrite an existing
`.env`. First run prints `reason=restarts_N_first_observation`: that run sets the
baseline and does not raise a restart verdict.

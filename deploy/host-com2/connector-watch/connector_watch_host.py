#!/usr/bin/env python3
"""#82 on the host: the things only the executor's own machine can see.

The GitHub-side watch (#6140) reads the lane's status route and Chat's health from
one runner region. Two pieces of the owner's monitoring list are not reachable from
there at all:

* whether the executor **process** is alive, restarted, or exited through the #6099
  watchdog — that is systemd's `ActiveState` and `NRestarts`, and they only exist on
  the host;
* the #6106 `line_blocked_total` / `line_cleared_total` counters — they live in the
  executor's own journal line and are never written to a table.

This script reads those three facts from the host, adds one health read taken from a
**second vantage** (COM2 instead of a GitHub runner), and reports a single verdict
line. It reuses the notification channels the product already configures
(`B66_ALERT_TELEGRAM_*` / `B66_ALERT_DISCORD_WEBHOOK_URL`, plus Resend mail through
`B66_ALERT_EMAIL_TO` / `PADIEM_RESEND_API_KEY` / `PADIEM_RESEND_EMAIL_FROM`, the same
names the Chat worker reads); no new service, no new paid resource, and with none of them
configured it prints and stays quiet instead of pretending to have told anyone.

Dedup: the last state is kept in a small state file and a notification is sent only
when the state word changes. A stuck lane therefore says so once, not every ten
minutes.

Every judgement is a state field: systemd properties, a counter that our own executor
prints as `key=value`, an HTTP status. Nothing is decided by searching a log for a
word, and a counter that cannot be read is `None` — which the verdict reports as
UNKNOWN, never as zero.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

EXECUTOR_UNIT = os.environ.get("CONNECTOR_WATCH_EXECUTOR_UNIT", "padiem-oracle-mesh-executor.service")
#: deploy_from_main.sh already judges Chat from this host's loopback and the COM2
#: middleware exempts GET /health from the proof check. The public hostname goes
#: through the edge in front of Chat, which answered 403 to this non-browser probe:
#: the probe was refused, Chat was not. Read the same health the deploy reads.
CHAT_HEALTH_URL = os.environ.get("CONNECTOR_WATCH_CHAT_HEALTH_URL", "http://127.0.0.1:8798/health")
#: After the cutover the queue is the live store, and this timer sits next to it. Both
#: reads are loopback, so this host is the one place that can see the queue at all.
QUEUE_ORIGIN = os.environ.get("CONNECTOR_WATCH_QUEUE_ORIGIN", "http://127.0.0.1:8797").rstrip("/")
QUEUE_BACKEND = os.environ.get("PC_QUEUE_BACKEND", "d1").strip().lower()
READ_SECRET = os.environ.get("CONNECTOR_WATCH_READ_SECRET", "").strip()
DEVICE_IDS = os.environ.get("CONNECTOR_WATCH_DEVICE_IDS", "")
#: Extra units to watch: comma-separated "unit" or "unit=address" items. Empty watches nothing extra.
SERVICES_SPEC = os.environ.get("CONNECTOR_WATCH_SERVICES", "")
#: The same verdict code the GitHub-side watch uses, installed beside this file by
#: install.sh. One implementation of "static queue", "silent PC" and "counts agree".
try:  # pragma: no cover - exercised by the installed layout and by the tests' path
    import connector_lane_watch as lane_watch
except Exception:  # pragma: no cover
    lane_watch = None
STATE_DIR = Path(os.environ.get("CONNECTOR_WATCH_STATE_DIR", "/var/lib/padiem-connector-watch"))
JOURNAL_MINUTES = int(os.environ.get("CONNECTOR_WATCH_JOURNAL_MINUTES", "90"))
REQUEST_TIMEOUT_SECONDS = 20
CHAT_HEALTH_RECHECK_SECONDS = 20  # tier-limit-keep: 3 one re-read past a short restart gap, chat health only
UNKNOWN_RENOTIFY_STREAK = 6  # tier-limit-keep: 3 six ten-minute runs make the one-hour unknown bound
UNKNOWN_RENOTIFY_INTERVAL_SECONDS = 21600  # tier-limit-keep: 3 six hours between unknown reminders, no alert flood
#: The same Resend request the Chat worker sends, kept local: this script is installed
#: on the operations host on its own, so nothing is imported from the Chat app.
RESEND_EMAIL_URL = "https://api.resend.com/emails"
EMAIL_USER_AGENT = "padiem-connector-watch/1.0"
EMAIL_SUBJECT = "[B66] 커넥터 감시 알림"

OK, STALL, UNKNOWN = "ok", "stall", "unknown"
_SEVERITY = {OK: 0, UNKNOWN: 1, STALL: 2}
_COUNTER = re.compile(r"\b(line_blocked_total|line_cleared_total)=(\d{1,9})\b")
#: One refused exchange, as the executor prints it. #5881's cutover proved that the same
#: words covered two servers: an edge bot block looked exactly like a Worker failure. The
#: line now names the leg, and this counts the legs apart. A refusal printed by an
#: executor that predates the field is `unattributed` - never guessed as chat.
_REFUSAL = re.compile(r"oracle-mesh-executor channel refusal:")
_REFUSAL_LEG = re.compile(r"oracle-mesh-executor channel refusal:.*\bleg=(chat|queue)\b")


#: The executor prints this at most once per IDLE_HEARTBEAT_SECONDS while its polls
#: succeed and the lane has nothing: a quiet lane, not a lost counter.
_IDLE_HEARTBEAT = re.compile(r"oracle-mesh-executor poll idle")


def parse_counters(text: str) -> dict[str, int | None]:
    """The last value our own executor printed for each counter, or None.

    The executor prints one structured journal line per completed round
    (`line_blocked_total=N line_cleared_total=M`). These are its own field names, read
    as fields: absence means "not seen", which is reported as None and never as 0.
    """
    latest: dict[str, int | None] = {"line_blocked_total": None, "line_cleared_total": None}
    for match in _COUNTER.finditer(text or ""):
        latest[match.group(1)] = int(match.group(2))
    return latest


def count_refusals(text: str) -> dict[str, int]:
    """How many refusals each leg printed in the read window.

    Unlike the #6106 counters these are counts of lines, so absence is a real zero and not
    "not seen": the same journal text was read, and there were no refusals in it.
    """
    window = text or ""
    total = len(_REFUSAL.findall(window))
    by_leg = {"chat": 0, "queue": 0}
    for match in _REFUSAL_LEG.finditer(window):
        by_leg[match.group(1)] += 1
    by_leg["unattributed"] = max(total - by_leg["chat"] - by_leg["queue"], 0)
    return by_leg


def parse_systemd(props: dict[str, Any]) -> dict[str, Any]:
    """`systemctl show` properties, as the fields the verdict reads."""
    active = props.get("ActiveState")
    restarts = props.get("NRestarts")
    exit_status = props.get("ExecMainStatus")
    return {
        "active": active if isinstance(active, str) else None,
        "restarts": restarts if isinstance(restarts, int) and restarts >= 0 else None,
        "exit_status": exit_status if isinstance(exit_status, int) else None,
    }


def process_verdict(props: dict[str, Any]) -> tuple[str, str]:
    """Is the executor process alive?

    Only systemd's own `ActiveState` answers this. `activating`/`deactivating` are not
    called a stop — a restart in progress is normal after the watchdog exits — and an
    unreadable state is UNKNOWN, because "not seen alive" is not "stopped".
    """
    active = props.get("active")
    if active in ("active", "reloading", "activating", "deactivating"):
        return OK, f"executor_{active}"
    if active in ("failed", "inactive"):
        return STALL, f"executor_{active}"
    return UNKNOWN, "executor_state_unreadable"


def restart_verdict(props: dict[str, Any], previous: dict[str, Any] | None) -> tuple[str, str]:
    """Has the executor been restarted since the last run?"""
    restarts = props.get("restarts")
    if restarts is None:
        return UNKNOWN, "restarts_unreadable"
    before = None
    if isinstance(previous, dict):
        before = previous.get("restarts")
    if isinstance(before, bool) or not isinstance(before, int):
        return OK, f"restarts_{restarts}_first_observation"
    if restarts > before:
        # #6099's watchdog exits with 87 when no channel round completed for five
        # minutes. That restart is the lane having stalled; any other restart is a
        # deploy or an operator action, which is a change worth logging and not a stop.
        if props.get("exit_status") == 87:
            return STALL, f"watchdog_restart_{restarts - before}x"
        return OK, f"restarted_{restarts - before}x_not_watchdog"
    return OK, f"restarts_{restarts}"


def counters_verdict(counters: dict[str, int | None], *, idle_seen: bool = False) -> tuple[str, str]:
    """The #6106 counters, reported as numbers whenever they were seen.

    A missing counter is not a stall — the executor may simply not have completed a
    round in the journal window — so it is UNKNOWN, and the caller keeps it in the
    line for the human reading it.
    """
    blocked = counters.get("line_blocked_total")
    cleared = counters.get("line_cleared_total")
    if blocked is None and cleared is None:
        # The counters are printed only on a round that carried work; an idle poll
        # returns before that line. The bounded idle heartbeat in the same window is
        # the evidence that the lane was asked and was simply empty.
        if idle_seen:
            return OK, "idle_no_work_seen"
        return UNKNOWN, "counters_not_seen"
    # No spaces: this reason rides a single machine-readable line.
    return OK, f"line_blocked={blocked},line_cleared={cleared}"


def health_verdict(status: int | None) -> tuple[str, str]:
    if status == 200:
        return OK, "chat_health_200"
    if isinstance(status, int) and status >= 500:
        return STALL, f"chat_health_{status}"
    return UNKNOWN, f"chat_health_{status if status is not None else 'none'}"


def combine(named: dict[str, tuple[str, str]]) -> tuple[str, list[str]]:
    state = OK
    reasons: list[str] = []
    for name, (verdict, reason) in named.items():
        known = verdict if verdict in _SEVERITY else UNKNOWN
        if _SEVERITY[known] > _SEVERITY[state]:
            state = known
        if known != OK:
            reasons.append(f"{name}={reason}")
    return state, reasons


def _parse_ts(value) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace(" ", "T", 1))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)


def _streak_of(previous: dict) -> int:
    value = previous.get("unknown_streak")
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return 0
    return value


def notification_decision(state: str, previous, *, now: datetime | None = None):
    """Decide notification for one run and return the tracking fields.

    A state change always notifies. An unchanged "unknown" notifies once
    more on the sixth consecutive run; after that reminder it stays quiet
    until six hours have passed since that reminder. The returned
    tracking fields are persisted in the state file by the caller.
    """
    now = now or datetime.now(timezone.utc)
    prev = previous if isinstance(previous, dict) else {}
    changed = state != prev.get("state")
    if state != UNKNOWN:
        return changed, {"unknown_streak": 0, "unknown_since": None,
                         "last_unknown_notify_at": None}
    if prev.get("state") != UNKNOWN:
        return True, {"unknown_streak": 1, "unknown_since": now.isoformat(),
                      "last_unknown_notify_at": None}
    streak = _streak_of(prev) + 1
    since = prev.get("unknown_since") if isinstance(prev.get("unknown_since"), str) else now.isoformat()
    last_raw = prev.get("last_unknown_notify_at") if isinstance(prev.get("last_unknown_notify_at"), str) else None
    last = _parse_ts(last_raw)
    due = streak >= UNKNOWN_RENOTIFY_STREAK and (
        last is None
        or (now - last) >= timedelta(seconds=UNKNOWN_RENOTIFY_INTERVAL_SECONDS))
    tracking = {
        "unknown_streak": streak,
        "unknown_since": since,
        "last_unknown_notify_at": now.isoformat() if due else last_raw,
    }
    return due, tracking


def should_notify(state: str, previous, *, now: datetime | None = None) -> bool:
    return notification_decision(state, previous, now=now)[0]


def _is_loopback_url(url: str) -> bool:
    host = urllib.parse.urlsplit(url).hostname
    return host in {"127.0.0.1", "localhost", "::1"}


def chat_health_url_warning(url: str = CHAT_HEALTH_URL) -> str | None:
    """Warn when the health probe leaves this host: the watch is a local
    loopback contract, so a non-loopback target is almost certainly a
    mis-set environment value. The URL itself is never printed."""
    if _is_loopback_url(url):
        return None
    return "HOST_WATCH_WARN chat_health_url_not_loopback"


# ---- per-service watch -------------------------------------------------
_UNIT_NAME = re.compile(r"[A-Za-z0-9@._:-]{1,128}\.(?:service|timer|socket)")


def parse_services(text: str | None) -> list[dict[str, Any]]:
    """The listed units, one entry per item. A bad item is kept as an entry, never dropped.

    An item is `unit` or `unit=address`; the address is optional. A bad item is named by its
    place in the list (`entry#N`) and by its reason, and is never echoed, so a mistyped
    address is not written to the journal or to a notification.
    """
    entries: list[dict[str, Any]] = []
    seen: set[str] = set()
    for place, raw in enumerate((text or "").split(","), start=1):
        item = raw.strip()
        if not item:
            continue
        unit, _, address = item.partition("=")
        unit, address = unit.strip(), address.strip()
        error = None
        if _UNIT_NAME.fullmatch(unit) is None:
            error = "unit_name_invalid"
        elif unit in seen:
            error = "unit_duplicate"
        elif address and not _is_http_address(address):
            error = "address_invalid"
        if error is not None:
            entries.append({"key": f"entry#{place}", "unit": None, "url": None, "error": error})
            continue
        seen.add(unit)
        entries.append({"key": unit, "unit": unit, "url": address or None, "error": None})
    return entries


def _is_http_address(value: str) -> bool:
    parts = urllib.parse.urlsplit(value)
    return parts.scheme in ("http", "https") and bool(parts.netloc) and not any(ch.isspace() for ch in value)


def unit_verdict(props: dict[str, Any]) -> tuple[str, str]:
    """Is the listed unit running? The same ActiveState rule the executor's process uses."""
    active = props.get("active")
    if active in ("active", "reloading", "activating", "deactivating"):
        return OK, f"unit_{active}"
    if active in ("failed", "inactive"):
        return STALL, f"unit_{active}"
    return UNKNOWN, "unit_state_unreadable"


def address_verdict(status: int | None) -> tuple[str, str]:
    """A listed address must answer 200. Anything else, including no answer, is a stall."""
    if status == 200:
        return OK, "http_200"
    return STALL, f"http_{status if status is not None else 'none'}"


def watch_services(watched: list[dict[str, Any]], previous: Any) -> dict[str, str]:
    """One verdict line per listed item. Each item is told only when its own state word changes.

    An item seen for the first time starts from ok, so it is told only when it is not ok.
    Returns the states to remember for the next run.
    """
    before = previous.get("services") if isinstance(previous, dict) else None
    before = before if isinstance(before, dict) else {}
    remembered: dict[str, str] = {}
    for entry in watched:
        key = entry["key"]
        if entry["error"] is not None:
            state, reasons = combine({"entry": (UNKNOWN, entry["error"])})
        else:
            checks = {"unit": unit_verdict(parse_systemd(read_properties(entry["unit"])))}
            if entry["url"] is not None:
                checks["address"] = address_verdict(read_health(entry["url"]))
            state, reasons = combine(checks)
        print(f"HOST_WATCH_SERVICE={state} unit={key} reasons={','.join(reasons) if reasons else 'none'}")
        remembered[key] = state
        prior = before.get(key)
        if prior not in _SEVERITY:
            prior = OK
        if should_notify(state, {"state": prior}):
            told = _notify(f"커넥터 감시 서비스 {key}: {state} " + (", ".join(reasons) or "all ok"))
            print(f"HOST_WATCH_SERVICE_NOTIFY unit={key} {told}")
        else:
            print(f"HOST_WATCH_SERVICE_NOTIFY unit={key} suppressed_unchanged")
    return remembered


# ---- host reads -------------------------------------------------------
def _run(argv: list[str]) -> str:
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=30, check=False)
    except Exception:
        return ""
    return done.stdout if done.returncode == 0 else ""


def read_properties(unit: str) -> dict[str, Any]:
    raw = _run(["systemctl", "show", unit,
                "--property=ActiveState,NRestarts,ExecMainStatus", "--no-pager"])
    props: dict[str, Any] = {}
    for line in raw.splitlines():
        key, _, value = line.partition("=")
        if key in ("NRestarts", "ExecMainStatus"):
            try:
                props[key] = int(value.strip())
            except ValueError:
                props[key] = None
        elif key:
            props[key] = value.strip()
    return props


def read_journal(unit: str, minutes: int) -> str:
    return _run(["journalctl", "-u", unit, "--since", f"-{int(minutes)}m",
                 "--no-pager", "-o", "cat"])


def read_health(url: str) -> int | None:
    try:
        with urllib.request.urlopen(
            urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "padiem-boot-recovery/1.0"}),
            timeout=REQUEST_TIMEOUT_SECONDS,
        ) as response:
            return response.status
    except urllib.error.HTTPError as exc:
        return exc.code
    except Exception:
        return None


def read_chat_health(url: str = CHAT_HEALTH_URL, *, reader=None, sleep=None,
                     recheck_seconds: int = CHAT_HEALTH_RECHECK_SECONDS) -> int | None:
    """Chat only: a no-answer is re-read once after the gap.

    A deployment restart answers nothing for a few tens of seconds;
    reading once more past that gap keeps the window from being judged
    as an outage. A second answer of 200 is recorded with one
    recheck_ok line; any other second result is judged exactly as a
    single read would be. Other reads keep the single read.
    """
    read = reader or read_health
    sleep = sleep or time.sleep
    first = read(url)
    if first is not None:
        return first
    sleep(recheck_seconds)
    second = read(url)
    if second == 200:
        print("HOST_WATCH_RECHECK=recheck_ok")
    return second


def _previous() -> dict[str, Any] | None:
    try:
        return json.loads((STATE_DIR / "last-state.json").read_text(encoding="utf-8"))
    except Exception:
        return None


def _remember(payload: dict[str, Any]) -> None:
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        (STATE_DIR / "last-state.json").write_text(
            json.dumps(payload), encoding="utf-8",
        )
    except Exception:
        pass


def _lane_read(origin: str, secret: str, device_ids: list[str]) -> tuple[int | None, Any]:
    if not secret or not device_ids:
        return None, None
    body = json.dumps({"device_ids": device_ids}).encode("utf-8")
    request = urllib.request.Request(
        f"{origin}/api/claw/connector/mesh-reads/lane-status", data=body, method="POST",
        headers={"Content-Type": "application/json", "Accept": "application/json",
                 "X-Oracle-Mesh-Secret": secret},
    )
    try:
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
            return response.status, json.loads(response.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        return exc.code, None
    except Exception:
        return None, None


def _queue_health(origin: str) -> Any:
    try:
        with urllib.request.urlopen(
            urllib.request.Request(f"{origin}/health",
                                   headers={"Accept": "application/json"}),
            timeout=REQUEST_TIMEOUT_SECONDS,
        ) as response:
            return json.loads(response.read().decode("utf-8", "replace"))
    except Exception:
        return None


def queue_checks(*, origin: str = QUEUE_ORIGIN, secret: str = READ_SECRET,
                 device_ids: str = DEVICE_IDS) -> dict[str, tuple[str, str]]:
    """The three lane verdicts on the queue side, or UNKNOWN by name.

    Uses the shared module's decisions so a rule cannot drift between the runner and
    this host, and reports every reason it could not read as itself.
    """
    if lane_watch is None:
        return {"queue": (UNKNOWN, "lane_verdicts_not_installed"),
                "pc": (UNKNOWN, "lane_verdicts_not_installed")}
    devices = lane_watch._device_ids(device_ids)
    status, lane = _lane_read(origin, secret, devices)
    if status != 200 or not isinstance(lane, dict) or lane.get("ok") is not True:
        reason = "read_secret_absent" if not secret else (
            f"lane_status_http_{status if status is not None else 'none'}")
        return {"queue": (UNKNOWN, reason), "pc": (UNKNOWN, "not_read")}
    health = _queue_health(origin)
    return {
        "queue": lane_watch.queue_verdict(lane),
        "pc": lane_watch.pc_silence_verdict(lane),
        "queue_counts": lane_watch.queue_counts_agree(lane, health),
    }


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A key-bearing request must stay on the host it was sent to."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _send_email(text: str) -> str | None:
    """Send one Resend mail, or send nothing when a name is missing.

    The URL, JSON fields, bearer header and Accept header match the Chat worker's
    ``b66_signup_notifications`` adapter. This copy is local because the watch is
    installed on the operations host by itself, without the Chat app around it.

    Returns None on success, or one failure word: a missing name, an HTTP status,
    or the error class - never the address or the key.
    """
    recipient = os.environ.get("B66_ALERT_EMAIL_TO", "").strip()
    key = os.environ.get("PADIEM_RESEND_API_KEY", "").strip()
    sender = os.environ.get("PADIEM_RESEND_EMAIL_FROM", "").strip()
    if not (recipient and key and sender):
        return "not_configured"
    body = json.dumps({"from": sender, "to": [recipient],
                       "subject": EMAIL_SUBJECT, "text": text}).encode("utf-8")
    request = urllib.request.Request(
        RESEND_EMAIL_URL, data=body, method="POST",
        headers={"Accept": "application/json", "Content-Type": "application/json",
                 "Authorization": "Bearer " + key, "User-Agent": EMAIL_USER_AGENT},
    )
    try:
        with urllib.request.build_opener(_NoRedirect).open(
                request, timeout=REQUEST_TIMEOUT_SECONDS):
            return None
    except Exception as exc:
        return _failure_kind(exc)


def _failure_kind(exc: Exception) -> str:
    """One word per failure: an HTTP status or the error class, never the address."""
    code = getattr(exc, "code", None)
    if isinstance(code, int) and code > 0:
        return f"http_{code}"
    return type(exc).__name__


def _notify(text: str) -> str:
    """Reuse the notifier the product already configures. No channel, no new service."""
    token = os.environ.get("B66_ALERT_TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("B66_ALERT_TELEGRAM_CHAT_ID", "").strip()
    hook = os.environ.get("B66_ALERT_DISCORD_WEBHOOK_URL", "").strip()
    configured = 0
    sent: list[str] = []
    failures: list[str] = []
    if token and chat_id:
        configured += 1
        try:
            body = json.dumps({"chat_id": chat_id, "text": text[:3500]}).encode("utf-8")
            request = urllib.request.Request(
                f"https://api.telegram.org/bot{token}/sendMessage", data=body,
                method="POST", headers={"Content-Type": "application/json",
                                        "User-Agent": EMAIL_USER_AGENT},
            )
            with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS):
                sent.append("telegram")
        except Exception as exc:
            failures.append("telegram:" + _failure_kind(exc))
    if hook:
        configured += 1
        try:
            body = json.dumps({"content": text[:1900]}).encode("utf-8")
            request = urllib.request.Request(
                hook, data=body, method="POST",
                headers={"Content-Type": "application/json",
                         "User-Agent": EMAIL_USER_AGENT},
            )
            with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS):
                sent.append("discord")
        except Exception as exc:
            failures.append("discord:" + _failure_kind(exc))
    recipient = os.environ.get("B66_ALERT_EMAIL_TO", "").strip()
    api_key = os.environ.get("PADIEM_RESEND_API_KEY", "").strip()
    sender = os.environ.get("PADIEM_RESEND_EMAIL_FROM", "").strip()
    if recipient and api_key and sender:
        configured += 1
        email_failure = _send_email(text)
        if email_failure is None:
            sent.append("email")
        else:
            failures.append("email:" + email_failure)
    # Names only: no token, webhook, key or address is ever written to the journal.
    if failures:
        print("HOST_WATCH_NOTIFY_FAILED=" + ",".join(failures))
    if sent:
        return ",".join(sent)
    return "failed" if configured else "not_configured"


def run(*, unit: str = EXECUTOR_UNIT, journal_minutes: int = JOURNAL_MINUTES,
        health_url: str = CHAT_HEALTH_URL, services: str | None = None) -> int:
    warning = chat_health_url_warning(health_url)
    if warning is not None:
        print(warning)
    now = datetime.now(timezone.utc)
    props = parse_systemd(read_properties(unit))
    previous = _previous()
    window = read_journal(unit, journal_minutes)
    counters = parse_counters(window)
    idle_seen = bool(_IDLE_HEARTBEAT.search(window))
    refusals = count_refusals(window)
    checks = {
        "process": process_verdict(props),
        "restart": restart_verdict(props, previous),
        "counters": counters_verdict(counters, idle_seen=idle_seen),
        "chat": health_verdict(read_chat_health(health_url)),
    }
    if QUEUE_BACKEND == "com2":
        checks.update(queue_checks())
    state, reasons = combine(checks)
    print(f"HOST_WATCH={state} unit={unit} reasons={','.join(reasons) if reasons else 'none'}")
    for name in sorted(checks):
        verdict, reason = checks[name]
        print(f"HOST_WATCH_CHECK {name}={verdict} reason={reason}")
    print("HOST_WATCH_REFUSALS chat=%d queue=%d unattributed=%d window_minutes=%d" % (
        refusals["chat"], refusals["queue"], refusals["unattributed"], journal_minutes))
    fire, tracking = notification_decision(state, previous, now=now)
    if fire:
        told = _notify(f"커넥터 감시(COM2): {state} " + (", ".join(reasons) or "all ok"))
        print(f"HOST_WATCH_NOTIFY={told}")
    else:
        print("HOST_WATCH_NOTIFY=suppressed_unchanged")
    remembered: dict[str, Any] = {"state": state, "restarts": props.get("restarts"), **tracking}
    watched = parse_services(SERVICES_SPEC if services is None else services)
    if watched:
        remembered["services"] = watch_services(watched, previous)
    _remember(remembered)
    return 1 if state == STALL else 0


def main(argv: list[str] | None = None) -> int:
    del argv
    return run()


if __name__ == "__main__":
    raise SystemExit(main())

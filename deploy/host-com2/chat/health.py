#!/usr/bin/env python3
"""Loopback health checks with an operator alert when a server stays down.

#9378: one checker for the two COM2 servers. Each target answers a small JSON
body whose ``status`` is ``ok`` when healthy (Chat ``/health``, Lovetree
``/healthz``). A run that fails three times in a row alerts once; a recovery
alerts once; the same down state repeats at most once every six hours. The
state is a small JSON file (systemd ``StateDirectory``) so the next oneshot run
remembers the previous verdict.

The check and the notice are separate: a notice that cannot be sent never
changes the health verdict or the exit code, and nothing here prints a body, a
URL path beyond the target, a key or any folder content. The notice carries
only site, kind, audience, a fixed title and a source id.
"""
import argparse
import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ALLOWED_PATHS = frozenset({"/health", "/healthz"})
LOOPBACK = frozenset({"127.0.0.1", "localhost"})
THRESHOLD = 3
REMINDER_SECONDS = 6 * 3600
NOTIFY_DEFAULT = "https://chat.padiem.net/api/ops/notify-event"
NOTIFY_USER_AGENT = "PadiemServerHealth/1.0"
NOTIFY_TIMEOUT_SECONDS = 3.0
KEY_ENV_PREFIX = "PADIEM_OPS_NOTIFY_KEY_"
STATE_FILE_DEFAULT = "/var/lib/padiem-chat-com2-health/state.json"
#: Lovetree is checked only when the operator puts this URL in the health
#: environment file. Absent means: no request and no notice for that site.
LOVETREE_SWITCH = "PADIEM_HEALTH_TARGET_LOVETREE"
STATE_NAME = "state.json"
SERVER_SITES = ("chat", "lovetree")
SITE_LABELS = {"chat": "Chat", "lovetree": "러브트리"}
KIND_DOWN = "server_health_down"
KIND_RECOVERED = "server_health_recovered"
SOURCE_ID = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _opener():
    """No proxy (a key must not ride an environment proxy) and no redirect."""
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())


def _loopback(url, paths):
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError:
        return False, None
    if (parsed.username or parsed.password or parsed.query or parsed.fragment
            or parsed.path not in paths or not parsed.hostname
            or not (parsed.scheme == "http" and parsed.hostname in LOOPBACK)):
        return False, parsed
    return True, parsed


def check(url):
    """One read-only health request; returns (healthy, status code)."""
    status = 0
    valid, parsed = _loopback(url, ALLOWED_PATHS)
    if not valid:
        return False, status
    try:
        with _opener().open(url, timeout=5) as response:
            status = response.status
            raw = response.read(4097)
        body = json.loads(raw)
        return (status == 200 and len(raw) <= 4096 and isinstance(body, dict)
                and body.get("status") == "ok"), status
    except urllib.error.HTTPError as exc:
        return False, exc.code
    except Exception:
        return False, status


def parse_target(value):
    """``site=url`` with a known site and a loopback URL; never a bare URL."""
    site, marker, url = value.partition("=")
    if not marker or site not in SERVER_SITES:
        raise ValueError("invalid target")
    valid, parsed = _loopback(url, ALLOWED_PATHS)
    if not valid:
        raise ValueError("invalid target")
    return site, url


def source_id(site, kind, moment):
    identity = json.dumps([site, kind, round(moment, 3)], separators=(",", ":"))
    return "health_" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:40]


def event_for(site, kind, stable_id):
    """The #8130 ingress payload: fixed fields only, no value from the wire."""
    label = SITE_LABELS[site]
    if kind == KIND_RECOVERED:
        title = f"{label} 서버 상태 회복"
    else:
        title = f"{label} 서버 상태 점검 실패"
    return {
        "site": site,
        "kind": kind,
        "audience": "real",
        "title": title,
        "source_id": stable_id,
    }


def _fresh():
    return {"failures": 0, "status": "up", "episode_start": 0.0,
            "last_alert": 0.0, "pending": None}


def _normalize(previous):
    state = _fresh()
    if isinstance(previous, dict):
        state["failures"] = int(previous.get("failures", 0) or 0)
        state["status"] = previous.get("status") if previous.get("status") in ("up", "down") else "up"
        state["episode_start"] = float(previous.get("episode_start", 0) or 0)
        state["last_alert"] = float(previous.get("last_alert", 0) or 0)
        pending = previous.get("pending")
        if (isinstance(pending, dict)
                and pending.get("action") in ("down", "reminder", "recovered")
                and isinstance(pending.get("source_id"), str)
                and SOURCE_ID.fullmatch(pending["source_id"])):
            state["pending"] = {"action": pending["action"],
                                "source_id": pending["source_id"]}
    return state


def advance(previous, ok, now, *, site, threshold=THRESHOLD,
            reminder=REMINDER_SECONDS):
    """Feed one verdict; return the new state and the notice to try sending.

    The notice is returned again on every later run until ``settle`` records a
    successful send, so a failed notice is retried without inventing a new one.
    """
    state = _normalize(previous)
    pending = state["pending"]
    if ok:
        if state["status"] == "down" or (pending and pending["action"] == "recovered"):
            if not (pending and pending["action"] == "recovered"):
                pending = {"action": "recovered",
                           "source_id": source_id(site, KIND_RECOVERED, now)}
            state.update(failures=0, status="up", pending=pending)
            return state, pending
        state.update(failures=0, episode_start=0.0, pending=None)
        return state, None
    state["failures"] += 1
    if state["episode_start"] <= 0:
        state["episode_start"] = now
    if state["status"] != "down" and state["failures"] >= threshold:
        pending = {"action": "down",
                   "source_id": source_id(site, KIND_DOWN, now)}
        state.update(status="down", pending=pending)
        return state, pending
    if state["status"] == "down":
        if pending is None and state["last_alert"] > 0 \
                and now - state["last_alert"] >= reminder:
            pending = {"action": "reminder",
                       "source_id": source_id(site, KIND_DOWN, now)}
            state["pending"] = pending
            return state, pending
        return state, pending
    return state, None


def settle(state, notice, sent, now):
    """Record one send attempt. A failure keeps the notice for the next run."""
    if notice is None:
        return state
    if not sent:
        return state
    if notice["action"] in ("down", "reminder"):
        state["last_alert"] = now
    state["pending"] = None
    return state


def post_event(url, key, event, *, opener=None, timeout=NOTIFY_TIMEOUT_SECONDS):
    """POST one notice; never raises and never follows a redirect with the key."""
    if not key:
        return False
    parsed = urllib.parse.urlsplit(url)
    allowed = (parsed.scheme == "https" and bool(parsed.hostname)) or (
        parsed.scheme == "http" and parsed.hostname in LOOPBACK)
    if not allowed or parsed.username or parsed.password or parsed.query or parsed.fragment:
        return False
    try:
        request = urllib.request.Request(
            url, data=json.dumps(event, ensure_ascii=True).encode("utf-8"),
            method="POST",
            headers={"content-type": "application/json",
                     "X-Padiem-Ops-Notify-Key": key,
                     "User-Agent": NOTIFY_USER_AGENT},
        )
        with (opener or _opener()).open(request, timeout=timeout):
            return True
    except Exception:
        return False


def load_state(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data.get("sites", {}) if isinstance(data, dict) else {}


def save_state(path, sites):
    """Atomic replace; a state write failure never fails the health verdict."""
    try:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_name(target.name + ".tmp")
        temp.write_text(json.dumps({"sites": sites}, ensure_ascii=True,
                                   sort_keys=True) + "\n",
                        encoding="utf-8", newline="\n")
        os.replace(temp, target)
        return True
    except Exception:
        return False


def default_state_file():
    directory = os.environ.get("STATE_DIRECTORY")
    if directory:
        return str(Path(directory) / STATE_NAME)
    return STATE_FILE_DEFAULT


def targets_from(entries, url_alias, environ):
    """--target entries plus the optional Lovetree switch; site-unique.

    ``environ`` is read only here: without ``LOVETREE_SWITCH`` the Lovetree
    server is neither checked nor mentioned in a notice.
    """
    targets = [parse_target(value) for value in entries]
    if url_alias:
        targets.append(parse_target("chat=" + url_alias))
    switch = (environ.get(LOVETREE_SWITCH) or "").strip()
    if switch:
        targets.append(parse_target("lovetree=" + switch))
    if not targets:
        raise ValueError("missing target")
    sites = [site for site, _ in targets]
    if len(set(sites)) != len(sites):
        raise ValueError("duplicate target")
    return targets


class SafeParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "CHAT_COM2_HEALTH=INVALID_ARGUMENT\n")


def run(targets, state_file, notify_url, *, now=time.time, check_fn=check,
        post_fn=post_event, threshold=THRESHOLD, reminder=REMINDER_SECONDS,
        environ=os.environ):
    """Run every target once; returns the exit code (0 only when all pass)."""
    sites = load_state(state_file)
    healthy = True
    for site, url in targets:
        ok, status = check_fn(url)
        healthy = healthy and ok
        state, notice = advance(sites.get(site), ok, now(), site=site,
                                threshold=threshold, reminder=reminder)
        note = "none"
        if notice is not None:
            key = environ.get(KEY_ENV_PREFIX + site.upper(), "")
            if not key:
                note = "no_key"
            else:
                kind = (KIND_RECOVERED if notice["action"] == "recovered"
                        else KIND_DOWN)
                sent = post_fn(notify_url, key,
                               event_for(site, kind, notice["source_id"]))
                settle(state, notice, sent, now())
                note = notice["action"] + ("_sent" if sent else "_failed")
        sites[site] = state
        print(f"CHAT_COM2_HEALTH={'PASS' if ok else 'FAIL'} SITE={site} "
              f"STATUS={status} ALERT={note}")
    save_state(state_file, sites)
    return 0 if healthy else 1


def main():
    parser = SafeParser()
    parser.add_argument("--target", action="append", default=[], metavar="SITE=URL")
    parser.add_argument("--url", help="compatibility alias for --target chat=URL")
    parser.add_argument("--state-file", default=default_state_file())
    parser.add_argument("--notify-url", default=os.environ.get(
        "PADIEM_OPS_NOTIFY_URL", NOTIFY_DEFAULT))
    args = parser.parse_args()
    if args.url and not args.target:
        # Deployment readiness probes call --url directly. That path stays a
        # pure read: no state file, no notice, and the same legacy line.
        ok, status = check(args.url)
        print("CHAT_COM2_HEALTH=" + ("PASS" if ok else "FAIL") + f" STATUS={status}")
        return 0 if ok else 1
    try:
        targets = targets_from(args.target, args.url, os.environ)
    except ValueError:
        parser.error("invalid target")
    return run(targets, args.state_file, args.notify_url)


if __name__ == "__main__":
    raise SystemExit(main())

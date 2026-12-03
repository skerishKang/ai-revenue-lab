"""#8140 — detect a connected-but-idle MeshAgent and alert once per node.

An executor can keep its server session alive while the local agent stops
running commands: runcommands are sent, the terminal opens, then every file
tool ends in ``silent_timeout`` with ``line_probe_unobserved``. The server and
executor are healthy; only the agent process is wedged.

This module owns the detection, the one-per-episode dedup, and the notice to
Chat's service-key ingress. It is clock-injected and transport-injected so tests
never sleep and never touch a real service. It never restarts anything.

#9378: a command that ended ``timed_out`` or ``no_reply`` also prints a ``result``
phase, and that result is the same silence, not the agent answering again. It
is neither a failure nor a recovery: only a result that ended some other way
clears the count. Before, the count went back to zero after every silent
command and the notice could not fire on the production sequence (silence, sweep
without an answer, result), while a read-only command, which runs that sequence
twice before its result, fired for every command.

The notice goes to the public Chat address by default (the executor's own host
refuses unsigned requests on Chat's local port) with a named User-Agent: the
edge refuses the default one. Without the key nothing is sent.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable

#: Command phase names (from local_agent_mesh_command_phases) that mean
#: "connected but ran nothing", and the result phase that means the agent
#: answered again (recovery).
FAILURE_PHASES = frozenset({"silent_timeout", "line_probe_unobserved"})
RECOVERY_PHASE = "result"

DEFAULT_THRESHOLD = 3
DEFAULT_WINDOW_SECONDS = 600.0
#: Results that ended without the agent answering: they do not recover a node.
NON_RECOVERY_TERMINATIONS = frozenset({"timed_out", "no_reply"})

NOTIFY_PATH = "/api/ops/notify-event"
NOTIFY_KEY_ENV = "PADIEM_OPS_NOTIFY_KEY_PC"
CHAT_ORIGIN_ENV = "PADIEM_MESH_CHAT_ORIGIN"
DEFAULT_CHAT_ORIGIN = "https://chat.padiem.net"
NOTIFY_USER_AGENT = "PadiemStallWatch/1.0"
NOTIFY_TIMEOUT_SECONDS = 3.0
NOTIFY_SITE = "pc"
NOTIFY_KIND = "agent_stall"

#: Text-only operator guidance. This code never executes it.
RESTART_HINT = '관리자 PowerShell: Restart-Service "Mesh Agent"'

_MAX_LABEL_CHARS = 60


def display_name(node_ref: object) -> str:
    """A bounded label from the node ref; never the full node id or a token.

    A MeshCentral node id looks like ``NAME$suffix``. Use only the part before
    ``$``, capped; when there is no separator use a short digest prefix so an
    opaque id is never echoed whole.
    """
    if not isinstance(node_ref, str) or not node_ref.strip():
        return "unknown-node"
    ref = node_ref.strip()
    label = ref.split("$", 1)[0].strip() if "$" in ref else hashlib.sha256(
        ref.encode("utf-8")).hexdigest()[:12]
    label = " ".join(label.split())
    return (label or "unknown-node")[:_MAX_LABEL_CHARS]


def _stamp(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat(
        timespec="seconds").replace("+00:00", "Z")


def source_id(label: str, suspicion_start: float) -> str:
    """Stable id for one suspicion episode: label + when it began."""
    identity = json.dumps([label, round(suspicion_start, 3)], separators=(",", ":"))
    return "stall_" + hashlib.sha256(identity.encode("utf-8")).hexdigest()


@dataclass
class StallNotice:
    node: str
    last_success: str | None
    failures: int
    suspicion_start: float
    title: str
    source_id: str = ""
    guide: str = RESTART_HINT

    def event(self) -> dict:
        """The #8130 ingress payload: label + last success time only."""
        return {
            "site": NOTIFY_SITE,
            "kind": NOTIFY_KIND,
            "audience": "real",
            "title": self.title,
            "source_id": self.source_id or source_id(self.node, self.suspicion_start),
        }


@dataclass
class _NodeState:
    failures: int = 0
    first_failure_at: float = 0.0
    last_success: str | None = None
    alerted: bool = False


class MeshStallWatch:
    """Per-node consecutive-failure tracker with injected clock and notifier."""

    def __init__(self, *, now: Callable[[], float], notify: Callable[[StallNotice], None],
                 threshold: int = DEFAULT_THRESHOLD,
                 window_seconds: float = DEFAULT_WINDOW_SECONDS):
        if threshold < 1:
            raise ValueError("threshold must be >= 1")
        if window_seconds <= 0:
            raise ValueError("window_seconds must be > 0")
        self._now = now
        self._notify = notify
        self._threshold = threshold
        self._window = window_seconds
        self._nodes: dict[str, _NodeState] = {}
        # #8212: with the opt-in worker pool, several command threads feed the
        # one process-wide bridge at once. Guard the per-node counters so two
        # workers cannot race a failure/success episode into a missed or
        # duplicated alert.
        self._lock = threading.Lock()

    def observe(self, node: object, phase: str, *, at: float | None = None,
                termination: str | None = None) -> StallNotice | None:
        """Feed one observed phase; return the notice when an alert is emitted.

        ``termination`` is how a ``result`` ended, when the caller knows it.
        """

        key = display_name(node)
        moment = self._now() if at is None else at
        with self._lock:
            return self._observe_locked(key, phase, moment, termination)

    def _observe_locked(self, key: str, phase: str, moment: float,
                        termination: str | None = None) -> StallNotice | None:
        state = self._nodes.setdefault(key, _NodeState())

        if phase == RECOVERY_PHASE:
            if termination in NON_RECOVERY_TERMINATIONS:
                return None
            state.failures = 0
            state.alerted = False
            state.last_success = _stamp(moment)
            return None
        if phase not in FAILURE_PHASES:
            return None

        if state.failures == 0 or moment - state.first_failure_at > self._window:
            state.failures = 0
            state.first_failure_at = moment
        state.failures += 1
        if state.failures < self._threshold or state.alerted:
            return None

        state.alerted = True
        notice = StallNotice(
            node=key,
            last_success=state.last_success,
            failures=state.failures,
            suspicion_start=state.first_failure_at,
            title=f"PC 에이전트 응답 없음: {key}",
            source_id=source_id(key, state.first_failure_at),
        )
        self._notify(notice)
        return notice


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D102
        return None


def _open_without_redirect(request, timeout):
    """The key rides this request: an address that redirects is not followed with it."""
    return urllib.request.build_opener(_NoRedirect()).open(request, timeout=timeout)


def post_ops_json(path: str, body: dict, *, origin: str, opener=None,
                  timeout: float = NOTIFY_TIMEOUT_SECONDS) -> bool:
    """POST one JSON body to one of Chat's service-key ingress paths. No key => no send.

    The one delivery of everything this package says to Chat's ops ingress: the executor's
    stall notice and the PC self-heal reports. The address comes from ``chat_origin()``
    (the caller passes it), the key from ``PADIEM_OPS_NOTIFY_KEY_PC``, the request carries
    the named User-Agent, and a redirect is never followed.

    Never raises: a notification failure must not touch executor or PC behavior.
    ``opener`` is injected for tests (no real network, no sleep).
    """
    key = os.environ.get(NOTIFY_KEY_ENV, "")
    if not key:
        return False
    try:
        request = urllib.request.Request(
            origin.rstrip("/") + path,
            data=json.dumps(body, ensure_ascii=True).encode("utf-8"), method="POST",
            headers={"content-type": "application/json", "X-Padiem-Ops-Notify-Key": key,
                     "User-Agent": NOTIFY_USER_AGENT},
        )
        opener = opener or _open_without_redirect
        with opener(request, timeout=timeout):
            return True
    except Exception:
        return False


def loopback_notify(notice: StallNotice, *, origin: str, opener=None,
                    timeout: float = NOTIFY_TIMEOUT_SECONDS) -> bool:
    """POST one notice to Chat's notify ingress. No key => no send."""
    return post_ops_json(NOTIFY_PATH, notice.event(), origin=origin, opener=opener, timeout=timeout)


#: One bridge per process, created lazily so importing the executor has zero
#: side effects and no environment is read at import time.
_BRIDGE: MeshStallWatch | None = None


def get_bridge() -> MeshStallWatch:
    """Process-wide watcher wired to the loopback notifier.

    Origin/key are resolved at send time (loopback_notify), never at import,
    so a machine with no key sends nothing and nothing fails at startup.
    """
    global _BRIDGE
    if _BRIDGE is None:
        _BRIDGE = MeshStallWatch(now=lambda: __import__("time").time(),
                                 notify=lambda notice: loopback_notify(
                                     notice, origin=chat_origin()))
    return _BRIDGE


def chat_origin() -> str:
    """Where Chat's ops ingress is: ``PADIEM_MESH_CHAT_ORIGIN``, else the public address."""
    return os.environ.get(CHAT_ORIGIN_ENV) or DEFAULT_CHAT_ORIGIN


_loopback_origin = chat_origin  # the name the executor tests already use


def bridge_observe(node_ref: object, phase: str, termination: str | None = None) -> None:
    """Best-effort hook called from the executor's single phase funnel.

    Never raises: detection/notification must not affect command execution.
    """
    try:
        (_BRIDGE or get_bridge()).observe(node_ref, phase, termination=termination)
    except Exception:
        pass


def set_bridge_for_test(watch: MeshStallWatch | None) -> None:
    """Inject a clock/notifier-bound watcher; tests never touch a real service."""
    global _BRIDGE
    _BRIDGE = watch


__all__ = [
    "FAILURE_PHASES", "RECOVERY_PHASE", "RESTART_HINT", "NOTIFY_KEY_ENV",
    "NON_RECOVERY_TERMINATIONS", "CHAT_ORIGIN_ENV", "DEFAULT_CHAT_ORIGIN", "NOTIFY_USER_AGENT",
    "post_ops_json", "chat_origin",
    "StallNotice", "MeshStallWatch", "display_name", "source_id", "loopback_notify",
    "bridge_observe", "get_bridge", "set_bridge_for_test",
]

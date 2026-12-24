"""#9496: the one SYSTEM action the server takes by itself on ANY connected PC.

SYSTEM execution is otherwise limited to administrator-managed PCs
(``mcp_gateway_execution._pc_system_mode_allowed``, the manual refresh route and
the managed maintenance lane). This module is the single, named exception, and
its scope is exactly this:

* The command is ``registration_command()``: fixed repository bytes that download
  the pinned ``update.ps1`` (SHA-256 ``UPDATER_SHA256``), run it only on an exact
  match, and register the one task ``\\Padiem\\PadiemUserHelperUpdater`` as SYSTEM
  under ``C:\\ProgramData\\PadiemHelperUpdater``. No request, report or database
  value is ever part of the command.
* It is dispatched only by ``dispatch_oracle_mesh_command_intent(updater_self_heal=True)``,
  which admits those exact bytes in SYSTEM mode and refuses everything else, the
  helper install command included.
* Nothing here lets a person or a tool choose a SYSTEM command for an unmanaged PC.
* The server does not ask the PC first (docs/operations/PC_PROBE_OFF_20261201.md).
  The command is idempotent and reads back what it did, so the PC's own receipt is
  the proof; the last stored report only decides whether a PC is worth sending to.
* Off unless ``PADIEM_PC_UPDATER_SELF_HEAL_ENABLED`` is set.

This file holds the decisions that need no I/O. The reads and the dispatch are in
``pc_updater_self_heal_host``.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from padiem_ai_core.pc_helper_ready import REPORTED_BY_HELPER

from .pc_helper_auto_update import self_heal_enabled
from .pc_helper_maintenance import MaintenanceIntent, verified_mesh_slot
from .pc_helper_registration import SOURCE_SHA256, registration_command

LANE = "updater_self_heal"
AUDIT_PREFIX = "helper_self_heal_"
#: Attempts per PC and pinned updater. A new pin is a new budget.
MAX_ATTEMPTS = 5  # tier-limit-keep: 2 one PC is never sent the same pinned command without end
#: A failed or uncertain attempt is tried again no sooner than this, on a later round.
RETRY_AFTER = timedelta(hours=1)  # tier-limit-keep: 2 a failing PC is not hit on every round
#: What the PC itself says no retry can change: no helper is installed, or the agent is not SYSTEM.
NOT_APPLICABLE = frozenset({"status_missing", "system_denied"})
_TOKEN = re.compile(r"[a-z_]{1,60}")


def attempt_key(ordinal: int, pin: str = SOURCE_SHA256) -> str:
    """The attempt-table key of the n-th try for one pin (64 hex, never the pin itself).

    The shared attempt table keeps one row per PC and key and reopens none after contact.
    A retry is therefore a new key: the same pin and the next ordinal.
    """
    return hashlib.sha256(f"pc_updater_self_heal|{pin}|{ordinal}".encode()).hexdigest()


def attempt_keys(pin: str = SOURCE_SHA256) -> tuple[str, ...]:
    return tuple(attempt_key(n, pin) for n in range(1, MAX_ATTEMPTS + 1))


_ORDINALS = {key: n for n, key in enumerate(attempt_keys(), 1)}


@dataclass(frozen=True)
class Lane:
    """Marks a journal job as a self-heal attempt: its audit name, detail and alert rule."""
    ordinal: int

    @property
    def prefix(self) -> str:
        return AUDIT_PREFIX

    def detail(self) -> dict[str, Any]:
        return {"lane": LANE, "source_sha256": SOURCE_SHA256, "attempt": self.ordinal}

    def alerts(self, outcome: str) -> bool:
        """One operator alert for a PC the lane cannot repair: a final failure, never each retry."""
        return outcome != "verified" and (outcome in NOT_APPLICABLE or self.ordinal >= MAX_ATTEMPTS)


def lane_for(source_sha256: Any) -> Lane | None:
    ordinal = _ORDINALS.get(source_sha256) if isinstance(source_sha256, str) else None
    return Lane(ordinal) if ordinal else None


def _time(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, TypeError, ValueError):
        return None


def latest_verified(history: list[dict[str, Any]]) -> datetime | None:
    """When the PC last proved a repair with its own receipt, or ``None``."""
    times = [item["updated_at"] for item in history if item["outcome"] == "verified" and item["updated_at"]]
    return max(times) if times else None


def evidence(observation: Any, device_id: str, *, newer_than: datetime | None = None) -> str:
    """What the last STORED report (of any age) says about this PC's updater.

    ``current``: the pinned file and a task. ``defect``: a missing task or file, or a
    file that is not the pinned one. ``not_installed``: the report says no helper is
    installed. Anything else, including no report, is ``unknown``. No fresh report is
    needed: the PC re-checks everything itself when the command runs. ``unreadable`` is the
    helper's own report without those facts: it runs as the signed-in user and may not be allowed
    to look, which says nothing about the updater, so nothing is sent for it.

    Reports are read only when somebody looks, so one can be older than a repair the PC
    proved since. With ``newer_than`` (the time of that proof) a defect in an older report
    is not a defect any more: it is ``unknown``.
    """
    state = observation.get("state") if isinstance(observation, dict) else None
    if not isinstance(state, dict) or observation.get("device_id") != device_id:
        return "unknown"
    if state.get("helper_status_present") is False:
        return "not_installed"
    digest = state.get("updater_source_sha256")
    if digest == SOURCE_SHA256 and state.get("updater_task_present") is True:
        return "current"
    if not (state.get("updater_task_present") is False or state.get("updater_source_present") is False
            or (isinstance(digest, str) and digest and digest != SOURCE_SHA256)):
        return "unreadable" if state.get("reported_by") == REPORTED_BY_HELPER else "unknown"
    if newer_than is not None:
        seen_at = _time(observation.get("received_at"))
        if seen_at is None or seen_at <= newer_than:
            return "unknown"
    return "defect"


async def load_history(store: Any, device_id: str) -> list[dict[str, Any]]:
    """This PC's self-heal attempts for the current pin, oldest first (claims plus journal outcome)."""
    keys = attempt_keys()
    rows = await store.rows(
        "SELECT a.source_sha256, a.stopped, a.last_reason, a.updated_at, "
        "(SELECT j.outcome FROM pc_helper_maintenance_jobs j WHERE j.device_id=a.device_id "
        "AND j.source_sha256=a.source_sha256 ORDER BY j.created_at DESC LIMIT 1) AS outcome "
        "FROM pc_helper_auto_attempts a WHERE a.device_id=? AND a.source_sha256 IN ("
        + ",".join("?" * len(keys)) + ")", device_id, *keys)
    history = []
    for row in rows:
        ordinal = _ORDINALS.get(row["source_sha256"])
        reason = row["last_reason"] if isinstance(row["last_reason"], str) else ""
        history.append({"ordinal": ordinal, "stopped": bool(row["stopped"]), "reason": reason,
                        "in_flight": not row["stopped"] and reason.startswith("reserved:"),
                        "updated_at": _time(row["updated_at"]), "outcome": row["outcome"]})
    return sorted((item for item in history if item["ordinal"]), key=lambda item: item["ordinal"])


def plan_attempt(history: list[dict[str, Any]], *, now: datetime) -> tuple[int | None, str | None]:
    """The ordinal to try next, or why none: the attempt table's own rules plus the retry budget."""
    if not history:
        return 1, None
    if any(item["in_flight"] for item in history):
        return None, "in_flight"
    last = history[-1]
    if not last["stopped"]:
        return last["ordinal"], None  # a precontact retry or a deferred owner: the same key reopens
    if last["outcome"] in NOT_APPLICABLE:
        return None, "reinstall_required"
    if last["ordinal"] >= MAX_ATTEMPTS:
        return None, "attempts_exhausted"
    if last["updated_at"] is None or now - last["updated_at"] < RETRY_AFTER:
        return None, "retry_waits"
    return last["ordinal"] + 1, None


def authorize_self_heal(*, env, device_id, unmanaged, accounts, links, preferences, online):
    """The authority half of admission: ``(owner, link_id, None)`` or ``(None, None, reason)``.

    The owner is the one account behind this PC, and its own automatic-update setting
    (#8204, on by default and the one the install consent names) must be on. An
    administrator's managed mark is neither needed nor looked at: the managed lane keeps those PCs.
    """
    if not self_heal_enabled(env):
        return None, None, "switch_off"
    if not verified_mesh_slot(device_id):
        return None, None, "device_unverified"
    if unmanaged is not True:
        return None, None, "managed_pc"
    if not isinstance(accounts, list) or not accounts:
        return None, None, "owner_missing"
    owner = accounts[0]
    if len(accounts) != 1 or not isinstance(owner, str) or not owner:
        return None, None, "owner_ambiguous"
    own = [link for link in links if isinstance(link, dict)
           and link.get("mesh_node_id") == device_id and link.get("state") == "active"
           and link.get("paused_at") is None and link.get("user_id") == owner
           and isinstance(link.get("link_id"), str) and link["link_id"]] if isinstance(links, list) else []
    if len(own) != 1:
        return None, None, "link_missing"
    link_id = own[0]["link_id"]
    rows = [row for row in preferences if isinstance(row, dict) and row.get("link_id") == link_id
            ] if isinstance(preferences, list) else []
    if len(rows) != 1 or rows[0].get("mesh_node_id") != device_id:
        return None, None, "owner_setting_missing"
    setting = rows[0].get("auto_helper_update")
    if type(setting) is not int or setting not in (0, 1):
        return None, None, "owner_setting_invalid"
    if setting == 0:
        return None, None, "owner_auto_update_off"
    if online is not True:
        return None, None, "offline"
    return owner, link_id, None


def admit_self_heal(*, env, device_id, unmanaged, accounts, links, preferences, online,
                    observation, ordinal, verified_at):
    """A fixed intent, or a bounded reason. All arguments are server-resolved facts.

    ``verified_at`` is when this PC last proved a repair for this pin (``latest_verified``).
    """
    owner, link_id, reason = authorize_self_heal(
        env=env, device_id=device_id, unmanaged=unmanaged, accounts=accounts, links=links,
        preferences=preferences, online=online)
    if owner is None:
        return None, reason
    seen = evidence(observation, device_id, newer_than=verified_at)
    if seen == "not_installed":
        return None, "helper_not_installed"
    if seen == "current":
        return None, "already_current"
    if seen in ("unknown", "unreadable") and verified_at is not None:
        return None, "already_verified"
    if seen == "unreadable":
        return None, "updater_unreadable"
    if type(ordinal) is not int or not 1 <= ordinal <= MAX_ATTEMPTS:
        return None, "attempts_exhausted"
    return MaintenanceIntent(device_id, owner, link_id, "refresh", attempt_key(ordinal),
                             SOURCE_SHA256, SOURCE_SHA256, registration_command()), None


def project_view(history: list[dict[str, Any]], observation: Any, device_id: str,
                 waiting: str | None = None) -> dict[str, Any]:
    """The admin "updater" column for an unmanaged PC: one bounded verdict, nothing identifying."""
    seen = evidence(observation, device_id, newer_than=latest_verified(history))
    last = history[-1] if history else None
    if last is not None and last["in_flight"]:
        return {"action": "queued", "reason": "awaiting_receipt"}
    if seen == "current":
        return {"action": "skipped", "reason": "already_current"}
    if seen == "not_installed":
        return {"action": "reinstall_required", "reason": "status_missing"}
    if last is None:
        return {"action": "pending", "reason": waiting if waiting and _TOKEN.fullmatch(waiting) else "self_heal_pending"}
    outcome = last["outcome"] if isinstance(last["outcome"], str) and _TOKEN.fullmatch(last["outcome"]) else None
    if outcome in NOT_APPLICABLE:
        return {"action": "reinstall_required", "reason": outcome}
    exhausted = last["ordinal"] >= MAX_ATTEMPTS
    if outcome == "verified":
        if seen != "defect":
            return {"action": "updated", "reason": "registered"}
        # The PC proved the repair, and a later report shows the defect again: the next attempt, or none left.
        return ({"action": "failed", "reason": "attempts_exhausted", "retry": "exhausted"} if exhausted
                else {"action": "pending", "reason": "self_heal_pending"})
    return {"action": "failed", "reason": outcome or "dispatch_unconfirmed",
            "retry": "exhausted" if exhausted else "scheduled"}


async def self_heal_view(request: Any, *, device: str, row: Any, env: Any) -> dict[str, Any] | None:
    """The projection for an unmanaged PC, or ``None`` while the switch is off or no journal is reachable."""
    if not self_heal_enabled(env):
        return None
    state = request.app.state
    store = getattr(state, "pc_maintenance_store", None)
    if store is None or not callable(getattr(store, "rows", None)):
        return None
    waiting = getattr(state, "pc_self_heal_waiting", None)
    return project_view(await load_history(store, device), row, device,
                        waiting.get(device) if isinstance(waiting, dict) else None)

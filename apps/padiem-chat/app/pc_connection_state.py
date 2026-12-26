"""One server verdict for an owner's PC link: can it take work now?

Every surface that answers "is this PC usable" reads this function: the
pairing list's ``connection_state``, Chat's connection guidance, and the
PC-tool omission reason. It combines the #10234 owner-link rule, the one
180-second online rule (:func:`presence_online`), the helper's own ready
report (for a PC on the direct path, that its helper keeps asking for work), and the helper update requirement. The legacy ``online`` and
``command_ready`` fields are projections of the same verdict, not a second
judgment.

Verdicts:

* ``ready`` - the owner's active PC link is online, the helper reported
  ready, no required helper update is pending, and the Mesh execution lane is
  configured (the same prerequisites as the #10234 grant).
* ``preparing`` - the PC is online but its helper is missing/not ready or
  needs a required update.
* ``offline`` - the link is active but the one online rule refuses it.
* ``paused`` - the owner paused this PC link.
* ``none`` - there is no active owner PC link for the request.
* ``check_failed`` - a required read failed, so nothing is claimed.
"""
from __future__ import annotations

import inspect
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping

from padiem_ai_core.pc_device_identity import is_pc_device_id

from .mesh_presence_rule import freshness_reference, judged_by_helper, presence_online
from .pc_helper_away import REASON_HELPER_AWAY
from .pc_command_ready import (
    NOT_READY as COMMAND_NOT_READY,
    READY as COMMAND_READY,
    REASON_HELPER_MISSING,
    UNKNOWN as COMMAND_UNKNOWN,
    command_ready_view,
    helper_working_ready,
    unknown_command_ready,
)
from .pc_owner_link import (
    LINK_STATUS_ABSENT,
    LINK_STATUS_AMBIGUOUS,
    LINK_STATUS_UNAVAILABLE,
    LINK_STATUS_UNCONFIGURED,
    resolve_owner_pc_link,
    select_owner_pc_link,
)
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

STATE_READY = "ready"
STATE_PREPARING = "preparing"
STATE_OFFLINE = "offline"
STATE_PAUSED = "paused"
STATE_NONE = "none"
STATE_CHECK_FAILED = "check_failed"


@dataclass(frozen=True, slots=True)
class PcConnectionState:
    state: str
    online: bool = False
    last_seen_at: str | None = None
    command_ready: str = COMMAND_UNKNOWN
    command_ready_reason: str | None = None
    last_user_session_failure_at: str | None = None
    helper_state: str | None = None
    #: Words only: why an offline PC is offline, when its own helper is what fell silent.
    offline_reason: str | None = None


def _verdict(
    state: str,
    *,
    online: bool = False,
    last_seen_at: str | None = None,
    ready: Mapping[str, Any] | None = None,
    helper_state: str | None = None,
    offline_reason: str | None = None,
) -> PcConnectionState:
    view = ready if isinstance(ready, Mapping) else unknown_command_ready()
    return PcConnectionState(
        state=state,
        online=bool(online),
        last_seen_at=last_seen_at,
        command_ready=view.get("command_ready", COMMAND_UNKNOWN),
        command_ready_reason=view.get("command_ready_reason"),
        last_user_session_failure_at=view.get("last_user_session_failure_at"),
        helper_state=helper_state,
        offline_reason=offline_reason,
    )


def _state_of(request: Any) -> Any:
    return getattr(getattr(request, "app", None), "state", None)


def _link_rejection(link: Any, *, owner_id: str) -> str | None:
    """Return a terminal state for a link that is not an active owner PC link."""
    if not isinstance(link, Mapping):
        return STATE_NONE
    if link.get("user_id") != owner_id:
        return STATE_NONE
    kind = link.get("device_kind")
    if kind not in (None, "", "pc"):
        return STATE_NONE
    node = link.get("mesh_node_id")
    if not is_pc_device_id(node):
        return STATE_NONE
    if link.get("paused") or link.get("paused_at") or link.get("state") == "paused":
        return STATE_PAUSED
    resolved = select_owner_pc_link([dict(link)], owner_id=owner_id, device_id=node)
    if not resolved.resolved:
        return STATE_NONE
    return None


async def _presence_probe(
    store: Any, *, device_id: str, now: datetime,
) -> tuple[bool, str | None, str | None, bool]:
    """Return (online, last_seen_at, failure, by_helper). ``failure`` is None when readable."""
    loader = getattr(store, "load", None)
    if not callable(loader):
        return False, None, "no_store", False
    try:
        row = loader(device_id=device_id)
        if inspect.isawaitable(row):
            row = await row
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="pc_connection_state", stage="presence_load", exc=exc)
        return False, None, "failed", False
    if not isinstance(row, Mapping) or row.get("device_id") != device_id:
        return False, None, None, False
    last = row.get("last_connected_at")
    last_seen = last if isinstance(last, str) and last else None
    reference = freshness_reference(row, requested=now, read_at=datetime.now(timezone.utc))
    return (presence_online(row, device_id=device_id, now=reference), last_seen, None,
            judged_by_helper(row))


async def _command_ready_probe(
    store: Any, *, device_id: str, now: datetime,
) -> tuple[dict[str, Any], bool]:
    """Return (command_ready_view, read_ok). A missing store is not a failed read."""
    loader = getattr(store, "load_helper_ready", None)
    if not callable(loader):
        return unknown_command_ready(), True
    try:
        row = loader(device_id=device_id)
        if inspect.isawaitable(row):
            row = await row
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="pc_connection_state", stage="helper_ready_load", exc=exc)
        return unknown_command_ready(), False
    return command_ready_view(row, device_id=device_id, now=now), True


async def _helper_release_state(
    state_obj: Any, readiness: Any, manifest: Mapping[str, Any], device_id: str,
) -> str | None:
    """The #8211 missing/current/outdated word from the reported and offered release."""
    loader = getattr(readiness, "load_helper_ready", None)
    if not callable(loader):
        return None
    try:
        row = loader(device_id=device_id, include_versions=True)
        if inspect.isawaitable(row):
            row = await row
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="pc_connection_state", stage="helper_versions_load", exc=exc)
        return None
    sha = row.get("helper_sha256") if isinstance(row, Mapping) else None
    if not isinstance(sha, str) or not sha:
        return None
    from .pc_helper_rollout import device_offer
    from .pc_helper_update_policy import version_parts

    try:
        selected = await device_offer(state_obj, manifest, device_id=device_id)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="pc_connection_state", stage="helper_offer", exc=exc)
        return None
    if not selected:
        return None
    current = version_parts(
        manifest["version"] if sha == manifest["sha256"] else row.get("helper_version")
    )
    offered = version_parts(selected.get("version"))
    if sha == selected.get("sha256") or (
        current is not None and offered is not None and current > offered
    ):
        return "current"
    return "outdated"


def _mesh_execution_ready(state_obj: Any) -> bool:
    """The same non-link prerequisites the #10234 grant checks."""
    # Keep the PC lane out of app-factory import time (#5895): both the mode
    # constant and the mesh return module are needed only when a request
    # actually evaluates a link.
    from .oracle_mesh_read_return_routes import EXECUTION_MODE_MESH
    mesh_source = getattr(state_obj, "oracle_mesh_return_source", None)
    if mesh_source is None or getattr(mesh_source, "configured", True) is False:
        return False
    return getattr(mesh_source, "execution_mode", None) == EXECUTION_MODE_MESH


async def _evaluate_link(
    request: Any, *, link: Mapping[str, Any], now: datetime,
) -> PcConnectionState:
    state_obj = _state_of(request)
    device_id = link.get("mesh_node_id")
    online, last_seen, failure, by_helper = await _presence_probe(
        getattr(state_obj, "mesh_device_presence_store", None),
        device_id=device_id, now=now,
    )
    if failure is not None:
        return _verdict(STATE_CHECK_FAILED, last_seen_at=last_seen)
    if not online:
        return _verdict(STATE_OFFLINE, last_seen_at=last_seen,
                        offline_reason=REASON_HELPER_AWAY if by_helper else None)
    readiness = getattr(state_obj, "mesh_device_drive_store", None)
    if by_helper:
        ready_view, helper_ok = helper_working_ready(), True
    else:
        ready_view, helper_ok = await _command_ready_probe(
            readiness, device_id=device_id, now=now,
        )
    if not helper_ok:
        return _verdict(STATE_CHECK_FAILED, online=True, last_seen_at=last_seen)
    from .pc_helper_version_routes import helper_manifest

    try:
        manifest = helper_manifest(state_obj)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="pc_connection_state", stage="helper_manifest", exc=exc)
        return _verdict(
            STATE_CHECK_FAILED, online=True, last_seen_at=last_seen, ready=ready_view)
    helper_state = None
    if (ready_view["command_ready"] == COMMAND_NOT_READY
            and ready_view["command_ready_reason"] == REASON_HELPER_MISSING):
        helper_state = "missing"
    elif manifest:
        helper_state = await _helper_release_state(
            state_obj, readiness, manifest, device_id,
        )
    if ready_view["command_ready"] == COMMAND_READY:
        if manifest:
            from .pc_helper_update_policy import load_update_view

            try:
                update = await load_update_view(state_obj, device_id=device_id, now=now)
            except Exception as exc:
                log_swallowed_failure(
                    _LOG, event="pc_connection_state", stage="update_view", exc=exc)
                return _verdict(
                    STATE_CHECK_FAILED, online=True, last_seen_at=last_seen,
                    ready=ready_view, helper_state=helper_state,
                )
            if update.get("update_required") is True:
                return _verdict(
                    STATE_PREPARING, online=True, last_seen_at=last_seen,
                    ready=ready_view, helper_state=helper_state,
                )
        if not _mesh_execution_ready(state_obj):
            return _verdict(
                STATE_CHECK_FAILED, online=True, last_seen_at=last_seen,
                ready=ready_view, helper_state=helper_state,
            )
        return _verdict(
            STATE_READY, online=True, last_seen_at=last_seen,
            ready=ready_view, helper_state=helper_state,
        )
    return _verdict(
        STATE_PREPARING, online=True, last_seen_at=last_seen,
        ready=ready_view, helper_state=helper_state,
    )


async def _paused_owner_state(
    request: Any, *, owner_id: str, device_id: str | None,
) -> str | None:
    """When no active link remains, find out whether a paused link explains it."""
    store = getattr(_state_of(request), "pc_device_pairing_store", None)
    lister = getattr(store, "list_links", None)
    if not callable(lister):
        return None
    try:
        links = lister(user_id=owner_id)
        if inspect.isawaitable(links):
            links = await links
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="pc_connection_state", stage="owner_links_list", exc=exc)
        return STATE_CHECK_FAILED
    if not isinstance(links, list):
        return STATE_CHECK_FAILED
    for link in links:
        if not isinstance(link, Mapping):
            continue
        if "user_id" in link and link.get("user_id") != owner_id:
            continue
        if device_id is not None and link.get("mesh_node_id") != device_id:
            continue
        kind = link.get("device_kind")
        if kind not in (None, "", "pc") or not is_pc_device_id(link.get("mesh_node_id")):
            continue
        if link.get("paused") or link.get("paused_at") or link.get("state") == "paused":
            return STATE_PAUSED
    return None


async def resolve_pc_connection_state(
    request: Any, *, owner_id: str | None,
    link: Mapping[str, Any] | None = None,
    device_id: str | None = None,
    now: datetime | None = None,
) -> PcConnectionState:
    """One verdict for one owner PC link, resolved with #10234's owner-link rule.

    With ``link`` supplied (the pairing list already read the owner's rows),
    that exact row is judged by the same link predicate. Without it, the
    shared resolver reads ``links_for_owner`` and the optional ``device_id``
    picks one of the owner's active links.
    """
    if not isinstance(owner_id, str) or not owner_id:
        return _verdict(STATE_NONE)
    moment = now or datetime.now(timezone.utc)
    if link is None:
        resolved = await resolve_owner_pc_link(
            request, owner_id=owner_id, device_id=device_id,
        )
        if resolved.status in (
            LINK_STATUS_UNCONFIGURED, LINK_STATUS_UNAVAILABLE, LINK_STATUS_AMBIGUOUS,
        ):
            return _verdict(STATE_CHECK_FAILED)
        if resolved.link is None:
            # ABSENT: distinguish a paused PC from a genuinely unlinked account.
            paused = await _paused_owner_state(
                request, owner_id=owner_id, device_id=device_id,
            )
            return _verdict(paused or STATE_NONE)
        chosen = resolved.link
    else:
        chosen = link
    rejection = _link_rejection(chosen, owner_id=owner_id)
    if rejection is not None:
        if rejection == STATE_PAUSED:
            online, last_seen, _failure, _by_helper = await _presence_probe(
                getattr(_state_of(request), "mesh_device_presence_store", None),
                device_id=chosen.get("mesh_node_id"), now=moment,
            )
            return _verdict(STATE_PAUSED, online=online, last_seen_at=last_seen)
        return _verdict(rejection)
    return await _evaluate_link(request, link=chosen, now=moment)


__all__ = [
    "PcConnectionState",
    "STATE_CHECK_FAILED",
    "STATE_NONE",
    "STATE_OFFLINE",
    "STATE_PAUSED",
    "STATE_PREPARING",
    "STATE_READY",
    "resolve_pc_connection_state",
]

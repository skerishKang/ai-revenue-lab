"""One owner-link resolver for PC execution and command target resolution.

The owner's active, unpaused PC link in the pairing store is the execution
authority. A link counts only when its row carries the explicit owner id, is
active, not paused, not superseded, is a PC (not a phone), and names a valid
Mesh PC device id. With no device chosen, exactly one candidate must exist.
A store read failure is reported as unavailable so callers fail closed.
"""
from __future__ import annotations

import inspect
import logging
from dataclasses import dataclass
from typing import Any, Mapping

from padiem_ai_core.pc_device_identity import is_pc_device_id

from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

LINK_STATUS_LINKED = "linked"
LINK_STATUS_ABSENT = "absent"
LINK_STATUS_AMBIGUOUS = "ambiguous"
LINK_STATUS_UNCONFIGURED = "unconfigured"
LINK_STATUS_UNAVAILABLE = "unavailable"


@dataclass(frozen=True, slots=True)
class OwnerPcLink:
    status: str
    link: Mapping[str, Any] | None = None

    @property
    def resolved(self) -> bool:
        return self.status == LINK_STATUS_LINKED and self.link is not None


def _is_owner_pc_link(link: Any, owner_id: str) -> bool:
    if not isinstance(link, Mapping):
        return False
    if link.get("user_id") != owner_id:
        return False
    if link.get("state") != "active":
        return False
    if link.get("paused") or link.get("paused_at"):
        return False
    if link.get("superseded_at"):
        return False
    kind = link.get("device_kind")
    if kind not in (None, "", "pc"):
        return False
    return is_pc_device_id(link.get("mesh_node_id"))


def select_owner_pc_link(
    links: Any, *, owner_id: str, device_id: str | None = None,
) -> OwnerPcLink:
    """Pick one owner PC link from an already owner-scoped list."""
    if not isinstance(owner_id, str) or not owner_id:
        return OwnerPcLink(LINK_STATUS_ABSENT)
    if not isinstance(links, list):
        return OwnerPcLink(LINK_STATUS_UNAVAILABLE)
    candidates = [link for link in links if _is_owner_pc_link(link, owner_id)]
    if device_id is not None:
        if not is_pc_device_id(device_id):
            return OwnerPcLink(LINK_STATUS_ABSENT)
        chosen = [link for link in candidates if link.get("mesh_node_id") == device_id]
        if len(chosen) == 1:
            return OwnerPcLink(LINK_STATUS_LINKED, chosen[0])
        return OwnerPcLink(LINK_STATUS_AMBIGUOUS if chosen else LINK_STATUS_ABSENT)
    if len(candidates) == 1:
        return OwnerPcLink(LINK_STATUS_LINKED, candidates[0])
    if candidates:
        return OwnerPcLink(LINK_STATUS_AMBIGUOUS)
    return OwnerPcLink(LINK_STATUS_ABSENT)


async def resolve_owner_pc_link(
    request: Any, *, owner_id: str | None, device_id: str | None = None,
) -> OwnerPcLink:
    """Read ``links_for_owner`` and apply the one shared selection rule."""
    state = getattr(getattr(request, "app", None), "state", None)
    store = getattr(state, "pc_device_pairing_store", None)
    reader = getattr(store, "links_for_owner", None)
    if not callable(reader):
        return OwnerPcLink(LINK_STATUS_UNCONFIGURED)
    if not isinstance(owner_id, str) or not owner_id:
        return OwnerPcLink(LINK_STATUS_ABSENT)
    try:
        links = reader(user_id=owner_id)
        if inspect.isawaitable(links):
            links = await links
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="pc_owner_link", stage="owner_links", exc=exc)
        return OwnerPcLink(LINK_STATUS_UNAVAILABLE)
    if not isinstance(links, list):
        return OwnerPcLink(LINK_STATUS_UNAVAILABLE)
    return select_owner_pc_link(links, owner_id=owner_id, device_id=device_id)


def command_map_has_owner_row(source: Any, owner_id: str) -> bool:
    """Whether the legacy ownership map has any command row for this owner.

    Used only to decide whether a Chat/Claw command still belongs to the
    legacy map lane. Map read failures answer False; the dispatch lane keeps
    its own map lookup and refusals.
    """
    if not isinstance(owner_id, str) or not owner_id:
        return False
    for key in ("_rows", "rows"):
        rows = getattr(source, key, None)
        if isinstance(rows, list) and any(
            isinstance(row, Mapping) and row.get("account_ref") == owner_id
            for row in rows
        ):
            return True
    target_fn = getattr(source, "command_target", None)
    matches_fn = getattr(source, "command_target_matches", None)
    if not callable(target_fn) and not callable(matches_fn):
        return False
    if callable(target_fn):
        try:
            target = target_fn(account_ref=owner_id, device_id=None)
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="pc_owner_link", stage="command_target", exc=exc)
            return False
        if isinstance(target, Mapping):
            return True
    if callable(matches_fn):
        try:
            matches = matches_fn(
                account_ref=owner_id, device_id=None, require_command_exec=False,
            )
        except TypeError:
            try:
                matches = matches_fn(account_ref=owner_id, device_id=None)
            except Exception as exc:
                log_swallowed_failure(
                    _LOG, event="pc_owner_link", stage="matches_fallback", exc=exc)
                return False
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="pc_owner_link", stage="matches", exc=exc)
            return False
        if isinstance(matches, list) and matches:
            return True
    return False


async def owner_link_command_mode(
    request: Any, *, owner_id: str | None, device_id: str | None = None,
) -> tuple[str | None, bool]:
    """Resolve the owner link and whether USER mode applies to its command.

    Returns ``(node_ref, link_only_user_mode)``. USER mode is true only when
    the link is the command target because the legacy map has no row for this
    owner; legacy map accounts keep their original default mode.
    """
    resolution = await resolve_owner_pc_link(
        request, owner_id=owner_id, device_id=device_id,
    )
    if not resolution.resolved or resolution.link is None:
        return None, False
    node = resolution.link.get("mesh_node_id")
    if not isinstance(node, str) or not node:
        return None, False
    state = getattr(getattr(request, "app", None), "state", None)
    source = getattr(state, "oracle_mesh_return_source", None)
    return node, not command_map_has_owner_row(source, owner_id or "")

"""The name a PC is shown by, in one place.

A command result header used to name every machine "COM1". The name now comes
from the pairing link of the PC the dispatch actually ran on: the dispatch row
carries the device id it was sent to, and that is the only thing the header
reads. The PC the owner happens to have selected right now is never consulted —
the selection can change after the command ran, and the stored answer would
then name the wrong computer.

When no name is found the header says only what it is ("명령 실행 결과"): a
guessed name or a device id would present a machine the reader cannot check.
"""
from __future__ import annotations

import inspect
import logging
from typing import Any, Mapping

from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

#: The header of one command result message, with no PC name in it.
COMMAND_HEADER_PLAIN = "명령 실행 결과"
#: What follows the PC name in that header.
COMMAND_HEADER_SUFFIX = " 명령 실행 결과"


def _clean(value: Any) -> str | None:
    """One line of display text, or None when there is nothing to show."""
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())
    return text or None


def pc_display_label(label: Any, alias: Any) -> str | None:
    """How one PC is named on screen: alias first, the machine name in brackets.

    The one place this shape is built. With an alias it is "별명 (원래 이름)";
    with no alias it is just the machine name. Neither present answers None so
    the caller shows its own unnamed wording.
    """
    machine = _clean(label)
    nickname = _clean(alias)
    if nickname is None:
        return machine
    if machine is None:
        return nickname
    return f"{nickname} ({machine})"


def command_header_title(name: Any) -> str:
    """The first line of a command result message for the PC called ``name``."""
    cleaned = _clean(name)
    if cleaned is None:
        return COMMAND_HEADER_PLAIN
    return cleaned + COMMAND_HEADER_SUFFIX


async def _owner_links(request: Any, owner_id: str) -> list[Any] | None:
    """Every link this account owns, or None when the store cannot be read."""
    state = getattr(getattr(request, "app", None), "state", None)
    store = getattr(state, "pc_device_pairing_store", None)
    for method in ("list_links", "links_for_owner"):
        reader = getattr(store, method, None)
        if not callable(reader):
            continue
        try:
            rows = reader(user_id=owner_id)
            if inspect.isawaitable(rows):
                rows = await rows
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="pc_display_name", stage=method, exc=exc)
            continue
        if isinstance(rows, list):
            return rows
    return None


async def pc_display_name(
    request: Any, *, owner_id: Any, device_id: Any,
) -> str | None:
    """The owner's name for the PC with this device id, or None.

    Only this account's own links are read, and only the link of that exact
    device id counts. A missing store, a failed read or an absent link all
    answer None: the caller then shows no name at all.
    """
    if not isinstance(owner_id, str) or not owner_id:
        return None
    if not isinstance(device_id, str) or not device_id:
        return None
    links = await _owner_links(request, owner_id)
    if links is None:
        return None
    for link in links:
        if not isinstance(link, Mapping):
            continue
        if link.get("mesh_node_id") != device_id:
            continue
        return pc_display_label(link.get("label"), link.get("alias"))
    return None


async def pc_display_name_for_dispatch(
    request: Any, dispatch: Mapping[str, Any] | None,
) -> str | None:
    """The name of the PC this dispatch ran on, by the dispatch's own device id."""
    if not isinstance(dispatch, Mapping):
        return None
    return await pc_display_name(
        request,
        owner_id=dispatch.get("user_id"),
        device_id=dispatch.get("device_id"),
    )

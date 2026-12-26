"""Version-only PC helper update policy, shared by owner views and admission."""
from __future__ import annotations

import re
from datetime import datetime

from .pc_command_ready import HELPER_READY_MAX_AGE_SECONDS, _received

_RELEASE = re.compile(r"([0-9]{1,5})\.([0-9]{1,5})\.([0-9]{1,5})(?:-rc([0-9]{1,5}))?")


def version_parts(value):
    """Same version ordering as the Windows updater; unknown is not old."""
    matched = _RELEASE.fullmatch(value) if isinstance(value, str) else None
    if matched is None:
        return None
    major, minor, patch, rc = matched.groups()
    return int(major), int(minor), int(patch), int(rc) if rc else 100000


def update_view(row, manifest, *, device_id: str, now: datetime, any_age: bool = False):
    """Only current, device-bound version evidence may limit commands.

    ``any_age`` reads the last report however old it is, to see what was last confirmed.
    """
    unknown = {"helper_version": None, "latest_version": None,
               "update_available": False, "update_required": False}
    if not isinstance(row, dict) or row.get("device_id") != device_id or not manifest:
        return unknown
    received = _received(row.get("received_at"))
    age = None if received is None else (now - received).total_seconds()
    if age is None or age < 0 or not (any_age or age <= HELPER_READY_MAX_AGE_SECONDS):
        return unknown
    version = (manifest["version"] if row.get("helper_sha256") == manifest["sha256"]
               else row.get("helper_version"))
    current = version_parts(version)
    latest = version_parts(manifest.get("version"))
    minimum = version_parts(manifest.get("min_supported_version"))
    if current is None or latest is None or minimum is None:
        return unknown
    view = {"helper_version": version, "latest_version": manifest["version"],
            "update_available": current < latest, "update_required": current < minimum}
    state = row.get("state")
    if isinstance(state, dict) and type(state.get("auto_update")) is bool:
        view["auto_update_applied"] = state["auto_update"]
    return view


async def last_report_meets_minimum(state, *, device_id: str, now: datetime) -> bool:
    """True when this PC's last report, however old, names a version the minimum of right now admits.

    Only for a command that would otherwise wait for a new report. No report, an unknown version
    and a version below the minimum are all False: those are judged on a new report, as ever.
    """
    view = await load_update_view(state, device_id=device_id, now=now, any_age=True)
    return view["helper_version"] is not None and not view["update_required"]


async def load_update_view(state, *, device_id: str, now: datetime, any_age: bool = False):
    from .pc_helper_version_routes import helper_manifest

    store = getattr(state, "mesh_device_drive_store", None)
    manifest = helper_manifest(state)
    try:
        row = await store.load_helper_ready(device_id=device_id, include_versions=True)
    except Exception:
        row = None
    if not manifest:
        return update_view(row, manifest, device_id=device_id, now=now, any_age=any_age)
    from .pc_helper_rollout import device_offer

    if isinstance(row, dict) and row.get("helper_sha256") == manifest["sha256"]:
        row = {**row, "helper_version": manifest["version"]}
    try:
        selected = await device_offer(state, manifest, device_id=device_id)
    except Exception:
        selected = None
    if selected is None:
        # No offer must not advertise an unadopted release, or bypass the
        # global minimum security boundary.
        view = update_view(row, manifest, device_id=device_id, now=now, any_age=any_age)
        view.update(update_available=False, latest_version=None)
        return view
    return update_view(row, selected, device_id=device_id, now=now, any_age=any_age)

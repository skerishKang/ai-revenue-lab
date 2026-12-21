"""Authenticated Mesh executor -> production queue drive snapshot receipt.

The PC reports through its already authenticated Mesh Agent channel. Only the
COM2 executor holds the existing queue channel secret; no shared deployment
secret is installed on a customer's PC. The executor derives device_id from
the authenticated Mesh node, and this door resolves its current active pairing.
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone

from starlette.requests import Request
from starlette.responses import JSONResponse

from padiem_ai_core.pc_device_identity import is_pc_device_id
from padiem_ai_core.pc_drive_inventory import DriveInventoryError, validate_drive_inventory

from .oracle_mesh_read_return_routes import (
    _channel_proof, _channel_source, _error, _read_body, _response,
)
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

MESH_DEVICE_DRIVES_PATH = "/api/claw/connector/mesh-reads/drives"
MESH_DEVICE_DRIVE_TARGETS_PATH = MESH_DEVICE_DRIVES_PATH + "/targets"
_REPORT_KEYS = frozenset({"device_id", "drives"})
#: How long a targets call may wait for somebody to ask for a PC. The executor listens
#: continuously, so a reader that needs a drive list or a helper report is answered in
#: well under a second, and an idle executor makes one call every few seconds.
TARGETS_WAIT_MAX_SECONDS = 5  # tier-limit-keep: 3 the same bounded wait the executor poll uses
_TARGETS_WATCH_SECONDS = 0.25  # tier-limit-keep: 4 how often the in-memory asks are looked at while waiting


async def mesh_device_drive_report(request: Request) -> JSONResponse:
    source = _channel_source(request)
    if source is None:
        return _error(503, "oracle_mesh_unconfigured")
    if not _channel_proof(request, source):
        return _error(403, "oracle_mesh_channel_rejected")
    wire = await _read_body(request, _REPORT_KEYS)
    if wire is None or not is_pc_device_id(wire.get("device_id")):
        return _error(400, "mesh_drives_invalid_body")
    try:
        drives = validate_drive_inventory(wire["drives"])
    except DriveInventoryError:
        return _error(400, "mesh_drives_invalid_body")
    pairing = getattr(request.app.state, "pc_device_pairing_store", None)
    store = getattr(request.app.state, "mesh_device_drive_store", None)
    if not callable(getattr(pairing, "device_scope", None)) or store is None:
        return _error(503, "mesh_drives_unavailable")
    try:
        scope = await pairing.device_scope(device_id=wire["device_id"])
        # No owner in the wire and no legacy map fallback: active pairing is the
        # existing production authority, including pause/revocation behaviour.
        if not isinstance(scope, dict) or not is_pc_device_id(scope.get("device_id")):
            return _error(403, "mesh_drives_device_unlinked")
        received_at = datetime.now(timezone.utc)
        written = await store.upsert_drives(
            device_id=scope["device_id"], drives=drives, received_at=received_at,
        )
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="mesh_device_drive_routes", stage="mesh_device_drive_report", exc=exc)
        return _error(503, "mesh_drives_unavailable")
    if written is not True:
        return _error(503, "mesh_drives_unavailable")
    return _response({"ok": True, "received_at": received_at.isoformat().replace("+00:00", "Z")})


async def mesh_device_drive_targets(request: Request) -> JSONResponse:
    """Read-only executor target list; never reveals owners or approved roots.

    ``device_ids`` is every active PC (the old, probing executor reads this),
    ``requested`` the PCs a person asked the drives of and ``requested_helper`` the PCs a reader
    is waiting on a helper report for (the on-demand executor reads these two). With
    ``wait_seconds`` the call waits up to that long for an ask before it answers.
    """
    source = _channel_source(request)
    if source is None:
        return _error(503, "oracle_mesh_unconfigured")
    if not _channel_proof(request, source):
        return _error(403, "oracle_mesh_channel_rejected")
    body = await _read_body(request, frozenset(), optional=frozenset({"wait_seconds"}))
    if body is None:
        return _error(400, "mesh_drives_invalid_body")
    wait = body.get("wait_seconds", 0)
    if type(wait) is not int or not 0 <= wait <= TARGETS_WAIT_MAX_SECONDS:
        return _error(400, "mesh_drives_invalid_body")
    store = getattr(request.app.state, "mesh_device_drive_store", None)
    if wait:
        await _wait_for_asks(store, wait)
    pairing = getattr(request.app.state, "pc_device_pairing_store", None)
    try:
        devices = await pairing.list_active_device_ids()
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="mesh_device_drive_routes", stage="mesh_device_drive_targets", exc=exc)
        return _error(503, "mesh_drives_unavailable")
    # ``requested`` is the part an executor that probes nothing on its own reads: the
    # active PCs a person asked about whose last list is older than ten minutes. A store
    # that cannot say, or a failure, means nobody is asked for.
    requested = await _active_asks(store, "requested_drive_devices", devices)
    requested_helper = await _active_asks(store, "requested_helper_devices", devices)
    answer = {"ok": True, "device_ids": devices, "requested": requested}
    if requested_helper:
        # Only when somebody is waiting, so the answer keeps its old shape for every other call.
        answer["requested_helper"] = requested_helper
    return _response(answer)


async def _active_asks(store, name: str, devices) -> list[str]:
    """The active PCs the store lists under one kind of ask; a store that cannot say asks for none."""
    lister = getattr(store, name, None)
    if not callable(lister) or not isinstance(devices, list):
        return []
    try:
        asked = set(await lister())
        return [device for device in devices if device in asked]
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="mesh_device_drive_routes", stage="active_asks", exc=exc)
        return []


async def _wait_for_asks(store, seconds: int) -> None:
    """Hold the answer until somebody asks for a PC or the wait is over (in-memory looks only)."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        for name in ("requested_drive_devices", "requested_helper_devices"):
            lister = getattr(store, name, None)
            try:
                if callable(lister) and await lister():
                    return
            except Exception as exc:
                log_swallowed_failure(
                    _LOG, event="mesh_device_drive_routes", stage="wait_for_asks", exc=exc)
                return
        await asyncio.sleep(_TARGETS_WATCH_SECONDS)


__all__ = ["MESH_DEVICE_DRIVES_PATH", "MESH_DEVICE_DRIVE_TARGETS_PATH",
           "mesh_device_drive_report", "mesh_device_drive_targets"]

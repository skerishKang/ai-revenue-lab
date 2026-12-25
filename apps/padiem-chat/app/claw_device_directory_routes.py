"""#4139 owner/workspace-scoped Claw device read + reversible PC use gate.

This is a B62 consumer of the *existing* canonical Local Agent Broker
device_directory RPC (#4418), not a second online/identity authority.
GET remains read-only. POST pause/resume changes only the canonical Broker's
owner-scoped use preference; command dispatch/admission is blocked there.
No pairing, credential rotation, P01 grant or device revocation occurs here.
"""
from __future__ import annotations

import asyncio
import inspect
import json
import logging
import re
from datetime import datetime, timezone
from typing import Any, Mapping

from kagent.connector_version_compat import (
    connector_version_thresholds,
    derive_device_compatibility,
)
from kagent.local_agent_pairing import DeviceLifecycle
from padiem_ai_core.pc_device_identity import is_pc_device_id
from starlette.requests import Request
from starlette.responses import JSONResponse

from .auth_routes import auth_ready, current_user_id
from .mesh_device_drive_store import DRIVE_REUSE_SECONDS
from .same_origin_guard import expected_browser_origin
from .claw_memory_routes import _resolve_memory_workspace
from .claw_local_access_source import (
    CanonicalClawLocalAccessTruthSource,
    mesh_presence_facts,
)
from .mesh_presence_rule import mesh_presence_connected
from .pc_work_context import (
    PC_SCOPE_OWNER_UNAVAILABLE,
    PcConnectorScope,
    resolve_pc_connector_scope,
    resolve_pc_mesh_target,
)
from .swallowed_failure_log import log_swallowed_failure
from .pc_display_name import pc_display_label
from .worker_config import (
    LOCAL_AGENT_BROKER_AUTHORITY_SERVICE_BINDING_NAME,
    binding_value,
)

_LOG = logging.getLogger(__name__)


def _log_directory_failure(stage: str, exc: Exception) -> None:
    log_swallowed_failure(
        _LOG, event="claw_device_directory_routes", stage=stage, exc=exc)


CLAW_DEVICE_DIRECTORY_PATH = "/api/claw/local-access/devices"
CLAW_PC_PAUSE_PATH = "/api/claw/local-access/devices/pause"
CLAW_PC_RESUME_PATH = "/api/claw/local-access/devices/resume"
CLAW_PC_SELECT_PATH = "/api/claw/local-access/devices/select"
_DEVICE_LIMIT = 24
_MAX_SELECT_BODY_BYTES = 1024
_NO_STORE = {
    "Cache-Control": "no-store, max-age=0",
    "Pragma": "no-cache",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}

class UnconfiguredDeviceDirectorySource:
    configured = False
    reason = "device_directory_unconfigured"

    async def list_devices(self, *, owner_id: str, workspace_id: str, now: datetime) -> Any:
        del owner_id, workspace_id, now
        return None


class UnavailableDeviceDirectorySource:
    """A broker binding exists, but its directory RPC could not be composed."""

    configured = False
    reason = "device_directory_unavailable"

    async def list_devices(self, *, owner_id: str, workspace_id: str, now: datetime) -> Any:
        del owner_id, workspace_id, now
        return None

    async def set_usage(self, *, owner_id: str, workspace_id: str, paused: bool) -> None:
        del owner_id, workspace_id, paused
        return None


# Connector self-reported version (``clientVersion``), when a trusted source
# ever carries one. No wire in the repo sends it today, so every row simply
# omits it and the compatibility judgment below never fires — today's exact
# presentation, unchanged.
_SAFE_CLIENT_VERSION = re.compile(r"^[0-9A-Za-z][0-9A-Za-z.+\-]{0,31}$")
_NOTICE_WORTHY_COMPATIBILITY = frozenset({"update_available", "update_required"})


def _is_phone_platform(value: Any) -> bool:
    """True for an Android phone row; PC rows keep their existing platform."""
    return isinstance(value, str) and value.strip().lower() in {
        "android", "phone", "휴대폰",
    }


def _client_version(value: Any) -> str | None:
    """One bounded, shape-checked client version, or ``None`` (drop, not fail)."""

    if not isinstance(value, str):
        return None
    trimmed = value.strip()
    if not trimmed or len(trimmed) > 32 or _SAFE_CLIENT_VERSION.fullmatch(trimmed) is None:
        return None
    return trimmed


def _row_compatibility(client_version: str | None) -> str | None:
    """The display judgment for one row, or ``None`` when there is nothing to show.

    Pure presentation: the kagent judgment runs with the deployment env
    (``PADIEM_CONNECTOR_LATEST_VERSION`` / ``PADIEM_CONNECTOR_MIN_VERSION``)
    and only the two update notices are worth a row field. Unknown or current
    stays silent, so no row ever looks blocked by a version it never reported.
    """

    if client_version is None:
        return None
    latest, minimum = connector_version_thresholds()
    compatibility = derive_device_compatibility(
        client_version, latest_version=latest, minimum_version=minimum,
    )
    return compatibility.value if compatibility.value in _NOTICE_WORTHY_COMPATIBILITY else None


def _response(payload: Mapping[str, Any], status: int = 200) -> JSONResponse:
    return JSONResponse(dict(payload), status_code=status, headers=_NO_STORE)


def _error(status: int, code: str) -> JSONResponse:
    return _response({"ok": False, "error": {"code": code, "message": "Device directory unavailable."}}, status)


class BrokerDeviceDirectorySource:
    """Single trusted service-binding reader; no private broker record escapes."""

    configured = True

    def __init__(self, binding: Any, presence_store: Any = None) -> None:
        port = getattr(binding, "device_directory", None)
        if not callable(port):
            raise TypeError("canonical broker directory RPC unavailable")
        self._port = port
        self._set_usage = getattr(binding, "set_owner_usage", None)
        # #5080: same trusted service binding, additive presentation metadata
        # only. Absent on an older Broker and then simply omitted.
        self._android_profiles = getattr(binding, "android_saf_profiles", None)
        # #5553: the server-recorded Mesh presence receipt joins the same
        # canonical decision. Absent store keeps today's exact state.
        self._presence_store = presence_store

    async def list_devices(
        self, *, owner_id: str, workspace_id: str, now: datetime
    ) -> list[dict[str, Any]] | None:
        if not isinstance(owner_id, str) or not owner_id or not isinstance(workspace_id, str) or not workspace_id:
            return None
        try:
            result = self._port({"account_ref": owner_id, "workspace_ref": workspace_id})
            if inspect.isawaitable(result):
                result = await result
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="claw_device_directory_routes",
                stage="device_directory_broker_list", exc=exc)
            return None
        if not isinstance(result, Mapping) or result.get("ok") is not True:
            return None
        if result.get("available") is False and result.get("reason") == "no_device_binding":
            return []
        if result.get("available") is not True or result.get("owner_scoped") is not True:
            return None
        raw = result.get("devices")
        if not isinstance(raw, list) or len(raw) > _DEVICE_LIMIT:
            return None
        if result.get("device_count") != len(raw):
            return None
        paused = result.get("usage_paused")
        if paused is not None and type(paused) is not bool:
            return None
        seen: set[str] = set()
        binding_refs: dict[str, str] = {}
        items: list[dict[str, Any]] = []
        for facts in raw:
            if not isinstance(facts, Mapping):
                return None
            binding = facts.get("binding")
            if not isinstance(binding, Mapping):
                return None
            device_id = binding.get("device_id")
            if not is_pc_device_id(device_id):
                return None
            if device_id in seen:
                return None
            seen.add(device_id)
            if isinstance(binding.get("binding_ref"), str) and binding["binding_ref"]:
                binding_refs[device_id] = binding["binding_ref"]
            if binding.get("account_ref") != owner_id or binding.get("workspace_ref") != workspace_id:
                return None
            # Uses exactly the G4 source's authoritative server-backed ONLINE
            # algorithm. Offline/expired/revoked cannot be promoted by a stale
            # session or heartbeat. Unknown evidence fails closed.
            row_facts = facts
            if self._presence_store is not None:
                try:
                    presence_row = self._presence_store.load(device_id=device_id)
                    if inspect.isawaitable(presence_row):
                        presence_row = await presence_row
                except Exception:
                    presence_row = None
                block = mesh_presence_facts(presence_row, binding)
                if block is not None:
                    row_facts = dict(facts)
                    row_facts["mesh_presence"] = block
            try:
                state = CanonicalClawLocalAccessTruthSource._canonical_state(row_facts, now=now)
            except Exception as exc:
                log_swallowed_failure(
                    _LOG, event="claw_device_directory_routes",
                    stage="device_directory_canonical_state", exc=exc)
                return None
            if state is None:
                return None
            online = state is DeviceLifecycle.ONLINE
            revoked = state is DeviceLifecycle.REVOKED
            expired = state is DeviceLifecycle.CREDENTIAL_EXPIRED
            client_version = _client_version(facts.get("client_version"))
            items.append({
                "deviceId": device_id,
                "deviceName": None,
                "platform": None,
                "state": "CONNECTED" if online else "REVOKED" if revoked else "OFFLINE",
                "usable": online,
                "revoked": revoked,
                "expired": expired,
                **({"clientVersion": client_version} if client_version else {}),
                **({"usagePaused": paused} if paused is not None else {}),
            })
        if callable(self._android_profiles) and items and binding_refs:
            try:
                profiles = self._android_profiles(
                    {"account_ref": owner_id, "workspace_ref": workspace_id})
                if inspect.isawaitable(profiles):
                    profiles = await profiles
            except Exception:
                profiles = None
            # Additive presentation metadata only. A failed or malformed
            # enrichment omits the Android label; it must not deny the whole
            # owner directory, and it can never change canonical state.
            if isinstance(profiles, list) and len(profiles) <= _DEVICE_LIMIT:
                by_device = {row["deviceId"]: row for row in items}
                for entry in profiles:
                    if not isinstance(entry, Mapping):
                        continue
                    device_id = entry.get("device_id")
                    row = by_device.get(device_id)
                    if (row is None
                            or entry.get("binding_ref") != binding_refs.get(device_id)
                            or entry.get("platform") != "android"
                            or entry.get("read_suffix") != ".txt"
                            or entry.get("capabilities") not in ([], ["local.filesystem.read"])
                            or type(entry.get("folder_count")) is not int
                            or not 0 <= entry["folder_count"] <= 8):
                        continue
                    row.update({
                        "platform": "android",
                        "androidCapabilities": list(entry["capabilities"]),
                        "androidReadSuffix": ".txt",
                        "androidFolderCount": entry["folder_count"],
                    })
        return sorted(items, key=lambda row: row["deviceId"])

    async def set_usage(self, *, owner_id: str, workspace_id: str, paused: bool) -> dict | None:
        # The browser cannot supply a device, owner, workspace or credential.
        if not callable(self._set_usage) or type(paused) is not bool:
            return None
        try:
            result = self._set_usage({
                "account_ref": owner_id,
                "workspace_ref": workspace_id,
                "paused": paused,
            })
            if inspect.isawaitable(result):
                result = await result
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="claw_device_directory_routes",
                stage="device_directory_set_usage", exc=exc)
            return None
        if (not isinstance(result, Mapping) or result.get("ok") is not True
            or result.get("paused") is not paused
            or result.get("dispatch_authorized") is not (not paused)):
            return None
        return {"ok": True, "usagePaused": paused}


def build_broker_device_directory_source(
    env: Any, presence_store: Any = None,
) -> BrokerDeviceDirectorySource | UnavailableDeviceDirectorySource | None:
    """Trusted Worker composition only; missing binding is unconfigured, build failure is unavailable."""
    try:
        binding = binding_value(env, LOCAL_AGENT_BROKER_AUTHORITY_SERVICE_BINDING_NAME)
        if binding is None:
            return None
        return BrokerDeviceDirectorySource(binding, presence_store=presence_store)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="claw_device_directory_routes",
            stage="device_directory_source_build", exc=exc)
        return UnavailableDeviceDirectorySource()


async def claw_device_directory(request: Request) -> JSONResponse:
    """Authenticated GET-only device listing; client cannot name any scope."""
    if request.query_params:
        return _error(400, "device_directory_query_not_allowed")
    uid = current_user_id(request) if auth_ready(request) else None
    if not uid:
        return _error(401, "device_directory_auth_required")
    workspace_id = await _resolve_memory_workspace(request, uid)
    if not workspace_id:
        return _error(503, "device_directory_workspace_unavailable")
    return await _read_device_directory(request, uid=uid, workspace_id=workspace_id)


async def _read_device_directory(
    request: Request, *, uid: str, workspace_id: str,
) -> JSONResponse:
    # The Broker binding is created by the connector under the canonical
    # connector owner scope (B54 session -> CP connector context), not under
    # the B62 product user/tenant. The product scope still keys the saved
    # preference and the user's authorization.
    try:
        connector = await resolve_pc_connector_scope(
            request, owner_id=uid, workspace_id=workspace_id,
        )
    except Exception:
        connector = PcConnectorScope(status=PC_SCOPE_OWNER_UNAVAILABLE)
    broker_owner = connector.account_ref if connector.ready else uid
    broker_workspace = connector.workspace_ref if connector.ready else workspace_id
    source = getattr(request.app.state, "claw_device_directory_source", None)

    async def _broker_read() -> tuple[list[Any], str | None]:
        if getattr(source, "configured", False) is not True:
            reason = getattr(source, "reason", None)
            if isinstance(reason, str) and reason:
                return [], reason
            return [], "device_directory_unconfigured"
        try:
            value = source.list_devices(
                owner_id=broker_owner, workspace_id=broker_workspace,
                now=datetime.now(timezone.utc),
            )
            if inspect.isawaitable(value):
                value = await value
        except Exception as exc:
            _log_directory_failure("device_directory_broker_read", exc)
            return [], "device_directory_read_failed"
        if not isinstance(value, list) or len(value) > _DEVICE_LIMIT:
            return [], "device_directory_read_failed"
        return value, None

    async def _link_rows() -> Any:
        reader = getattr(
            getattr(request.app.state, "pc_device_pairing_store", None),
            "links_for_owner", None,
        )
        if not callable(reader):
            return None
        try:
            value = reader(user_id=uid)
            if inspect.isawaitable(value):
                value = await value
        except Exception as exc:
            _log_directory_failure("device_directory_link_rows", exc)
            return None
        return value if isinstance(value, list) else None

    # The Broker directory, this account's own link table and the Mesh target
    # its grant points at answer from three different authorities. Serially
    # that is one identity round trip each, and the measured Claw load paid
    # every one of them one after another (#6460 4-1, second round). They do
    # not depend on each other, so they overlap here; the validation order
    # below is unchanged.
    (devices, broker_reason), linked, execution = await asyncio.gather(
        _broker_read(),
        _link_rows(),
        resolve_pc_mesh_target(
            request, owner_id=uid, workspace_id=workspace_id, connector=connector,
        ),
    )
    # Closed second serialization boundary: do not leak unexpected source
    # fields even if a future trusted source extends its internal objects.
    safe: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in devices:
        if not isinstance(row, Mapping):
            return _response({"ok": True, "available": False, "reason": "device_directory_read_failed"})
        ident = row.get("deviceId")
        state = row.get("state")
        usable, revoked, expired = row.get("usable"), row.get("revoked"), row.get("expired")
        if not is_pc_device_id(ident) or ident in seen:
            return _response({"ok": True, "available": False, "reason": "device_directory_read_failed"})
        if state not in ("CONNECTED", "OFFLINE", "REVOKED") or any(
            type(value) is not bool for value in (usable, revoked, expired)
        ):
            return _response({"ok": True, "available": False, "reason": "device_directory_read_failed"})
        if (state == "CONNECTED") != (usable and not revoked and not expired):
            return _response({"ok": True, "available": False, "reason": "device_directory_read_failed"})
        if state == "REVOKED" and not revoked:
            return _response({"ok": True, "available": False, "reason": "device_directory_read_failed"})
        device_name = row.get("deviceName")
        platform = row.get("platform")
        if (device_name is not None and (not isinstance(device_name, str) or len(device_name) > 80)
            or platform is not None and (not isinstance(platform, str) or len(platform) > 40)):
            return _response({"ok": True, "available": False, "reason": "device_directory_read_failed"})
        compatibility = _row_compatibility(_client_version(row.get("clientVersion")))
        entry = {
            "deviceId": ident, "deviceName": device_name, "platform": platform,
            "state": state, "usable": usable, "revoked": revoked, "expired": expired,
            **({"compatibility": compatibility} if compatibility else {}),
        }
        if platform == "android":
            # #5080: only the one capability this adapter implements, and only
            # for a row the Broker actually declared as Android.
            capabilities = row.get("androidCapabilities")
            read_suffix = row.get("androidReadSuffix")
            folder_count = row.get("androidFolderCount")
            if (capabilities not in ([], ["local.filesystem.read"])
                    or read_suffix != ".txt"
                    or type(folder_count) is not int
                    or not 0 <= folder_count <= 8):
                return _response({"ok": True, "available": False, "reason": "device_directory_read_failed"})
            entry.update({
                "capabilities": list(capabilities),
                "readSuffix": read_suffix,
                "folderCount": folder_count,
            })
        seen.add(ident)
        safe.append(entry)
    # Even a valid sole connected PC is only a visual candidate; selection is
    # explicit in the browser and execution authority is never present here.
    pause_values = {row.get("usagePaused") for row in devices}
    if len(pause_values) > 1 or any(
        value is not None and type(value) is not bool for value in pause_values
    ):
        return _response({"ok": True, "available": False, "reason": "device_directory_read_failed"})
    paused = next(iter(pause_values), None)
    # A Mesh grant proves execution authority; a fresh source=mesh receipt
    # separately proves liveness. Neither a grant alone nor a browser flag
    # can claim ONLINE. Never mint an alias for a raw node reference.
    mesh_ids = {execution.device_id} if execution.ready else set()
    phone_node_refs = ({
        link.get("mesh_node_id") for link in linked
        if isinstance(link, Mapping) and link.get("device_kind") == "phone"
    } if isinstance(linked, list) else set())
    mesh_source = getattr(request.app.state, "oracle_mesh_return_source", None)
    enumerate_devices = getattr(mesh_source, "command_device_ids", None)
    if connector.ready and callable(enumerate_devices):
        # One grant per enumerated device, each its own identity round trip.
        # They are independent reads, so the whole set resolves together
        # instead of N sequential waits.
        targets = await asyncio.gather(*[
            resolve_pc_mesh_target(
                request, owner_id=uid, workspace_id=workspace_id,
                connector=connector, device_id=device_id,
            )
            for device_id in enumerate_devices(
                account_ref=connector.account_ref,
            )[:_DEVICE_LIMIT]
        ])
        for target in targets:
            if target.ready:
                mesh_ids.add(target.device_id)
    for mesh_id in sorted(mesh_ids):
        if not is_pc_device_id(mesh_id) or paused is True or mesh_id in phone_node_refs:
            continue
        mesh_row = next((row for row in safe if row["deviceId"] == mesh_id), None)
        # Requirement 6: Broker registration is not a Mesh prerequisite.
        # Receipt lookup happens only AFTER the owner-scoped execution target
        # was verified. Never enumerate raw presence rows across owners.
        receipt = None
        store = getattr(request.app.state, "mesh_device_presence_store", None)
        if callable(getattr(store, "load", None)):
            try:
                receipt = store.load(device_id=mesh_id)
                if inspect.isawaitable(receipt):
                    receipt = await receipt
            except Exception as exc:
                _log_directory_failure("device_directory_presence_receipt", exc)
        online = mesh_presence_connected(receipt, device_id=mesh_id, now=datetime.now(timezone.utc))
        if mesh_row is None and len(safe) < _DEVICE_LIMIT:
            safe.append({
                "deviceId": mesh_id, "deviceName": None, "platform": None,
                "state": "CONNECTED" if online else "ACTION_REQUIRED", "usable": online,
                "revoked": False, "expired": False,
                "executable": True, "selectable": True,
            })
        elif mesh_row is not None and not _is_phone_platform(mesh_row.get("platform")):
            mesh_row["executable"] = True
            if online and not mesh_row["revoked"] and not mesh_row["expired"]:
                mesh_row.update(state="CONNECTED", usable=True)
            mesh_row["selectable"] = mesh_row["usable"] is True
    # #5573: a PC this account linked is this account's own device, so the
    # directory names it and the browser can select it. The link is the
    # ownership proof - it was made by a code only this account could issue -
    # and liveness still comes from the server's own receipt: a linked PC
    # nothing has observed is listed as not usable, never as online. Without
    # these rows a second PC had no selectable device at all, and choosing it
    # answered 403 as if it belonged to somebody else.
    if isinstance(linked, list):
            known = {row["deviceId"] for row in safe}
            for link in linked:
                if len(safe) >= _DEVICE_LIMIT:
                    break
                if not isinstance(link, Mapping):
                    continue
                node_ref = link.get("mesh_node_id")
                if not is_pc_device_id(node_ref) or node_ref in known:
                    continue
                known.add(node_ref)
                label = link.get("label")
                alias = link.get("alias")
                receipt = None
                presence_store = getattr(
                    request.app.state, "mesh_device_presence_store", None,
                )
                if callable(getattr(presence_store, "load", None)):
                    try:
                        receipt = presence_store.load(device_id=node_ref)
                        if inspect.isawaitable(receipt):
                            receipt = await receipt
                    except Exception:
                        receipt = None
                online = mesh_presence_connected(
                    receipt, device_id=node_ref, now=datetime.now(timezone.utc),
                )
                phone_link = link.get("device_kind") == "phone"
                safe.append({
                    "deviceId": node_ref,
                    "deviceName": pc_display_label(label, alias),
                    "platform": "android" if phone_link else None,
                    "state": "CONNECTED" if online else "ACTION_REQUIRED",
                    "usable": online, "revoked": False, "expired": False,
                    "executable": not phone_link, "selectable": not phone_link,
                })
    if broker_reason and not safe:
        return _response({
            "ok": True, "available": False, "reason": broker_reason,
            "scopeStatus": connector.status,
            "brokerScope": "connector" if connector.ready else "product_fallback",
            "targetStatus": execution.status,
        })
    # #5015: the saved target is a PREFERENCE, restored per owner/workspace so
    # a new conversation/session sees the same choice. It is never a grant and
    # is never substituted: a stale/offline/revoked stored device is returned
    # as such and execution re-verifies it.
    selection_store = getattr(request.app.state, "claw_pc_device_selection_store", None)
    selected_device_id = None
    selected_usable = False
    selected_state = None
    if selection_store is not None:
        try:
            selected_device_id = await selection_store.load(
                owner_id=uid, workspace_id=workspace_id,
            )
        except Exception:
            selected_device_id = None
    if is_pc_device_id(selected_device_id):
        selected_row = next(
            (row for row in safe if row["deviceId"] == selected_device_id), None,
        )
        if selected_row is None:
            selected_usable, selected_state = False, "NOT_REGISTERED"
        else:
            selected_usable = selected_row.get("selectable", selected_row["usable"])
            selected_state = selected_row["state"]
    else:
        selected_device_id = None
    # Drive inventory is read-only display data from the production Mesh
    # queue. Join only AFTER this request has proved its own device set;
    # never enumerate inventory rows or accept a device ID from the browser.
    drive_store = getattr(request.app.state, "mesh_device_drive_store", None)
    load_drives = getattr(drive_store, "load_drives", None)
    if callable(load_drives):
        pending = [
            device for device in safe
            if not device["revoked"] and not device["expired"]
            and not _is_phone_platform(device.get("platform"))
        ]

        async def _drives(device_id: str) -> Any:
            value = load_drives(device_id=device_id)
            return await value if inspect.isawaitable(value) else value

        snapshots = await asyncio.gather(
            *[_drives(device["deviceId"]) for device in pending],
            return_exceptions=True,
        )
        await _ask_for_stale_drive_lists(drive_store, pending, snapshots)
        for device, snapshot in zip(pending, snapshots):
            if isinstance(snapshot, BaseException):
                # An unavailable inventory must not hide a usable computer or
                # invent an empty/current drive list.
                device["drivesStatus"] = "unavailable"
                continue
            try:
                device.update(_drive_snapshot_projection(snapshot, device["deviceId"]))
            except Exception:
                device["drivesStatus"] = "unavailable"
    return _response({
        "ok": True, "available": True, "ownerScoped": True,
        "scopeStatus": connector.status,
        "brokerScope": "connector" if connector.ready else "product_fallback",
        "targetStatus": execution.status,
        **({"usagePaused": paused} if paused is not None else {}),
        "devices": sorted(safe, key=lambda row: row["deviceId"]),
        **({"directoryReason": broker_reason} if broker_reason else {}),
        **({
            "selectedDeviceId": selected_device_id,
            "selectedUsable": selected_usable,
            "selectedState": selected_state,
        } if selected_device_id is not None else {}),
    })


async def _ask_for_stale_drive_lists(drive_store: Any, pending: list[dict[str, Any]],
                                    snapshots: list[Any]) -> None:
    """Looking at a connected PC's drives is the request for them.

    The store keeps a list for ten minutes and answers False inside that time, so this
    costs the PC nothing while the list is fresh. A failure here never hides a device.
    """
    ask = getattr(drive_store, "request_drive_refresh", None)
    if not callable(ask):
        return

    async def _ask(device_id: str) -> None:
        value = ask(device_id=device_id)
        if inspect.isawaitable(value):
            await value

    await asyncio.gather(
        *[_ask(device["deviceId"]) for device, snapshot in zip(pending, snapshots)
          if device.get("usable") is True and _drive_snapshot_stale(snapshot)],
        return_exceptions=True,
    )


def _drive_snapshot_stale(snapshot: Any) -> bool:
    """True when there is no usable list or it is ten minutes old: time to ask the PC again."""
    if isinstance(snapshot, BaseException):
        return True
    try:
        stamp = datetime.fromisoformat(snapshot["received_at"].replace("Z", "+00:00"))
        return not 0 <= (datetime.now(timezone.utc) - stamp).total_seconds() < DRIVE_REUSE_SECONDS
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="claw_device_directory_routes",
            stage="device_directory_drive_snapshot_stale", exc=exc)
        return True


def _drive_snapshot_projection(snapshot: Any, device_id: str) -> dict[str, Any]:
    """Keep the device response closed even if the internal store grows."""
    if snapshot is None:
        return {"drivesStatus": "pending"}
    if not isinstance(snapshot, Mapping) or snapshot.get("device_id") != device_id:
        raise ValueError("Invalid drive snapshot")
    drives = snapshot.get("drives")
    received_at = snapshot.get("received_at")
    if not isinstance(drives, list) or not isinstance(received_at, str):
        raise ValueError("Invalid drive snapshot")
    stamp = datetime.fromisoformat(received_at.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError("Invalid drive timestamp")
    projected = []
    seen = set()
    for drive in drives:
        if not isinstance(drive, Mapping):
            raise ValueError("Invalid drive")
        path, name, kind = (drive.get(key) for key in ("path", "name", "kind"))
        free, total = drive.get("free_bytes"), drive.get("total_bytes")
        if (not isinstance(path, str) or not path or path in seen
                or not isinstance(name, str)
                or kind not in ("fixed", "removable", "network", "cdrom", "ramdisk", "unknown")
                or any(value is not None and (type(value) is not int or value < 0)
                       for value in (free, total))
                or (free is not None and total is not None and free > total)):
            raise ValueError("Invalid drive")
        seen.add(path)
        projected.append({"path": path, "name": name, "kind": kind,
                          "free_bytes": free, "total_bytes": total})
    return {"drivesStatus": "ready", "drives": projected, "drivesUpdatedAt": received_at}


async def _owner_usage_mutation(request: Request, *, paused: bool) -> JSONResponse:
    # Same-origin, zero-body authenticated owner gesture, matching GitHub's
    # established CSRF/mutation contract. No client-chosen device identity.
    if (request.query_params or request.headers.get("content-length") not in (None, "", "0")
        or request.headers.get("transfer-encoding")
        or request.headers.get("origin") != expected_browser_origin(request.app.state.settings)):
        return _error(403, "pc_usage_request_rejected")
    uid = current_user_id(request) if auth_ready(request) else None
    if not uid:
        return _error(401, "pc_usage_auth_required")
    workspace_id = await _resolve_memory_workspace(request, uid)
    if not workspace_id:
        return _error(503, "pc_usage_workspace_unavailable")
    # The pause flag is stored on the canonical connector binding, so the
    # Broker write uses the same connector scope as the directory read.
    try:
        connector = await resolve_pc_connector_scope(
            request, owner_id=uid, workspace_id=workspace_id,
        )
    except Exception:
        connector = PcConnectorScope(status=PC_SCOPE_OWNER_UNAVAILABLE)
    broker_owner = connector.account_ref if connector.ready else uid
    broker_workspace = connector.workspace_ref if connector.ready else workspace_id
    source = getattr(request.app.state, "claw_device_directory_source", None)
    port = getattr(source, "set_usage", None)
    if not callable(port) or getattr(source, "configured", False) is not True:
        return _error(503, "pc_usage_unavailable")
    try:
        result = port(owner_id=broker_owner, workspace_id=broker_workspace, paused=paused)
        if inspect.isawaitable(result):
            result = await result
    except Exception:
        result = None
    if (not isinstance(result, Mapping) or result.get("ok") is not True
        or result.get("usagePaused") is not paused):
        return _error(503, "pc_usage_not_confirmed")
    return _response({"ok": True, "usagePaused": paused})


async def claw_pc_pause(request: Request) -> JSONResponse:
    return await _owner_usage_mutation(request, paused=True)


async def claw_pc_resume(request: Request) -> JSONResponse:
    return await _owner_usage_mutation(request, paused=False)


async def _rejected_selection_response(
    request: Request, *, uid: str, device_id: str,
) -> JSONResponse:
    """Tell an owned link that may not be targeted apart from a foreign id."""
    state = getattr(getattr(request, "app", None), "state", None)
    store = getattr(state, "pc_device_pairing_store", None)
    for method in ("list_links", "links_for_owner"):
        reader = getattr(store, method, None)
        if not callable(reader):
            continue
        try:
            rows = reader(user_id=uid)
            if inspect.isawaitable(rows):
                rows = await rows
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="claw_device_directory_routes",
                stage="device_directory_pc_select_links", exc=exc)
            continue
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, Mapping) or row.get("mesh_node_id") != device_id:
                continue
            kind = row.get("device_kind")
            if (kind not in (None, "", "pc") or row.get("state") != "active"
                    or row.get("paused") or row.get("paused_at")
                    or row.get("superseded_at")):
                return _error(409, "pc_selection_not_online")
    return _error(403, "pc_selection_not_owned")


async def claw_pc_select(request: Request) -> JSONResponse:
    """Persist one owner-scoped target preference from an explicit choice.

    The browser may name a device id, but this account's pairing links decide
    whether it is an active, unpaused PC link. The saved row is not an
    execution grant; every execution re-checks the owner link and connection.
    """
    if (
        request.query_params
        or request.headers.get("origin") != expected_browser_origin(request.app.state.settings)
    ):
        return _error(403, "pc_selection_request_rejected")
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "application/json":
        return _error(415, "pc_selection_json_required")
    try:
        raw = await request.body()
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="claw_device_directory_routes",
            stage="device_directory_pc_select_body", exc=exc)
        return _error(400, "pc_selection_invalid")
    if not raw or len(raw) > _MAX_SELECT_BODY_BYTES:
        return _error(413 if raw else 400, "pc_selection_invalid")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return _error(400, "pc_selection_invalid")
    if not isinstance(data, dict) or set(data) != {"device_id"}:
        return _error(422, "pc_selection_invalid")
    device_id = data.get("device_id")
    if not is_pc_device_id(device_id):
        return _error(422, "pc_selection_device_invalid")

    uid = current_user_id(request) if auth_ready(request) else None
    if not uid:
        return _error(401, "pc_selection_auth_required")
    workspace_id = await _resolve_memory_workspace(request, uid)
    if not workspace_id:
        return _error(503, "pc_selection_workspace_unavailable")
    from .pc_owner_link import (
        LINK_STATUS_UNAVAILABLE,
        LINK_STATUS_UNCONFIGURED,
        resolve_owner_pc_link,
    )

    resolution = await resolve_owner_pc_link(
        request, owner_id=uid, device_id=device_id,
    )
    if not resolution.resolved or resolution.link is None:
        if resolution.status in (LINK_STATUS_UNCONFIGURED, LINK_STATUS_UNAVAILABLE):
            return _error(503, "pc_selection_unavailable")
        return await _rejected_selection_response(request, uid=uid, device_id=device_id)
    selected_state = str(resolution.link.get("state") or "active").upper()

    store = getattr(request.app.state, "claw_pc_device_selection_store", None)
    if store is None:
        return _error(503, "pc_selection_unavailable")
    try:
        saved = await store.save(
            owner_id=uid, workspace_id=workspace_id, device_id=device_id,
            now=datetime.now(timezone.utc),
        )
    except Exception:
        saved = False
    if saved is not True:
        return _error(503, "pc_selection_not_confirmed")
    return _response({
        "ok": True,
        "selectedDeviceId": device_id,
        "selectedUsable": True,
        "selectedState": selected_state,
    })


MUTATION = True
PRODUCTION_MUTATION = True
NEW_ONLINE_AUTHORITY = False
PUBLIC_DEVICE_PAIRING = False

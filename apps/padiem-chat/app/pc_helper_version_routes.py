"""#8192: public release manifest and administrator-only observed PC versions."""
from __future__ import annotations

import logging
import os
import re
from urllib.parse import urlsplit

from starlette.responses import JSONResponse
from starlette.routing import Route

from .central_model_control_routes import _central_admin
from .view_only_privacy import view_only_masked
from .pc_device_pairing_routes import _body, _now, user_helper_config
from .auth_routes import current_user_id
from .pc_helper_rollout import DEVICE_HEADER, change_plan, device_offer, load_plan, summarize
from .pc_helper_pair_release import release_pair_from_helper
from .pc_helper_registration_routes import PATH as ADMIN_REFRESH_PATH, admin_refresh_updaters, registration_view
from .pc_helper_update import UPDATER_SHA256, updater_download_url

HELPER_VERSION_PATH = "/api/pc/helper-version"
ADMIN_PC_VERSIONS_PATH = "/api/admin/ops-pc-versions"
ADMIN_PC_ROLLOUT_PATH = ADMIN_PC_VERSIONS_PATH + "/rollout"
# First supported Windows helper release; the release builder uses CONNECT_VERSION.
MIN_SUPPORTED_VERSION = "0.3.0-rc1"
_RELEASE_VERSION = re.compile(r"[0-9][0-9A-Za-z._-]{0,63}")
_NO_STORE = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
_LOG = logging.getLogger(__name__)


def helper_manifest(state):
    pair = user_helper_config(getattr(state, "pc_pairing_user_helper_url", None),
                              getattr(state, "pc_pairing_user_helper_sha256", None))
    if pair is None:
        return None
    url, sha = pair
    try:
        parsed = urlsplit(url)
    except ValueError:
        return None
    # The release script publishes an immutable versioned object. Never expose
    # an account-specific, signed or otherwise query-bearing installation URL.
    parts = parsed.path.split("/")
    if (parsed.query or parsed.fragment or len(parts) < 3
            or parts[-1] != "padiem-user-helper.exe"
            or _RELEASE_VERSION.fullmatch(parts[-2]) is None
            or any(part in (".", "..") for part in parts)):
        return None
    parser_sha = getattr(state, "pc_pairing_user_parser_sha256", None) or ""
    manifest_sha = getattr(state, "pc_pairing_user_manifest_sha256", None) or ""
    if bool(parser_sha) != bool(manifest_sha):
        return None  # A half-configured release cannot fall back to helper-only.
    pair = release_pair_from_helper(url, parser_sha, manifest_sha) if parser_sha else {}
    if pair is None:
        return None
    return {"version": parts[-2], "sha256": sha, "download_url": url,
            "min_supported_version": MIN_SUPPORTED_VERSION, **pair}


def _updater_self_refresh_on() -> bool:
    """#9309: off unless the server environment says on (1, true or on)."""
    return (os.getenv("PC_HELPER_UPDATER_SELF_REFRESH") or "").strip().lower() in {"1", "true", "on"}


#: #9124: where the direct door answers, and the switch that opens the migration handoff.
DIRECT_DOOR_ORIGIN_ENV = "PADIEM_PC_HELPER_DIRECT_DOOR_ORIGIN"
DIRECT_MIGRATION_SWITCH = "MESH_QUEUE_PC_HELPER_DIRECT_MIGRATION"
DIRECT_DEVICE_ID = re.compile(r"pd-[0-9a-f]{8}")


def _switched_on(name: str) -> bool:
    return (os.getenv(name) or "").strip().lower() in {"1", "true", "on"}


def _bare_https_origin(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = urlsplit(value.strip())
    except ValueError:
        return None
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
            or parsed.query or parsed.fragment or parsed.port not in (None, 443)
            or parsed.path not in ("", "/")):
        return None
    return "https://" + parsed.hostname


async def _direct_path_block(request) -> dict | None:
    """#9124: one-use migration ticket for the PC that asked; off unless the switch says on.

    Only the old update path answers this, to the device id in the request header, and only for
    a link that is active, managed and has no key yet. Every refusal is no block at all.
    """
    from padiem_ai_core.pc_device_identity import is_pc_device_id

    if not _switched_on(DIRECT_MIGRATION_SWITCH):
        return None
    door = _bare_https_origin(os.getenv(DIRECT_DOOR_ORIGIN_ENV))
    settings = getattr(request.app.state, "settings", None)
    report = _bare_https_origin(getattr(settings, "public_base_url", None))
    device_id = request.headers.get(DEVICE_HEADER)
    if (door is None or report is None or not is_pc_device_id(device_id)
            or DIRECT_DEVICE_ID.fullmatch(device_id) is None):
        return None
    store = getattr(request.app.state, "pc_device_pairing_store", None)
    seal = getattr(store, "seal_direct_migration_ticket_for_device", None)
    if seal is None:
        return None
    try:
        sealed = await seal(device_id=device_id, now=_now())
    except Exception as failed:
        _LOG.info("pc_helper_direct_migration stage=seal result=unavailable type=%s",
                  type(failed).__name__)
        return None
    if (not isinstance(sealed, dict) or not isinstance(sealed.get("handle"), str)
            or not isinstance(sealed.get("expires_at"), str)):
        return None
    return {"door_origin": door, "report_origin": report,
            "ticket": sealed["handle"] + "." + sealed["expires_at"],
            "expires_at": sealed["expires_at"]}


async def pc_helper_version(request):
    manifest = helper_manifest(request.app.state)
    if manifest is None:
        return JSONResponse({"error": "helper_release_unavailable"}, status_code=503,
                            headers=_NO_STORE)
    try:
        manifest = await device_offer(request.app.state, manifest,
                                      device_id=request.headers.get(DEVICE_HEADER), install_id=True)
    except Exception:
        return JSONResponse({"error": "helper_release_unavailable"}, status_code=503, headers=_NO_STORE)
    direct = await _direct_path_block(request)
    if direct is not None:
        # #9124: this PC's own one-use migration ticket, on the old update path only.
        manifest = {**manifest, "direct_path": direct}
    if _updater_self_refresh_on():
        # #9309: the PC's updater may replace its own script by this pinned file (checked against the SHA-256 there).
        manifest = {**manifest, "updater_sha256": UPDATER_SHA256, "updater_url": updater_download_url()}
    # Device-specific and immediately revocable. No shared cached offer.
    return JSONResponse(manifest, headers=_NO_STORE)


async def admin_change_rollout(request):
    denied = await _central_admin(request)
    if denied is not None:
        return denied
    body = await _body(request)
    if (not isinstance(body, dict) or set(body) != {"action", "percent", "revision", "target_sha256"}
            or body["action"] not in ("initialize", "next", "pause", "percentage")
            or type(body["percent"]) is not int or not 1 <= body["percent"] <= 99
            or type(body["revision"]) is not int or body["revision"] < 0):
        return JSONResponse({"error": "rollout_invalid"}, status_code=400, headers=_NO_STORE)
    state = request.app.state
    try:
        plan = await load_plan(state, helper_manifest(state))
        if (plan["revision"] != body["revision"] or plan["target"]["sha256"] != body["target_sha256"]):
            return JSONResponse({"error": "rollout_changed"}, status_code=409, headers=_NO_STORE)
        try:
            changed = change_plan(plan, body["action"], body["percent"])
        except ValueError:
            return JSONResponse({"error": "rollout_invalid_transition"}, status_code=409, headers=_NO_STORE)
        saved = await state.pc_device_pairing_store.save_helper_rollout(
            plan=changed, revision=plan["revision"], now=_now())
        if not saved:
            return JSONResponse({"error": "rollout_changed"}, status_code=409, headers=_NO_STORE)
        audit = getattr(state, "ops_audit_store", None)
        if audit is not None:
            await audit.append(actor_user_id=current_user_id(request), action="helper_rollout_change",
                               target_type="helper_release", target_id=plan["target"]["version"],
                               detail={"stage": changed["stage"], "percent": changed["percent"]})
        return JSONResponse({"ok": True}, headers=_NO_STORE)
    except Exception:
        return JSONResponse({"error": "rollout_unavailable"}, status_code=503, headers=_NO_STORE)


async def admin_ops_pc_versions(request):
    denied = await _central_admin(request)
    if denied is not None:
        return denied
    state = request.app.state
    pairing = getattr(state, "pc_device_pairing_store", None)
    store = getattr(state, "mesh_device_drive_store", None)
    manifest = helper_manifest(state)
    try:
        devices = await pairing.list_active_device_ids()
        labels = {}
        try:
            prefs = await pairing.list_helper_update_preferences(user_id=current_user_id(request))
            labels = {item["mesh_node_id"]: item.get("label") for item in prefs
                      if isinstance(item, dict) and item.get("mesh_node_id")}
        except Exception:
            labels = {}
        rows, observations = [], {}
        from .pc_helper_evidence import ensure_helper_reports

        await ensure_helper_reports(state, devices, wait=False)  # ask for the old ones, show what is stored
        for device in devices:
            row = await store.load_helper_ready(device_id=device, include_versions=True)
            row = row or {}
            observations[device] = row
            observation = row.get("state") or {}
            build = observation.get("helper_build")
            sha = row.get("helper_sha256")
            # Old reports have only the short build fingerprint. Never infer
            # a release version from an unmatched or truncated digest.
            version = manifest["version"] if manifest and sha == manifest["sha256"] else row.get("helper_version")
            rows.append({"device_id": device, "display_name": labels.get(device),
                         "helper_version": version,
                         "helper_build": build, "mesh_agent_version": row.get("mesh_agent_version"),
                         "update_result": observation.get("update_result"),
                         "last_healthy_at": row.get("last_healthy_at"),
                         "received_at": row.get("received_at"),
                         **({"update_registration_error": observation["update_registration_error"]}
                            if observation.get("update_registration_error") else {})})
        if callable(getattr(pairing, "is_managed_link", None)) and callable(getattr(store, "load_updater_registration", None)):
            for item in rows:
                item["updater_registration"] = await registration_view(
                    request, device=item["device_id"], row=observations[item["device_id"]], now=_now())
        rollout = None
        if manifest and callable(getattr(pairing, "load_helper_rollout", None)):
            plan = await load_plan(state, manifest)
            managed = set(await pairing.list_managed_device_ids())
            outcomes = await store.load_rollout_outcomes(sha256=manifest["sha256"])
            rollout = {**plan, "groups": summarize(plan, devices, managed, observations, outcomes)}
    except Exception:
        return JSONResponse({"error": "pc_versions_unavailable"}, status_code=503,
                            headers=_NO_STORE)
    # #9555: 보기 전용 세션에는 기기 라벨(display_name)도 회원 식별 값처럼 가린다.
    return JSONResponse(
        view_only_masked(request, {"ok": True, "devices": rows, "rollout": rollout}),
        headers=_NO_STORE,
    )


def register_pc_helper_version_routes(routes: list) -> None:
    from .pc_helper_update_routes import register_helper_update_routes

    register_helper_update_routes(routes)
    routes.extend([
        Route(HELPER_VERSION_PATH, pc_helper_version, methods=["GET"]),
        Route(ADMIN_PC_VERSIONS_PATH, admin_ops_pc_versions, methods=["GET"]),
        Route(ADMIN_PC_ROLLOUT_PATH, admin_change_rollout, methods=["POST"]),
        Route(ADMIN_REFRESH_PATH, admin_refresh_updaters, methods=["POST"]),
    ])

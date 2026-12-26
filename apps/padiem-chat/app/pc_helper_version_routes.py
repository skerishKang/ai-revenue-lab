"""#8192: public release manifest and administrator-only observed PC versions."""
from __future__ import annotations

import logging

import os
import re
from urllib.parse import urlsplit

from starlette.responses import JSONResponse
from starlette.routing import Route

from padiem_ai_core.pc_helper_ready import install_record_state

from .central_model_control_routes import _central_admin
from .view_only_privacy import view_only_masked
from .pc_device_pairing_routes import _body, _now, user_helper_config
from .auth_routes import current_user_id
from .pc_helper_candidate import CandidateMismatch, verify_published
from .pc_helper_rollout import (
    DEFAULT_PERCENT, DEVICE_HEADER, adopt_plan, change_plan, load_plan, stored_plan, summarize, updater_offer,
    RolloutNotRecorded,
)
from .pc_helper_pair_release import release_pair_from_helper
from .pc_helper_registration_routes import PATH as ADMIN_REFRESH_PATH, admin_refresh_updaters, registration_view
from .pc_helper_update import UPDATER_SHA256, updater_download_url
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

HELPER_VERSION_PATH = "/api/pc/helper-version"
ADMIN_PC_VERSIONS_PATH = "/api/admin/ops-pc-versions"
ADMIN_PC_ROLLOUT_PATH = ADMIN_PC_VERSIONS_PATH + "/rollout"
# First supported Windows helper release; the release builder uses CONNECT_VERSION.
MIN_SUPPORTED_VERSION = "0.3.0-rc1"
_RELEASE_VERSION = re.compile(r"[0-9][0-9A-Za-z._-]{0,63}")
_NO_STORE = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}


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


async def pc_helper_version(request):
    manifest = helper_manifest(request.app.state)
    if manifest is None:
        return JSONResponse({"error": "helper_release_unavailable"}, status_code=503,
                            headers=_NO_STORE)
    try:
        manifest = await updater_offer(request.app.state, manifest,
                                       device_id=request.headers.get(DEVICE_HEADER))
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="pc_helper_version_routes", stage="helper_version_manifest", exc=exc)
        return JSONResponse({"error": "helper_release_unavailable"}, status_code=503, headers=_NO_STORE)
    if manifest is None:
        return JSONResponse({"error": "helper_release_unavailable"}, status_code=503, headers=_NO_STORE)
    if _updater_self_refresh_on():
        # #9309: the PC's updater may replace its own script by this pinned file (checked against the SHA-256 there).
        manifest = {**manifest, "updater_sha256": UPDATER_SHA256, "updater_url": updater_download_url()}
    # Device-specific and immediately revocable. No shared cached offer.
    return JSONResponse(manifest, headers=_NO_STORE)


def _refused(code, status=409):
    return JSONResponse({"error": code}, status_code=status, headers=_NO_STORE)


_ADOPT_KEYS = {"action", "revision", "candidate_sha256", "candidate_manifest_sha256"}
_STAGE_KEYS = {"action", "percent", "revision", "target_sha256"}


def _rollout_body(body) -> bool:
    if not isinstance(body, dict) or type(body.get("revision")) is not int or body["revision"] < 0:
        return False
    if body.get("action") == "adopt":
        return set(body) == _ADOPT_KEYS
    return (set(body) == _STAGE_KEYS and body["action"] in ("next", "pause", "percentage")
            and type(body["percent"]) is int and 1 <= body["percent"] <= 99)


async def _adoption(state, body):
    """The row this adoption writes, or the refusal. Nothing is written here."""
    candidate = helper_manifest(state)
    row = await state.pc_device_pairing_store.load_helper_rollout()
    plan = None if row is None or candidate is None else stored_plan(row, candidate)
    if candidate is None:
        return None, _refused("candidate_incomplete")
    if ((row["revision"] if row else 0) != body["revision"]
            or candidate["sha256"] != body["candidate_sha256"]
            or candidate.get("release_manifest_sha256") != body["candidate_manifest_sha256"]):
        return None, _refused("rollout_changed")
    try:
        changed = adopt_plan(plan, candidate)
        await verify_published(candidate, transport=getattr(state, "pc_helper_candidate_transport", None))
    except CandidateMismatch as exc:
        _LOG.warning("pc_helper_candidate_mismatch reason=%s", exc)
        return None, _refused("candidate_files_mismatch")
    except ValueError as exc:
        return None, _refused(str(exc))
    return changed, None


async def _stage_change(state, body):
    try:
        plan = await load_plan(state, helper_manifest(state))
        if plan["revision"] != body["revision"] or plan["target"]["sha256"] != body["target_sha256"]:
            return None, _refused("rollout_changed")
    except RolloutNotRecorded:
        return None, _refused("rollout_not_recorded")
    try:
        return change_plan(plan, body["action"], body["percent"]), None
    except ValueError:
        return None, _refused("rollout_invalid_transition")


async def admin_change_rollout(request):
    denied = await _central_admin(request)
    if denied is not None:
        return denied
    body = await _body(request)
    if not _rollout_body(body):
        return _refused("rollout_invalid", 400)
    state = request.app.state
    try:
        changed, refusal = await (_adoption if body["action"] == "adopt" else _stage_change)(state, body)
        if refusal is not None:
            return refusal
        saved = await state.pc_device_pairing_store.save_helper_rollout(
            plan=changed, revision=body["revision"], now=_now())
        if not saved:
            return _refused("rollout_changed")
        audit = getattr(state, "ops_audit_store", None)
        if audit is not None:
            await audit.append(actor_user_id=current_user_id(request), action="helper_rollout_change",
                               target_type="helper_release", target_id=changed["target"]["version"],
                               detail={"change": body["action"], "stage": changed["stage"],
                                       "percent": changed["percent"],
                                       "stable": changed["stable"] and changed["stable"]["version"]})
        return JSONResponse({"ok": True}, headers=_NO_STORE)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="pc_helper_version_routes", stage="admin_change_rollout", exc=exc)
        return _refused("rollout_unavailable", 503)


def _candidate_view(plan, candidate):
    """What waits to be adopted, or None when the recorded target is the candidate."""
    if plan is not None and not plan["candidate_pending"]:
        return None
    refusal = None
    try:
        adopt_plan(plan, candidate)
    except ValueError as exc:
        refusal = str(exc)
    return {"version": candidate["version"], "sha256": candidate["sha256"],
            "release_manifest_sha256": candidate.get("release_manifest_sha256"), "refusal": refusal}


async def _rollout_view(state, manifest, devices, observations):
    pairing, store = state.pc_device_pairing_store, state.mesh_device_drive_store
    row = await pairing.load_helper_rollout()
    plan = None if row is None else stored_plan(row, manifest)
    shown = plan or {"initialized": False, "revision": 0, "stage": None, "percent": DEFAULT_PERCENT,
                     "stable": None, "target": None}
    managed = set(await pairing.list_managed_device_ids())
    outcomes = await store.load_rollout_outcomes(sha256=plan["target"]["sha256"]) if plan else {}
    return {**shown, "candidate": _candidate_view(plan, manifest),
            "groups": summarize(shown, devices, managed, observations, outcomes)}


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
                            if observation.get("update_registration_error") else {}),
                         **{name: observation[name] for name in ("update_failed_step", "update_failed_error")
                            if observation.get(name)},
                         **({"install_record": recorded}
                            if row.get("received_at") and (recorded := install_record_state(observation)) != "installed"
                            else {})})
        if callable(getattr(pairing, "is_managed_link", None)) and callable(getattr(store, "load_updater_registration", None)):
            for item in rows:
                item["updater_registration"] = await registration_view(
                    request, device=item["device_id"], row=observations[item["device_id"]], now=_now())
        rollout = None
        if manifest and callable(getattr(pairing, "load_helper_rollout", None)):
            rollout = await _rollout_view(state, manifest, devices, observations)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="pc_helper_version_routes", stage="admin_pc_versions", exc=exc)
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

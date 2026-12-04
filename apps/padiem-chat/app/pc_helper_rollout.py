"""Release selection: an offer is metadata, never a PC authorization grant."""
from __future__ import annotations

import hashlib
from types import SimpleNamespace

from padiem_ai_core.pc_device_identity import is_pc_device_id

from .pc_helper_update_policy import version_parts

STAGES = ("internal", "percentage", "all", "paused")
DEFAULT_PERCENT = 10
DEVICE_HEADER = "X-Padiem-Device-Id"


def cohort(device_id, managed, percent):
    if managed:
        return "internal"
    if is_pc_device_id(device_id):
        bucket = int.from_bytes(hashlib.sha256(device_id.encode("ascii")).digest()[:8], "big") % 100
        if bucket < percent:
            return "percentage"
    return "remaining"


def _snapshot(manifest):
    from .pc_helper_pair_release import has_pair
    keys = ("version", "sha256", "download_url")
    if has_pair(manifest):
        keys += ("parser_sha256", "parser_download_url", "release_manifest_sha256", "release_manifest_url")
    return {key: manifest[key] for key in keys}


def _checked_snapshot(value, minimum):
    from .pc_helper_version_routes import helper_manifest

    from .pc_helper_pair_release import paired_or_legacy, has_pair
    if (not isinstance(value, dict) or not paired_or_legacy(value)
            or set(value) != set(_snapshot(value))):
        raise ValueError("invalid release snapshot")
    actual = helper_manifest(SimpleNamespace(
        pc_pairing_user_helper_url=value["download_url"],
        pc_pairing_user_helper_sha256=value["sha256"],
        pc_pairing_user_parser_sha256=value.get("parser_sha256", "") if has_pair(value) else "",
        pc_pairing_user_manifest_sha256=value.get("release_manifest_sha256", "") if has_pair(value) else "",
    ))
    if actual is None or _snapshot(actual) != value or version_parts(value["version"]) is None:
        raise ValueError("invalid release snapshot")
    return {**value, "min_supported_version": minimum}


def effective_plan(row, candidate):
    """The last all-stage release becomes the baseline for the next release."""
    if candidate is None:
        raise ValueError("release unavailable")
    minimum = candidate["min_supported_version"]
    if version_parts(candidate["version"]) is None or version_parts(minimum) is None:
        raise ValueError("invalid release version")
    if version_parts(candidate["version"]) < version_parts(minimum):
        raise ValueError("release is below the minimum")
    if row is None:
        return {"initialized": False, "revision": 0, "stage": "all",
                "percent": DEFAULT_PERCENT, "stable": candidate, "target": candidate,
                "parser_previous_verified": False}
    plan = row["plan"]
    required = {"stage", "percent", "stable", "target"}
    if (not isinstance(plan, dict) or not required <= set(plan)
            or set(plan) - required - {"parser_previous_verified"}
            or type(plan.get("parser_previous_verified", False)) is not bool
            or plan["stage"] not in STAGES or type(plan["percent"]) is not int
            or not 1 <= plan["percent"] <= 99):
        raise ValueError("invalid rollout")
    stable = _checked_snapshot(plan["stable"], minimum)
    target = _checked_snapshot(plan["target"], minimum)
    stage, percent = plan["stage"], plan["percent"]
    previous_verified = plan.get("parser_previous_verified", False)
    if _snapshot(target) != _snapshot(candidate):
        # Only an all-stage target proves the immediately preceding fully
        # offered release. Superseding an unfinished rollout loses that proof.
        previous_verified = stage == "all"
        if previous_verified:
            stable = target
        if version_parts(candidate["version"]) <= version_parts(stable["version"]):
            # A versioned artifact must not silently change bytes or go backwards.
            if _snapshot(candidate) != _snapshot(stable):
                raise ValueError("non-monotonic release")
        if candidate["version"] == target["version"]:
            raise ValueError("release identity changed")
        target, stage = candidate, "paused" if stage == "paused" else "internal"
    return {"initialized": True, "revision": row["revision"], "stage": stage,
            "percent": percent, "stable": stable, "target": target,
            "parser_previous_verified": previous_verified}


def offer(plan, *, device_id=None, managed=False):
    stable, target = plan["stable"], plan["target"]
    # A raised minimum supersedes every rollout stage, including pause.
    if version_parts(stable["version"]) < version_parts(target["min_supported_version"]):
        return target
    group = cohort(device_id, managed, plan["percent"])
    stage = plan["stage"]
    if stage == "all" or (stage == "internal" and group == "internal") or (
            stage == "percentage" and group in ("internal", "percentage")):
        return target
    return stable


def change_plan(plan, action, percent):
    """Only bounded state changes; candidates and URLs come from deployment config."""
    stage = plan["stage"]
    if action == "initialize" and not plan["initialized"]:
        stage = "all"
    elif not plan["initialized"]:
        raise ValueError("initialize rollout first")
    elif action == "next":
        stage = {"paused": "internal", "internal": "percentage", "percentage": "all"}.get(stage)
        if stage is None:
            raise ValueError("already fully open")
    elif action == "pause":
        stage = "paused"
    elif action != "percentage":
        raise ValueError("invalid rollout action")
    return {"stage": stage, "percent": percent,
            "stable": _snapshot(plan["stable"]), "target": _snapshot(plan["target"]),
            "parser_previous_verified": plan.get("parser_previous_verified", False)}


async def load_plan(state, candidate):
    pairing = getattr(state, "pc_device_pairing_store", None)
    getter = getattr(pairing, "load_helper_rollout", None)
    row = await getter() if callable(getter) else None
    return effective_plan(row, candidate)


async def _read_reports_for_install_lookup(state, pairing, device_id):
    """A standalone installer names itself by an install id, which only a PC's helper report knows.

    The lookup accepts a report no older than 180 s, and no round keeps one. For the connected PCs it
    could be, ask for the old ones (once per PC however many installers ask) and wait for them.
    """
    import re

    if not isinstance(device_id, str) or not re.fullmatch(r"[0-9a-fA-F]{32}|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", device_id):
        return
    lister = getattr(pairing, "list_active_device_ids", None)
    if not callable(lister):
        return
    from .pc_helper_evidence import ensure_helper_reports

    try:
        await ensure_helper_reports(state, await lister())
    except Exception:
        return


async def device_offer(state, candidate, *, device_id=None, install_id=False):
    plan = await load_plan(state, candidate)
    return await _device_offer_from_plan(state, plan, device_id=device_id, install_id=install_id)


async def _device_offer_from_plan(state, plan, *, device_id=None, install_id=False):
    if not plan["initialized"] or plan["stage"] in ("all", "paused"):
        return offer(plan)
    pairing = state.pc_device_pairing_store
    if install_id:
        await _read_reports_for_install_lookup(state, pairing, device_id)
    if is_pc_device_id(device_id):
        resolved = await pairing.resolve_helper_rollout_device(device_id=device_id, install_id=install_id)
        if isinstance(resolved, dict):
            return offer(plan, device_id=resolved["device_id"], managed=resolved["managed"])
    return offer(plan)


async def device_document_offers(state, candidate, *, device_id):
    """The device offer and its one trusted, fully rolled-out predecessor.

    Stable is the persisted last all-stage release, promoted by effective_plan
    on rollover. Do not infer old hashes from the device or version arithmetic.
    A paused/older offer must not admit the unoffered target, and a raised
    minimum must not be bypassed. A legacy or superseded incomplete rollout
    without proof of its predecessor cannot admit an older release.
    """
    from .pc_helper_pair_release import has_pair

    plan = await load_plan(state, candidate)
    offered = await _device_offer_from_plan(state, plan, device_id=device_id)
    stable = plan["stable"]
    previous = None
    if (plan["initialized"] and plan.get("parser_previous_verified") is True
            and offered == plan["target"] and has_pair(stable)
            and version_parts(offered["min_supported_version"]) <= version_parts(stable["version"])
            < version_parts(offered["version"])):
        previous = stable
    return offered, previous


def summarize(plan, devices, managed_ids, observations, outcomes):
    groups = {name: {"total": 0, "updated": 0, "failed": 0, "rollback": 0}
              for name in ("internal", "percentage", "remaining")}
    for device in devices:
        group = groups[cohort(device, device in managed_ids, plan["percent"])]
        group["total"] += 1
        if observations.get(device, {}).get("helper_sha256") == plan["target"]["sha256"]:
            group["updated"] += 1
        outcome = outcomes.get(device)
        if outcome in ("failed", "rollback"):
            group[outcome] += 1
    return groups

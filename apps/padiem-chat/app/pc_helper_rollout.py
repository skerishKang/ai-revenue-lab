"""Release selection: an offer is metadata, never a PC authorization grant.

The recorded row is the one authority. The deployment environment names only a
candidate; it reaches a PC after an administrator adopts it, and that decision
is written once. Reading never recomputes a stage or a target.
"""
from __future__ import annotations

import hashlib
import logging
from types import SimpleNamespace

from padiem_ai_core.pc_device_identity import is_pc_device_id

from .pc_helper_update_policy import version_parts

_LOG = logging.getLogger(__name__)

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


class RolloutNotRecorded(ValueError):
    """No administrator has recorded a release yet, so no PC is offered one."""


def stored_plan(row, candidate):
    """The recorded row exactly as written, plus whether another candidate waits.

    ``stable`` is None until the first release has been opened to every PC.
    """
    if candidate is None:
        raise ValueError("release unavailable")
    if row is None:
        raise RolloutNotRecorded("no release recorded")
    minimum = candidate["min_supported_version"]
    plan = row["plan"]
    required = {"stage", "percent", "stable", "target"}
    if (not isinstance(plan, dict) or not required <= set(plan)
            or set(plan) - required - {"parser_previous_verified"}
            or type(plan.get("parser_previous_verified", False)) is not bool
            or plan["stage"] not in STAGES or type(plan["percent"]) is not int
            or not 1 <= plan["percent"] <= 99):
        raise ValueError("invalid rollout")
    target = _checked_snapshot(plan["target"], minimum)
    return {"initialized": True, "revision": row["revision"], "stage": plan["stage"],
            "percent": plan["percent"], "target": target,
            "stable": None if plan["stable"] is None else _checked_snapshot(plan["stable"], minimum),
            "parser_previous_verified": plan.get("parser_previous_verified", False),
            "candidate_pending": _snapshot(target) != _snapshot(candidate)}


def adopt_plan(plan, candidate):
    """The row one adoption writes: internal PCs first, and a pause stays a pause."""
    from .pc_helper_pair_release import has_pair

    if candidate is None or not has_pair(candidate) or version_parts(candidate["version"]) is None:
        raise ValueError("candidate_incomplete")
    version = version_parts(candidate["version"])
    if version < version_parts(candidate["min_supported_version"]):
        raise ValueError("candidate_below_minimum")
    if plan is None:
        return {"stage": "internal", "percent": DEFAULT_PERCENT, "stable": None,
                "target": _snapshot(candidate), "parser_previous_verified": False}
    if any(known and version <= version_parts(known["version"]) for known in (plan["target"], plan["stable"])):
        # Also refuses the same version with other bytes.
        raise ValueError("candidate_not_newer")
    # Only an all-stage target proves the immediately preceding fully offered
    # release. Superseding an unfinished rollout loses that proof.
    opened = plan["stage"] == "all"
    stable = plan["target"] if opened else plan["stable"]
    return {"stage": "paused" if plan["stage"] == "paused" else "internal", "percent": plan["percent"],
            "stable": stable and _snapshot(stable), "target": _snapshot(candidate),
            "parser_previous_verified": opened}


def offer(plan, *, device_id=None, managed=False):
    """The release this PC's group is given, or None when it is given nothing."""
    stable, target = plan["stable"], plan["target"]
    if version_parts(target["version"]) < version_parts(target["min_supported_version"]):
        return None  # Nothing recorded meets the minimum; a newer release must be adopted.
    # A raised minimum supersedes every rollout stage, including pause.
    if stable and version_parts(stable["version"]) < version_parts(target["min_supported_version"]):
        return target
    group = cohort(device_id, managed, plan["percent"])
    stage = plan["stage"]
    if stage == "all" or (stage == "internal" and group == "internal") or (
            stage == "percentage" and group in ("internal", "percentage")):
        return target
    return stable


def change_plan(plan, action, percent):
    """Only bounded stage changes of the recorded release; adoption is adopt_plan."""
    stage = plan["stage"]
    if action == "next":
        stage = {"paused": "internal", "internal": "percentage", "percentage": "all"}.get(stage)
        if stage is None:
            raise ValueError("already fully open")
    elif action == "pause":
        stage = "paused"
    elif action != "percentage":
        raise ValueError("invalid rollout action")
    return {"stage": stage, "percent": percent,
            "stable": plan["stable"] and _snapshot(plan["stable"]), "target": _snapshot(plan["target"]),
            "parser_previous_verified": plan.get("parser_previous_verified", False)}


async def load_plan(state, candidate):
    pairing = getattr(state, "pc_device_pairing_store", None)
    return stored_plan(await pairing.load_helper_rollout(), candidate)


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


async def device_offer(state, candidate, *, device_id=None):
    plan = await load_plan(state, candidate)
    return await _device_offer_from_plan(state, plan, device_id=device_id)


async def _resolved(state, device_id, install_id):
    pairing = state.pc_device_pairing_store
    if install_id:
        await _read_reports_for_install_lookup(state, pairing, device_id)
    if not is_pc_device_id(device_id):
        return None
    found = await pairing.resolve_helper_rollout_device(device_id=device_id, install_id=install_id)
    return found if isinstance(found, dict) else None


async def _installed_version(state, plan, device_id):
    """The release this PC last reported, or None when that is not known."""
    row = await state.mesh_device_drive_store.load_helper_ready(device_id=device_id, include_versions=True)
    if not isinstance(row, dict):
        return None
    for known in (plan["target"], plan["stable"]):
        if known and row.get("helper_sha256") == known["sha256"]:
            return version_parts(known["version"])
    return version_parts(row.get("helper_version"))


async def updater_offer(state, candidate, *, device_id=None):
    """What an installed updater is given, or None: never below what the PC reported.

    The updater skips an older release on its normal path, but its self-repair
    installs whatever it is offered, so the server must not offer one.
    """
    plan = await load_plan(state, candidate)
    found = await _resolved(state, device_id, True)
    if found is None:
        return offer(plan)
    given = offer(plan, device_id=found["device_id"], managed=found["managed"])
    installed = await _installed_version(state, plan, found["device_id"])
    if given and installed and version_parts(given["version"]) < installed:
        _LOG.info("pc_helper_lower_version_withheld offered=%s", given["version"])
        return None
    return given


async def _device_offer_from_plan(state, plan, *, device_id=None):
    if plan["stage"] in ("all", "paused"):
        return offer(plan)
    found = await _resolved(state, device_id, False)
    if found is None:
        return offer(plan)
    return offer(plan, device_id=found["device_id"], managed=found["managed"])


async def device_document_offers(state, candidate, *, device_id):
    """The device offer and its one trusted, fully rolled-out predecessor.

    Stable is the persisted last all-stage release, written when the next one
    was adopted. Do not infer old hashes from the device or version arithmetic.
    A paused/older offer must not admit the unoffered target, and a raised
    minimum must not be bypassed. A legacy or superseded incomplete rollout
    without proof of its predecessor cannot admit an older release.
    """
    from .pc_helper_pair_release import has_pair

    plan = await load_plan(state, candidate)
    offered = await _device_offer_from_plan(state, plan, device_id=device_id)
    stable = plan["stable"]
    previous = None
    if (plan["parser_previous_verified"] is True
            and offered == plan["target"] and has_pair(stable)
            and version_parts(offered["min_supported_version"]) <= version_parts(stable["version"])
            < version_parts(offered["version"])):
        previous = stable
    return offered, previous


def summarize(plan, devices, managed_ids, observations, outcomes):
    target = plan["target"]["sha256"] if plan["target"] else None
    groups = {name: {"total": 0, "updated": 0, "failed": 0, "rollback": 0}
              for name in ("internal", "percentage", "remaining")}
    for device in devices:
        group = groups[cohort(device, device in managed_ids, plan["percent"])]
        group["total"] += 1
        if target and observations.get(device, {}).get("helper_sha256") == target:
            group["updated"] += 1
        outcome = outcomes.get(device)
        if outcome in ("failed", "rollback"):
            group[outcome] += 1
    return groups

"""#9496: Chat-host reads and the dispatch of the updater self-heal lane.

Scope and rules are in ``pc_updater_self_heal``. Only passive reads of what the server
already stores happen here (links, presence, the last stored report); the PC is asked
nothing. The one thing sent is ``registration_command()``, through the same journal,
claims, audit and receipt reconciliation the managed lane uses.
"""
from __future__ import annotations

from padiem_ai_core.pc_device_identity import is_pc_device_id
from starlette.requests import Request

from . import pc_helper_maintenance_host as host
from .oracle_mesh_contract import EXECUTION_MODE_MESH
from .pc_helper_auto_update import self_heal_enabled
from .pc_updater_self_heal import (
    RETRY_AFTER, admit_self_heal, authorize_self_heal, evidence, lane_for, latest_verified, load_history,
    plan_attempt,
)

#: Reasons an expected, ordinary state keeps a PC waiting; the admin column shows the last one.
WAITING = frozenset({
    "offline", "owner_auto_update_off", "owner_missing", "owner_ambiguous", "link_missing",
    "owner_setting_missing", "owner_setting_invalid", "owner_unresolved", "scope_subject",
    "target_mismatch", "oracle_mesh_unconfigured", "reservation_denied", "retry_waits", "in_flight",
    "updater_unreadable",
})


def _waiting(state):
    table = getattr(state, "pc_self_heal_waiting", None)
    if not isinstance(table, dict):
        table = {}
        state.pc_self_heal_waiting = table
    return table


#: Verdicts that stay true for hours (a shared PC stays shared, a current PC stays current, an owner without a
#: session stays without one): the PC is not read again for one retry period and its round line is written once
#: per period. Offline and the transient refusals are not held, so a PC that comes back is healed on the next round.
HELD = frozenset({
    "owner_missing", "owner_ambiguous", "link_missing", "owner_setting_missing", "owner_setting_invalid",
    "owner_auto_update_off", "owner_unresolved", "device_unverified", "managed_pc", "helper_not_installed",
    "already_current", "already_verified", "reinstall_required", "attempts_exhausted", "retry_waits",
})


def _holds(state):
    """Per PC: the held verdict and the moment it is looked at again."""
    table = getattr(state, "pc_self_heal_holds", None)
    if not isinstance(table, dict):
        table = {}
        state.pc_self_heal_holds = table
    return table


def _note(state, device, reason):
    table = _waiting(state)
    if reason in WAITING:
        table[device] = reason
    else:
        table.pop(device, None)


async def collect_authority_facts(request, device, now, report):
    """The server-owned facts that authorise one unmanaged PC. Reads only; no PC is contacted."""
    state = request.app.state
    pairing = state.pc_device_pairing_store
    report["outcome"] = "resolve_device"
    resolved = await pairing.resolve_helper_rollout_device(device_id=device, install_id=False)
    unmanaged = (isinstance(resolved, dict) and resolved.get("device_id") == device
                 and resolved.get("managed") is False)
    report["managed"] = "no" if unmanaged else "no_or_unverified"
    scope = await pairing.device_scope(device_id=device)
    accounts = scope.get("account_refs") if isinstance(scope, dict) else None
    owner = accounts[0] if isinstance(accounts, list) and len(accounts) == 1 else None
    shared = isinstance(accounts, list) and bool(accounts) and owner is None
    report["owner_link"] = "single" if owner else "ambiguous" if shared else "missing_or_invalid"
    links = await pairing.links_for_owner(user_id=owner) if owner else []
    preferences = await pairing.list_helper_update_preferences(user_id=owner) if owner else []
    online = (await host._presence_view(state.mesh_device_presence_store, device_id=device, now=now))["online"]
    report["online"] = host._known_flag(online)
    return dict(device_id=device, unmanaged=unmanaged, accounts=accounts, links=links,
                preferences=preferences, online=online)


async def self_heal_target(request, session, intent):
    """The one PC this owner's active link names; ``(None, reason)`` otherwise.

    The updater refresh touches no user folder, so the link needs no approved folder (a
    new link starts with none). The target is still the owner's own link and node, and an
    owner scope that is readable must belong to the same subject.
    """
    state = request.app.state
    source = getattr(state, "oracle_mesh_return_source", None)
    if (source is None or getattr(source, "configured", False) is not True
            or getattr(source, "execution_mode", None) != EXECUTION_MODE_MESH):
        return None, "oracle_mesh_unconfigured"
    node = intent.device_id
    try:
        scope = await host.mode_connector_read(
            state.control_plane_identity_authority, "owner_scope", session_id=session.session_id)
    except Exception:
        scope = None  # the dispatch then verifies the exact active pairing itself
    if isinstance(scope, dict) and scope.get("account_ref") and scope.get("workspace_ref"):
        if scope.get("owner_subject_id") != session.subject.subject_id:
            return None, "scope_subject"
    address_of = getattr(source, "mesh_node_ref_for_device", None)
    addressed = address_of(device_id=node) if callable(address_of) else None
    node_ref = addressed if isinstance(addressed, str) and addressed else node
    if not is_pc_device_id(node_ref):
        return None, "target_mismatch"
    return {"node_ref": node_ref, "device_id": node, "link_id": intent.link_id}, None


async def self_heal_recheck(request, env, intent, session, target):
    """Run immediately before the dispatch row is written: every authority fact again, live."""
    facts = await collect_authority_facts(request, intent.device_id, host._now(), {})
    owner, link_id, _reason = authorize_self_heal(env=env, **facts)
    if owner != intent.user_id or link_id != intent.link_id:
        return False
    async with host.maintenance_owner_context(request.app, intent.user_id) as current:
        if (current.session_id != session.session_id or current.tenant_id != session.tenant_id
                or current.subject.subject_id != session.subject.subject_id):
            return False
        again, _refusal = await self_heal_target(request, current, intent)
        return again == target


async def consider_unmanaged_device(app, env, store, device, *, now=None, report=None):
    """One unmanaged PC, never a client-supplied device or command."""
    request = Request({"type": "http", "app": app, "headers": []})
    state = app.state
    now = now or host._now()
    report = report if report is not None else host._diagnostic()
    if not self_heal_enabled(env):
        report["outcome"] = "switch_off"
        return
    holds = _holds(state)
    held = holds.get(device)
    if held is not None and held[1] > now:
        report["outcome"] = held[0]
        return

    def verdict(reason):
        """The PC is not sent to now. A stable reason holds it; any other reason is looked at again next round."""
        report["outcome"] = reason
        _note(state, device, reason)
        if reason in HELD:
            holds[device] = (reason, now + RETRY_AFTER)
        else:
            holds.pop(device, None)

    history = await load_history(store, device)
    ordinal, why = plan_attempt(history, now=now)
    if ordinal is None:
        return verdict(why)
    observation = await state.mesh_device_drive_store.load_helper_ready(device_id=device, include_versions=True)
    host._observation_diagnostic(report, observation, device, now)
    verified_at = latest_verified(history)
    seen = evidence(observation, device, newer_than=verified_at)
    report["maintenance_candidate"] = "self_heal_" + seen
    if seen in ("current", "not_installed", "unreadable") or (seen == "unknown" and verified_at is not None):
        return verdict({"current": "already_current", "not_installed": "helper_not_installed"}.get(
            seen, "updater_unreadable" if verified_at is None else "already_verified"))
    facts = await collect_authority_facts(request, device, now, report)
    intent, reason = admit_self_heal(env=env, **facts, observation=observation, ordinal=ordinal,
                                     verified_at=verified_at)
    if intent is None:
        return verdict(reason)
    if not await store.reservable(device_id=device, source_sha256=intent.source_sha256):
        return verdict("reservation_denied")
    lane = lane_for(intent.source_sha256)
    try:
        report["outcome"] = "resolve_owner_session"
        async with host.maintenance_owner_context(app, intent.user_id) as session:
            report.update(owner_session="yes", outcome="check_owner_authority")
            target, refusal = await self_heal_target(request, session, intent)
            if target is None:
                report["owner_authority"] = "denied"
                return verdict(refusal)
            report.update(owner_authority="passed", outcome="reserve_attempt")
            claim = await store.reserve(device_id=device, source_sha256=intent.source_sha256,
                                        now=host._stamp(now))
            if claim is None:
                return verdict("reservation_denied")
            await store.begin(claim, intent, now)
            holds.pop(device, None)
            _note(state, device, None)
            # The audit row names what the decision rested on, before anything is sent.
            await host._notice(state, device, claim.token, "evidence_" + seen, failure=False, lane=lane)
            report["outcome"] = "dispatch_attempted"
            await host._dispatch(request, env, store, claim, intent, target, session, None, now)
    except ValueError as exc:
        if str(exc) == "maintenance_owner_unresolved":
            report["owner_session"] = "no"
            verdict("owner_unresolved")
        else:
            raise


__all__ = ["WAITING", "collect_authority_facts", "consider_unmanaged_device",
           "self_heal_recheck", "self_heal_target"]

"""#8359 Chat-host-only maintenance polling; no route or queue write authority.

The queue is read through its existing authenticated proxy. Only Chat stages
the owner's run and calls the existing Mesh command dispatcher. A lost write
response is terminal, not evidence that the PC was never contacted.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from uuid import uuid4
from datetime import datetime, timedelta, timezone

from starlette.requests import Request

from .d1_rows import rows_from_result
from .lifespan_hooks import lifespan_hooks
from .pc_helper_maintenance import (
    AttemptClaim, MaintenanceAttemptStore, PrecontactProof, admit_maintenance, attempt_key,
    maintenance_candidate,
)
from .pc_helper_auto_update import auto_update_enabled, self_heal_enabled
from .pc_probe_switch import pc_probe_enabled
from .pc_helper_registration import (MAX_AGE, SOURCE_SHA256, command_finished, parse_receipt,
                                     parse_refresh_detail)
from .pc_helper_install import parse_install_receipt
from .pc_helper_rollout import load_plan
from .pc_helper_version_routes import helper_manifest
from .pc_updater_self_heal import lane_for
from .pc_device_pairing_routes import _presence_view
from .platform_admin_authority import platform_authority_for
from .connector_account_subject import maintenance_owner_context
from .connector_account_shadow import mode_connector_read

logger = logging.getLogger(__name__)
#: #8772: how often the round runs. Idle rounds only look for a new candidate,
#: so they are slow; any attempt that is reserved, dispatched or waiting for
#: its receipt/observation keeps the old 60 s cadence, because TTL,
#: VERIFY_SECONDS and the 180 s observation window below are tuned to it.
IDLE_INTERVAL = 900
# An unfinished round may be reclaimed after a worker dies. The OS lock still
# prevents two live workers from running maintenance at the same time.
ROUND_LEASE_SECONDS = 120
# An unanswered authenticated watcher/updater probe is tracked without
# reserving or contacting a PC. A missed/failed observation breaks continuity.
PROBE_ALERT_AFTER = timedelta(hours=24)
PROBE_MAX_GAP = timedelta(seconds=IDLE_INTERVAL * 3)
INTERVAL = 60  # active cadence (unchanged)
TTL = 300
VERIFY_SECONDS = 600
ACTOR = "system:pc_maintenance"
#: An expected refusal (an owner who turned automatic updates off, a link that
#: is no longer managed) is a normal state, not a new incident every minute.
#: One value-free line per device and reason per hour; the audit/outbox
#: remains deduplicated as before.
DENIAL_LOG_INTERVAL = 3600
_MAX_DENIAL_LOG_KEYS = 1024
#: Every closed reason a maintenance owner-authority refusal can carry.
#: 2026-11-24 decision (#8359): the owner's permission for a paired managed PC
#: is the administrator's managed mark plus the link owner's own automatic
#: update setting (#8204). No native connector enrollment consent is read, so
#: no consent-directory code exists here any more.
OWNER_DENIAL_CODES = frozenset({
    "scope_missing", "scope_subject",
    "owner_managed_missing", "owner_auto_update_off",
    "owner_setting_missing", "owner_setting_invalid",
})
#: The owner chose this on their own link: nothing runs automatically and the
#: existing #8204 owner notice (auto off + a newer release) is the path that
#: tells them. It is not an operator incident, so nothing is deferred or
#: alerted for it.
OWNER_AUTO_UPDATE_OFF = "owner_auto_update_off"
#: Every other owner-authority refusal is an inconsistency the operator must
#: see once per device and source, exactly as before this decision.
OWNER_AUTHORITY_DENIED = "owner_authority_denied"
#: 알림 사유 코드 → 한국어 한 줄. 코드는 영문 그대로 두고 문구만 옮긴다.
#: 표에 없는 코드는 "알 수 없는 사유(<코드>)"로 남긴다 — 새 코드가 제목에서
#: 조용히 사라지지 않게 한다. 제목의 80자 상한은 `valid_event`와 같은 값이다.
REASON_LABELS = {
    "receipt_timeout": "응답 없음(영수증 시간 초과)",
    "precontact_refused": "보내기 전 거절",
    "dispatch_unconfirmed": "전달 확인 안 됨",
    "dispatch_failed": "PC 실행 실패",
    "reservation_uncertain": "예약 상태 불확실",
    "already_reserved": "이미 예약된 작업",
    "receipt_unverified": "영수증 검증 실패",
    "registration_failed": "등록 실패",
    "updater_running": "업데이터 실행 중",
    "digest_unverified": "파일 검증 실패",
    "watcher_unregistered": "감시 작업 해제됨",
    "status_missing": "상태 파일 없음",
    "system_denied": "시스템 권한 거절",
    "already_current": "이미 최신",
    "observation_stale": "관찰 결과 오래됨",
    "status_unknown": "상태 알 수 없음",
    "release_unknown": "배포 버전 알 수 없음",
    "source_changed": "원본이 바뀜",
    "owner_ambiguous": "소유자 확인 불가",
    "verified": "확인됨",
}
#: 알림 접수 계약(`ops_notify_event.valid_event`)의 제목 80자 상한과 같은 값이다.
MAX_TITLE_CHARS = 80  # tier-limit-keep: 3 ops notify ingress title cap, not a member grade
#: 표에 없는 코드를 제목에 실을 때 남기는 코드 길이 상한 — 80자 안에 넣는다.
_MAX_UNKNOWN_CODE_CHARS = 48  # tier-limit-keep: 3 keeps an unknown code inside that ingress cap


def _now():
    return datetime.now(timezone.utc)


def _stamp(now):
    return now.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _time(value):
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, TypeError, ValueError):
        return None


def _key(*parts):
    return hashlib.sha256("|".join(parts).encode()).hexdigest()


class HostMaintenanceStore(MaintenanceAttemptStore):
    """The 137 attempt lock plus a Chat-local per-claim receipt journal."""

    async def rows(self, sql, *args):
        raw = await self._db.prepare(sql).bind(*args).run()
        return [dict(r.to_py() if callable(getattr(r, "to_py", None)) else r)
                for r in rows_from_result(raw)]

    async def begin(self, claim, intent, now):
        await self.rows(
            "INSERT INTO pc_helper_maintenance_jobs "
            "(claim_token,device_id,source_sha256,registration_sha256,release_sha256,"
            "owner_id,action,created_at,deadline,status) VALUES (?,?,?,?,?,?,?,?,?,'reserved')",
            claim.token, intent.device_id, intent.source_sha256, intent.registration_sha256,
            intent.release_sha256, intent.user_id, intent.action, _stamp(now),
            _stamp(now + timedelta(seconds=VERIFY_SECONDS)))

    async def pin_run(self, claim, run):
        rows = await self.rows(
            "UPDATE pc_helper_maintenance_jobs SET run_id=? WHERE claim_token=? "
            "AND status='reserved' AND run_id IS NULL RETURNING claim_token", run, claim.token)
        if not rows:
            raise ValueError("maintenance claim lost")

    async def pin_dispatch(self, claim, dispatch):
        rows = await self.rows(
            "UPDATE pc_helper_maintenance_jobs SET dispatch_id=?,status='queued' WHERE claim_token=? "
            "AND status='reserved' AND run_id IS NOT NULL RETURNING claim_token",
            dispatch, claim.token)
        if not rows:
            raise ValueError("maintenance claim lost")

    async def finish(self, claim, result, *, now, proof=None):
        # Write the durable terminal notice first. Replay can finish the 137
        # CAS or deliver a deduplicated notification after a host crash.
        rows = await self.rows(
            "UPDATE pc_helper_maintenance_jobs SET status='terminal',outcome=?,proof=? "
            "WHERE claim_token=? AND status IN ('reserved','queued') RETURNING claim_token",
            result, proof.value if isinstance(proof, PrecontactProof) else None, claim.token)
        if rows:
            await self.settle(claim, now=_stamp(now), verified=result == "verified", proof=proof)

    async def observe_probe_needed(self, device, now):
        """Record consecutive unknown observations; return due episode once.

        Only the digest of the verified device is persisted; an observation
        interrupted by 45 minutes or clock rollback starts a new episode.
        """
        fingerprint = _key(device)
        stamp = _stamp(now)
        cutoff = _stamp(now - PROBE_MAX_GAP)
        rows = await self.rows(
            "INSERT INTO pc_maintenance_probe_needed "
            "(device_hash,first_seen_at,last_seen_at,notified_at) "
            "VALUES (?,?,?,NULL) "
            "ON CONFLICT(device_hash) DO UPDATE SET "
            "first_seen_at=CASE WHEN last_seen_at<? OR last_seen_at>? "
            "THEN excluded.first_seen_at ELSE first_seen_at END, "
            "notified_at=CASE WHEN last_seen_at<? OR last_seen_at>? "
            "THEN NULL ELSE notified_at END, "
            "last_seen_at=excluded.last_seen_at "
            "RETURNING first_seen_at,notified_at",
            fingerprint, stamp, stamp, cutoff, stamp, cutoff, stamp)
        if not rows or rows[0]["notified_at"] is not None:
            return None
        first = _time(rows[0]["first_seen_at"])
        if first is None or now - first <= PROBE_ALERT_AFTER:
            return None
        return rows[0]["first_seen_at"]

    async def mark_probe_notified(self, device, first_seen, now):
        return bool(await self.rows(
            "UPDATE pc_maintenance_probe_needed SET notified_at=? "
            "WHERE device_hash=? AND first_seen_at=? AND notified_at IS NULL "
            "RETURNING device_hash", _stamp(now), _key(device), first_seen))

    async def clear_probe_needed(self, device):
        await self.rows(
            "DELETE FROM pc_maintenance_probe_needed WHERE device_hash=?", _key(device))
    async def claim_round(self, cadence, now):
        """Atomic cross-worker claim for one UTC cadence window.

        Idle maintenance runs once per 900-second window; an in-flight job
        keeps its existing 60-second reconcile window (#8831). Completed
        windows cannot be reclaimed, even after their lease has expired.
        """
        if cadence not in (INTERVAL, IDLE_INTERVAL):
            raise ValueError("unsupported maintenance cadence")
        round_id = uuid4().hex
        stamp = _stamp(now)
        rows = await self.rows(
            "INSERT INTO pc_helper_maintenance_rounds "
            "(cadence_seconds, window_id, round_id, last_round_at, lease_expires_at, completed_at, outcome) "
            "VALUES (?,?,?,?,?,NULL,NULL) "
            "ON CONFLICT(cadence_seconds) DO UPDATE SET "
            "window_id=excluded.window_id, round_id=excluded.round_id, "
            "last_round_at=excluded.last_round_at, lease_expires_at=excluded.lease_expires_at, "
            "completed_at=NULL, outcome=NULL "
            "WHERE excluded.window_id > pc_helper_maintenance_rounds.window_id "
            "OR (excluded.window_id = pc_helper_maintenance_rounds.window_id "
            "AND pc_helper_maintenance_rounds.completed_at IS NULL "
            "AND pc_helper_maintenance_rounds.lease_expires_at <= excluded.last_round_at) "
            "RETURNING round_id",
            cadence, int(now.timestamp()) // cadence, round_id, stamp,
            _stamp(now + timedelta(seconds=ROUND_LEASE_SECONDS)))
        return round_id if any(row["round_id"] == round_id for row in rows) else None

    async def complete_round(self, cadence, round_id, now, *, outcome="completed"):
        """Persist success OR handled failure; only a crashed worker leaves a lease."""
        if outcome not in ("completed", "failed"):
            raise ValueError("invalid maintenance round outcome")
        rows = await self.rows(
            "UPDATE pc_helper_maintenance_rounds SET completed_at=?, outcome=? "
            "WHERE cadence_seconds=? AND round_id=? AND completed_at IS NULL "
            "RETURNING round_id", _stamp(now), outcome, cadence, round_id)
        return bool(rows)

    async def in_flight(self):
        """True while any attempt still needs the fast cadence (read-only).

        A reserved claim, a job that is not terminal, or a terminal job whose
        notice is not yet delivered. Ends when reconcile has finished them.
        """
        return bool(await self.rows(
            "SELECT 1 AS busy FROM pc_helper_maintenance_jobs WHERE status!='terminal' OR notified=0 "
            "UNION ALL SELECT 1 FROM pc_helper_auto_attempts "
            "WHERE stopped=0 AND last_reason LIKE 'reserved:%' LIMIT 1"))

    async def active(self):
        return await self.rows(
            "SELECT * FROM pc_helper_maintenance_jobs WHERE status!='terminal' OR notified=0 "
            "ORDER BY created_at LIMIT 100")

    async def mark_notified(self, token):
        await self.rows("UPDATE pc_helper_maintenance_jobs SET notified=1 WHERE claim_token=?",
                        token)

    async def mark_receipt(self, token, now):
        await self.rows(
            "UPDATE pc_helper_maintenance_jobs SET receipt_at=? WHERE claim_token=? "
            "AND receipt_at IS NULL AND status='queued'", _stamp(now), token)

    async def deferred(self, device, digest):
        return bool(await self.rows(
            "SELECT device_id FROM pc_helper_auto_attempts WHERE device_id=? "
            "AND source_sha256=? AND last_reason='owner_unresolved' AND stopped=0",
            device, digest))

    async def orphan_claims(self, state, now):
        # A crash between the atomic reservation and journal insert cannot be
        # presumed to have reached a PC. Stop it rather than reclaim blindly.
        rows = await self.rows(
            "SELECT a.device_id,a.source_sha256,a.last_reason FROM pc_helper_auto_attempts a "
            "LEFT JOIN pc_helper_maintenance_jobs j ON j.claim_token=a.last_reason "
            "WHERE a.stopped=0 AND a.last_reason LIKE 'reserved:%' AND j.claim_token IS NULL "
            "AND a.updated_at<?", _stamp(now - timedelta(seconds=VERIFY_SECONDS)))
        for row in rows:
            if await _notice(state, row["device_id"], row["last_reason"], "reservation_uncertain"):
                await self.settle(AttemptClaim(row["device_id"], row["source_sha256"],
                                               row["last_reason"]), now=_stamp(now))


def _device_tail(device):
    """알림·감사에 쓰는 PC 꼬리 — 기존 규칙대로 끝 6자리만 쓴다.

    MeshCentral 기기 id의 알파벳은 base64의 '/'·'+' 자리에 '$'·'@'를 쓴다
    (#5172). 그래서 그대로 자르면 제목 첫 글자가 '$' 같은 기호가 된다. 글자와
    숫자만 남기고, 남는 글자가 없으면 해시 꼬리를 쓴다. 이메일·PC 이름·경로는
    어느 경우에도 넣지 않는다.
    """
    if len(device) > 6:
        tail = "".join(ch for ch in device[-6:] if ch.isascii() and ch.isalnum())
        if tail:
            return tail
    return _key(device)[-6:]


def maintenance_alert_title(device, reason):
    """운영 알림 한 줄 — 끝 6자리와 한국어 사유. 80자·출력 가능 글자를 지킨다."""
    code = reason if isinstance(reason, str) else str(reason)
    label = REASON_LABELS.get(code) or "알 수 없는 사유(" + code[:_MAX_UNKNOWN_CODE_CHARS] + ")"
    return ("PC 끝자리 " + _device_tail(device) + " · " + label)[:MAX_TITLE_CHARS]


async def _notice(state, device, token, outcome, *, failure=True, lane=None):
    """Idempotent audit and existing #8105 outbox. No raw PC/user id or output.

    A self-heal attempt (#9496) is audited under its own action names and also records
    the lane, the pinned updater hash and the attempt number.
    """
    target = _device_tail(device)
    identity = _key(token, outcome)
    audit = await state.ops_audit_store.append(
        actor_user_id=ACTOR, action=(lane.prefix if lane else "helper_auto_") + outcome,
        target_type="pc_maintenance", target_id=target,
        detail={"outcome": outcome, **(lane.detail() if lane else {})}, dedupe_key=identity)
    if not audit:
        return False
    if failure:
        alert = await state.ops_alert_store.enqueue_event({
            "site": "pc", "kind": "pc_maintenance", "audience": "real",
            "title": maintenance_alert_title(device, outcome), "source_id": identity,
        })
        if alert:
            from .ops_alert_delivery import schedule_event_delivery
            schedule_event_delivery(state, alert_id=alert)
    return True


async def _notify_stale_probe(state, device, first_seen):
    """Use the established #8105 ops outbox, never the raw PC name/ID."""
    fingerprint = _key(device)
    source_id = _key(fingerprint, first_seen, "probe_needed_24h")
    alert_id = await state.ops_alert_store.enqueue_event({
        "site": "pc", "kind": "pc_maintenance", "audience": "real",
        "title": "관리 PC 업데이트 확인 상태 24시간 이상 불명 (" + fingerprint[-6:] + ")",
        "source_id": source_id,
    })
    # A replay of an already-persisted alert returns None: it is still
    # safe to mark the episode notified, without creating a second alert.
    if alert_id:
        from .ops_alert_delivery import schedule_event_delivery
        schedule_event_delivery(state, alert_id=alert_id)


def _diagnostic():
    # Only bounded labels, no device/account/session IDs, hashes or exception
    # text. The ordinal is local to the round, not a durable identifier.
    return dict.fromkeys(("managed", "owner_link", "manager_admin", "online",
                          "observation", "helper_status", "helper_digest",
                          "updater_source", "updater_digest", "updater_task", "rollout",
                          "maintenance_candidate", "owner_session", "owner_authority",
                          "outcome"),
                         "not_checked")


def _known_flag(value):
    return "yes" if value is True else "no" if value is False else "unknown"


def _log_once(state, device, kind, message, *args):
    """One value-free line per device and closed kind per interval.

    The throttle lives on the app state, so a new app (each test, each host
    process) starts clean. Its key is a hash of the device and the kind: no
    device, account, workspace or session value is ever logged.
    """
    store = getattr(state, "maintenance_denial_log", None)
    if store is None:
        store = {}
        state.maintenance_denial_log = store
    key = _key(device, kind)
    now = time.monotonic()
    last = store.get(key)
    if last is not None and now - last < DENIAL_LOG_INTERVAL:
        return False
    if len(store) >= _MAX_DENIAL_LOG_KEYS:
        store.clear()
    store[key] = now
    logger.warning(message, *args)
    return True


def _log_denial(state, device, code):
    """One owner-authority denial line per device and reason per interval."""
    if code not in OWNER_DENIAL_CODES:
        raise ValueError("an unknown owner denial code is not allowed")
    return _log_once(state, device, "denial:" + code,
                     "pc_maintenance_owner_authority outcome=denied reason=%s", code)


def _observation_diagnostic(report, observation, device, now):
    if not isinstance(observation, dict):
        report["observation"] = "missing"
        return
    if observation.get("device_id") != device:
        report["observation"] = "mismatch"
        return
    seen = _time(observation.get("received_at"))
    report["observation"] = (
        "fresh" if seen is not None and seen.tzinfo is not None
        and timedelta(0) <= now - seen <= MAX_AGE else "stale_or_invalid")
    state = observation.get("state")
    if not isinstance(state, dict):
        return
    report["helper_status"] = _known_flag(state.get("helper_status_present"))
    report["helper_digest"] = "present" if state.get("helper_sha256") else "missing"
    report["updater_source"] = _known_flag(state.get("updater_source_present"))
    digest = state.get("updater_source_sha256")
    report["updater_digest"] = (
        "matches" if digest == SOURCE_SHA256 else "different" if digest else "missing")
    report["updater_task"] = _known_flag(state.get("updater_task_present"))


async def _facts(request, device, now, report=None):
    """Only the queue's verified slot and owner link may name the target."""
    state = request.app.state
    pairing = state.pc_device_pairing_store
    report = report if report is not None else _diagnostic()
    report["outcome"] = "resolve_device"
    resolved = await pairing.resolve_helper_rollout_device(device_id=device, install_id=False)
    if not isinstance(resolved, dict) or resolved.get("managed") is not True:
        report.update(managed="no_or_unverified", outcome="not_managed")
        return None
    if resolved.get("device_id") != device:
        report.update(managed="unverified", outcome="device_mismatch")
        return None
    report.update(managed="yes", outcome="load_owner_link")
    links = await pairing.managed_owner_for_device(device_id=device)
    if not isinstance(links, list) or len(links) != 1:
        report.update(owner_link="ambiguous" if isinstance(links, list) and len(links) > 1
                      else "missing_or_invalid", outcome="owner_link_denied")
        if isinstance(links, list) and len(links) > 1:
            await _notice(state, device, _key(device, "ambiguous"), "owner_ambiguous", failure=False)
        return None
    link = links[0]
    if not isinstance(link, dict) or not link.get("user_id") or not link.get("managed_by"):
        report.update(owner_link="invalid", outcome="owner_link_denied")
        return None
    report.update(owner_link="single", outcome="check_manager_admin")
    admin = await platform_authority_for(request).is_global_model_admin(user_id=link["managed_by"])
    report.update(manager_admin=_known_flag(admin), outcome="check_online")
    online = (await _presence_view(state.mesh_device_presence_store, device_id=device, now=now))["online"]
    report.update(online=_known_flag(online), outcome="load_observation")
    observation = await state.mesh_device_drive_store.load_helper_ready(device_id=device, include_versions=True)
    _observation_diagnostic(report, observation, device, now)
    report["outcome"] = "load_manifest"
    manifest = helper_manifest(state)
    if not manifest:
        report["outcome"] = "release_unavailable"
        return None
    report["outcome"] = "load_rollout"
    rollout = await load_plan(state, manifest)
    stage = rollout.get("stage") if isinstance(rollout, dict) else None
    report["rollout"] = (
        stage if isinstance(rollout, dict) and rollout.get("initialized") is True
        and stage in ("internal", "percentage", "all", "paused") else "uninitialized_or_invalid")
    return dict(device_id=device, managed_links=links, admin_now=admin, online=online,
                observation=observation, manifest=manifest, rollout=rollout,
                now=now)


async def _admission(request, env, device, now, report=None):
    """Context manager caller must already have the fresh owner proof."""
    from .oracle_mesh_read_return_routes import _engine_pc_files_target
    state = request.app.state
    facts = await _facts(request, device, now, report)
    if facts is None:
        return None, None, None
    uid = facts["managed_links"][0]["user_id"]
    return facts, uid, _engine_pc_files_target


def _managed_link(facts, device, uid):
    """The one managed link these facts were resolved from, or ``None``.

    The first of the two owner conditions: an administrator's managed mark on
    this owner's own active, unpaused link to exactly this Mesh node. A
    revoked or superseded link is never ``active`` and so never reaches here.
    """
    links = facts.get("managed_links")
    link = links[0] if isinstance(links, (list, tuple)) and len(links) == 1 else None
    if (not isinstance(link, dict) or link.get("user_id") != uid
            or link.get("mesh_node_id") != device
            or link.get("state") != "active" or link.get("paused_at") is not None
            or not link.get("managed_at") or not link.get("managed_by")
            or not isinstance(link.get("link_id"), str) or not link["link_id"]):
        return None
    return link


async def _owner_auto_update_denial(state, uid, link):
    """A closed code unless the link owner's #8204 setting is on.

    The second owner condition. It is read through the owner-scoped list the
    owner's own update screen uses, which answers only for this account's
    active, unpaused links (newest hundred). The setting of another account
    linked to the same PC can therefore never stand in, and a link the owner's
    own list does not name exactly fails closed instead of defaulting to on.
    """
    rows = await state.pc_device_pairing_store.list_helper_update_preferences(user_id=uid)
    if not isinstance(rows, list):
        return "owner_setting_invalid"
    own = [row for row in rows
           if isinstance(row, dict) and row.get("link_id") == link["link_id"]]
    if len(own) != 1 or own[0].get("mesh_node_id") != link["mesh_node_id"]:
        return "owner_setting_missing"
    setting = own[0].get("auto_helper_update")
    if type(setting) is not int or setting not in (0, 1):
        return "owner_setting_invalid"
    return None if setting == 1 else "owner_auto_update_off"


async def _authorized(request, env, facts, session, uid, resolver, report=None):
    state = request.app.state
    device = facts["device_id"]
    identity = state.control_plane_identity_authority
    report = report if report is not None else {}

    def denied(code):
        # One value-free line per device and code per hour (#8658).
        _log_denial(state, device, code)
        if code == "owner_auto_update_off":
            report["owner_authority"] = "auto_update_off"
            return None, None, OWNER_AUTO_UPDATE_OFF
        report["owner_authority"] = "denied"
        return None, None, OWNER_AUTHORITY_DENIED

    # The account range is unchanged: the server-resolved owner session must
    # read its own connector scope, and that scope must name the same subject.
    scope = await mode_connector_read(identity, "owner_scope", session_id=session.session_id)
    if (not isinstance(scope, dict) or not scope.get("account_ref")
            or not scope.get("workspace_ref")):
        return denied("scope_missing")
    if scope.get("owner_subject_id") != session.subject.subject_id:
        return denied("scope_subject")
    # #8359 (2026-11-24 decision): a paired managed PC never has a native
    # connector enrollment consent - the pairing install creates neither a
    # connector device id nor a consent record. The owner's permission is the
    # two server-owned facts on the link itself: the administrator's managed
    # mark, and the link owner's automatic-update setting (#8204) being on.
    link = _managed_link(facts, device, uid)
    if link is None:
        return denied("owner_managed_missing")
    refusal_code = await _owner_auto_update_denial(state, uid, link)
    if refusal_code is not None:
        return denied(refusal_code)
    resolved, refusal = await resolver(request, session=session, selected_device_id=device, user_id=uid)
    target = resolved.get("target") if isinstance(resolved, dict) and resolved.get("authorized") is True else None
    if (refusal is not None or not isinstance(target, dict) or target.get("node_ref") != device
            or resolved.get("account_ref") != scope["account_ref"]
            or resolved.get("workspace_ref") != scope["workspace_ref"]):
        report["owner_authority"] = "target_mismatch"
        return None, None, "target_mismatch"
    intent, reason = admit_maintenance(
        env=env, **facts, owner_session=True, owner_auto_update=True,
        target_device_id=target.get("device_id"), target_link_id=target.get("link_id"))
    report["owner_authority"] = "target_mismatch" if reason == "target_mismatch" else "passed"
    return intent, target, reason


def _candidate_digest(facts, env, report):
    fixed, reason = maintenance_candidate(env=env, **{
        k: facts[k] for k in ("device_id", "observation", "manifest", "rollout", "now")})
    report["maintenance_candidate"] = fixed[0] if fixed else reason
    return attempt_key(fixed[0], fixed[1]) if fixed else None


async def _defer(state, store, device, digest, now, reason):
    await store.defer_no_owner(device_id=device, source_sha256=digest, now=_stamp(now))
    if await store.deferred(device, digest):
        await _notice(state, device, _key(device, digest), reason)


async def consider_device(app, env, store, device, *, now=None, report=None):
    """One candidate, never a client-supplied device or command."""
    request = Request({"type": "http", "app": app, "headers": []})
    state = app.state
    now = now or _now()
    report = report if report is not None else _diagnostic()
    if not auto_update_enabled(env):
        report["outcome"] = "switch_off"
        return
    facts, uid, resolver = await _admission(request, env, device, now, report)
    if not facts:
        return
    if facts["admin_now"] is not True or facts["online"] is not True:
        report["outcome"] = "manager_not_admin" if facts["admin_now"] is not True else "offline"
        return
    report["outcome"] = "check_candidate"
    digest = _candidate_digest(facts, env, report)
    if digest is None:
        report["outcome"] = ("probe_needed" if report["maintenance_candidate"] == "probe_needed"
                             else "candidate_denied")
        if report["outcome"] == "probe_needed":
            first_seen = await store.observe_probe_needed(device, now)
            if first_seen is not None:
                await _notify_stale_probe(state, device, first_seen)
                await store.mark_probe_notified(device, first_seen, now)
        return
    # #8772: a PC whose attempt for this exact source is stopped, in flight or
    # over the shared limit cannot be claimed this round whatever the owner
    # check says. Skip the live identity reads (each one a signed RPC and a
    # replay row in the identity Durable Object) instead of repeating them
    # every minute. Nothing is granted or cached here: a claimable PC still
    # resolves its owner live, and dispatch rechecks it live before writing.
    if not await store.reservable(device_id=device, source_sha256=digest):
        report["outcome"] = "reservation_denied"
        return
    try:
        report["outcome"] = "resolve_owner_session"
        async with maintenance_owner_context(app, uid) as session:
            report.update(owner_session="yes", outcome="check_owner_authority")
            intent, target, reason = await _authorized(
                request, env, facts, session, uid, resolver, report)
            if intent is None:
                report["outcome"] = reason
                # An owner who turned automatic updates off is told by the
                # existing #8204 owner notice; nothing is deferred or alerted.
                if digest and reason == OWNER_AUTHORITY_DENIED:
                    await _defer(state, store, device, digest, now, reason)
                return
            report["outcome"] = "reserve_attempt"
            claim = await store.reserve(device_id=device, source_sha256=intent.source_sha256, now=_stamp(now))
            if claim is None:
                report["outcome"] = "reservation_denied"
                return
            report["outcome"] = "begin_job"
            await store.begin(claim, intent, now)
            report["outcome"] = "dispatch_attempted"
            await _dispatch(request, env, store, claim, intent, target, session, resolver, now)
    except ValueError as exc:
        if str(exc) == "maintenance_owner_unresolved" and digest:
            report.update(owner_session="no", outcome="owner_unresolved")
            await _defer(state, store, device, digest, now, "owner_unresolved")
        else:
            raise


async def _dispatch(request, env, store, claim, intent, target, session, resolver, now):
    from .chat_pc_drive import _new_lane_run_id
    from .oracle_mesh_read_return_routes import dispatch_oracle_mesh_command_intent
    state = request.app.state
    registration = dict(device_id=intent.device_id, sha256=intent.registration_sha256,
                        attempt_id=_key(intent.device_id, intent.source_sha256))
    write_started = False
    lane = lane_for(intent.source_sha256)  # #9496: a self-heal attempt, told by its own attempt key
    try:
        if not await state.mesh_device_drive_store.reserve_updater_registration(
                **registration, actor=intent.user_id, now=now):
            await store.finish(claim, "already_reserved", now=now)
            return
        reserved = await state.mesh_device_drive_store.load_updater_registration(
            device_id=intent.device_id, sha256=intent.registration_sha256)
        if (not isinstance(reserved, dict) or reserved.get("actor_user_id") != intent.user_id
                or reserved.get("attempt_id") != registration["attempt_id"]
                or reserved.get("dispatch_id") is not None or reserved.get("reason") is not None):
            await store.finish(claim, "already_reserved", now=now)
            return
        if not await _notice(state, intent.device_id, claim.token, "selected", failure=False, lane=lane):
            raise ValueError("maintenance audit unavailable")

        async def recheck():
            nonlocal write_started
            if lane is not None:
                from .pc_updater_self_heal_host import self_heal_recheck
                return await self_heal_recheck(request, env, intent, session, target)
            fresh = await _facts(request, intent.device_id, _now())
            if fresh is None or fresh["managed_links"][0]["user_id"] != intent.user_id:
                return False
            async with maintenance_owner_context(request.app, intent.user_id) as current:
                if (current.session_id != session.session_id or current.tenant_id != session.tenant_id
                        or current.subject.subject_id != session.subject.subject_id):
                    return False
                again, exact_target, _reason = await _authorized(
                    request, env, fresh, current, intent.user_id, resolver)
                return again == intent and exact_target == target

        if not await recheck():
            raise ValueError("maintenance authority changed")
        run = _new_lane_run_id()
        history = state.history_store
        conversation = await history.ensure_claw_automation_conversation(
            user_id=intent.user_id, rule_id="pc_maintenance_" + _key(intent.user_id),
            rule_name="PC 자동 유지보수")
        await history.record_chat_pc_drive_run(
            user_id=intent.user_id, run_id=run, workspace_id=session.tenant_id,
            user_text="PC 자동 유지보수: " + intent.action, conversation_id=conversation,
            action="pc_maintenance", title_prefix="PC 자동 유지보수: ")
        await store.pin_run(claim, run)

        async def before_write():
            nonlocal write_started
            if not await recheck():
                return False
            write_started = True  # no await between this proof and row creation
            return True

        result = await dispatch_oracle_mesh_command_intent(
            request, command=intent.command, wire={"run_id": run, "device_id": intent.device_id,
                                                  "confirmed": True},
            trusted_owner=(session, intent.user_id, session.tenant_id), files_target=target,
            user_mode=False, ttl_seconds=TTL, maintenance_before_write=before_write,
            **({"updater_self_heal": True} if lane is not None else {}))
        if result.status_code != 200:
            raise ValueError("maintenance dispatch refused")
        dispatch = json.loads(result.body)["dispatch"]
        if (not write_started or dispatch.get("device_id") != intent.device_id
                or dispatch.get("run_id") != run or dispatch.get("user_mode") is not False
                or dispatch.get("kind") != "command" or not isinstance(dispatch.get("dispatch_id"), str)):
            raise ValueError("maintenance dispatch mismatch")
        await store.pin_dispatch(claim, dispatch["dispatch_id"])
        try:
            await state.mesh_device_drive_store.record_updater_registration(
                **registration, dispatch_id=dispatch["dispatch_id"])
            await _notice(state, intent.device_id, claim.token, "dispatched", failure=False, lane=lane)
        except Exception:
            logger.warning("pc_maintenance_registration_projection_failed")
    except Exception:
        proof = None if write_started else PrecontactProof.NO_DISPATCH_ROW
        await store.finish(claim, "dispatch_unconfirmed" if write_started else "precontact_refused",
                           now=_now(), proof=proof)


async def reconcile(app, store, now):
    from .mcp_gateway_shell import _read_original
    state = app.state
    request = Request({"type": "http", "app": app, "headers": []})
    await store.orphan_claims(state, now)
    for job in await store.active():
        claim = AttemptClaim(job["device_id"], job["source_sha256"], job["claim_token"])
        lane = lane_for(job["source_sha256"])  # #9496: a self-heal attempt, told by its own attempt key
        try:
            if job["status"] == "terminal":
                proof = PrecontactProof(job["proof"]) if job["proof"] else None
                await store.settle(claim, now=_stamp(now), verified=job["outcome"] == "verified", proof=proof)
                # Preserve the shared manual reservation for a proven retry;
                # it must never reopen an uncertain/completed manual command.
                rows = await store.rows(
                    "SELECT stopped FROM pc_helper_auto_attempts WHERE device_id=? AND source_sha256=?",
                    job["device_id"], job["source_sha256"])
                # #8359 배포 후 관찰: 디스패치까지 끝난 시도도 terminal인데
                # dispatch_id가 있다는 이유만으로 reason이 비어 남아 다음 원본이
                # 이어받지 못했다. attempt_id가 자동 시도 키이므로 이 행만 정리한다.
                if (rows and rows[0]["stopped"]
                        and job["outcome"] != "already_reserved"):
                    await state.mesh_device_drive_store.record_updater_registration(
                        device_id=job["device_id"], sha256=job["registration_sha256"],
                        attempt_id=_key(job["device_id"], job["source_sha256"]), reason=job["outcome"])
                # A self-heal retry is not an incident; only a PC the lane cannot repair alerts.
                failure = job["outcome"] != "verified" and (lane is None or lane.alerts(job["outcome"]))
                if await _notice(state, job["device_id"], claim.token, job["outcome"],
                                 failure=failure, lane=lane):
                    await store.mark_notified(claim.token)
                continue
            deadline = _time(job["deadline"])
            if deadline is None or now >= deadline:
                await store.finish(claim, "receipt_timeout", now=now)
                continue
            if job["status"] != "queued":
                # Crash during dispatch: wait, then stop as uncertain. Never
                # infer absence of a row or retry from a local timeout.
                continue
            await state.mesh_device_drive_store.record_updater_registration(
                device_id=job["device_id"], sha256=job["registration_sha256"],
                attempt_id=_key(job["device_id"], job["source_sha256"]), dispatch_id=job["dispatch_id"])
            await _notice(state, job["device_id"], claim.token, "dispatched", failure=False, lane=lane)
            dispatched = await state.history_store.get_oracle_mesh_dispatch_for_owner(
                user_id=job["owner_id"], dispatch_id=job["dispatch_id"])
            if not isinstance(dispatched, dict) or dispatched.get("run_id") != job["run_id"]:
                continue
            if dispatched.get("state") in ("pending", "received"):
                continue
            if not command_finished(dispatched):
                await store.finish(claim, "dispatch_failed", now=now)
                continue
            run = await state.history_store.get_claw_run(job["owner_id"], job["run_id"])
            original = await _read_original(request, uid=job["owner_id"], dispatch=dispatched, run_row=run)
            if original is None:
                continue
            receipt = (parse_install_receipt if job["action"] == "install" else parse_receipt)(original)
            if receipt["action"] not in ("installed", "updated", "skipped"):
                logger.warning("pc_maintenance_receipt_failed action=%s reason=%s detail=%s",
                               job["action"], receipt["reason"], parse_refresh_detail(original) or "-")
                await store.finish(claim, receipt["reason"], now=now)
                continue
            if lane is not None:
                # The command read back the pinned file and the SYSTEM task on the PC itself before it
                # printed this receipt, and nothing asks the PC for a report any more (#9496).
                await store.mark_receipt(claim.token, now)
                await store.finish(claim, "verified", now=now)
                continue
            if job["receipt_at"] is None:
                await store.mark_receipt(claim.token, now)
                continue
            observation = await state.mesh_device_drive_store.load_helper_ready(
                device_id=job["device_id"], include_versions=True)
            if not isinstance(observation, dict) or observation.get("device_id") != job["device_id"]:
                continue
            seen = _time(observation.get("received_at"))
            when = _time(job["receipt_at"])
            observed = observation.get("state") or {}
            if (seen is not None and when is not None and when < seen <= now
                    and (now-seen).total_seconds() <= 180
                    and observed.get("helper_status_present") is True
                    and observed.get("updater_source_sha256") == SOURCE_SHA256
                    and observed.get("updater_task_present") is True
                    and (job["action"] != "install" or observed.get("helper_sha256") == job["release_sha256"])):
                await store.finish(claim, "verified", now=now)
        except Exception:
            logger.warning("pc_maintenance_reconcile_failed")


async def maintenance_round(app, env, store):
    """One round: reconcile every journal job, then the managed lane and the #9496 self-heal lane.

    The managed lane asks PCs first, so it stays idle when the self-heal switch is the only
    reason the round exists (the PC probe is off). The self-heal lane has its own switch and
    sends its one fixed command without asking.
    """
    heal_on = self_heal_enabled(env)
    managed_on = auto_update_enabled(env) and (pc_probe_enabled(env) or not heal_on)
    if not (managed_on or heal_on):
        return
    now = _now()
    stamp = _stamp(now)
    logger.warning("pc_maintenance_round started=%s", stamp)
    await reconcile(app, store, now)
    pairing = app.state.pc_device_pairing_store
    managed = await pairing.list_managed_device_ids()
    if not isinstance(managed, list):
        logger.warning("pc_maintenance_inventory_invalid round=%s kind=managed", stamp)
        return
    managed = {device for device in managed if isinstance(device, str) and device}
    try:
        active = await pairing.list_active_device_ids()
        if not isinstance(active, list):
            raise ValueError("invalid inventory")
    except Exception:
        logger.warning("pc_maintenance_inventory_invalid round=%s kind=active", stamp)
        active = []
    devices = managed | {device for device in active if isinstance(device, str) and device}
    logger.warning("pc_maintenance_inventory round=%s total=%d managed=%d",
                   stamp, len(devices), len(managed))
    heal = None
    if heal_on:
        from .pc_updater_self_heal_host import consider_unmanaged_device as heal
    for slot, device in enumerate(sorted(devices), 1):
        report = _diagnostic()
        try:
            if device not in managed:
                report.update(managed="no", outcome="not_managed")
                if heal is not None:
                    await heal(app, env, store, device, report=report)
            elif not managed_on:
                report.update(managed="listed", outcome="managed_lane_off")
            else:
                report["managed"] = "listed"
                await consider_device(app, env, store, device, report=report)
            # A healthy/mismatched/offline/unmanaged observation breaks the
            # unresolved-probe streak. Never reuse yesterday's first_seen.
            if report["outcome"] != "probe_needed":
                await store.clear_probe_needed(device)
        except Exception:
            report["outcome"] = "error_" + report["outcome"]
        finally:
            # The service journal is visible even with the default WARNING
            # level. Never log the device itself or the exception payload.
            line = " ".join(f"{key}={value}" for key, value in report.items())
            if (heal is not None and device not in managed and report["outcome"] != "dispatch_attempted"
                    and not report["outcome"].startswith("error_")):
                # #9496: the same verdict for the same PC is one line per hour, not one per round.
                _log_once(app.state, device, "candidate:" + report["outcome"],
                          "pc_maintenance_candidate round=%s slot=%d %s", stamp, slot, line)
            else:
                logger.warning("pc_maintenance_candidate round=%s slot=%d %s", stamp, slot, line)


async def next_delay(store):
    """Seconds to wait before the next round (#8772)."""
    try:
        return INTERVAL if await store.in_flight() else IDLE_INTERVAL
    except Exception:
        return INTERVAL  # unknown state: stay on the deadline-safe cadence


async def maintenance_tick(app, env, store, process_lock):
    """Try one locally gated round; a lock miss never claims the DB lease."""
    if not process_lock.acquire(wait=False):
        logger.warning("pc_maintenance_round lock=busy")
        return "busy"
    try:
        cadence = await next_delay(store)
        round_id = await store.claim_round(cadence, _now())
        if round_id is None:
            return "already_run"
        outcome = "completed"
        try:
            await maintenance_round(app, env, store)
        except Exception:
            # A handled failure is NOT a worker crash. Mark this cadence
            # window as spent, so an identity outage cannot cause seven
            # retries inside 15 minutes. Only a dead worker leaves no finish.
            outcome = "failed"
            logger.warning("pc_maintenance_round_failed")
        if not await store.complete_round(cadence, round_id, _now(), outcome=outcome):
            logger.warning("pc_maintenance_round lease_lost")
            return "lease_lost"
        return outcome
    except Exception:
        logger.warning("pc_maintenance_round_gate_failed")
        return "failed"
    finally:
        process_lock.release()


def maintenance_timer_wanted(env):
    """The managed lane runs only with both switches: it asks PCs first.

    The managed lane picks a PC from the readiness the executor probes, and then sends that
    PC an update command. With the PC probe off the PC's own updater is the only thing that
    decides about an update, so that lane is not run. The #9496 self-heal lane never asks a
    PC; its own switch alone installs the round.
    """
    return (auto_update_enabled(env) and pc_probe_enabled(env)) or self_heal_enabled(env)


def install_maintenance_timer(app, *, env, db, process_lock):
    """Only the CPython Chat host calls this, never Worker or Mesh queue."""
    if not maintenance_timer_wanted(env):
        if auto_update_enabled(env):
            logger.warning("pc_maintenance_timer skipped=pc_probe_off")
        return
    task = None
    store = HostMaintenanceStore(db)

    async def loop():
        while True:
            await maintenance_tick(app, env, store, process_lock)
            # Only the local SQLite lease is polled each minute. When idle,
            # the remote/identity maintenance round still runs every 900 s.
            # A dead worker's uncompleted lease becomes reclaimable within
            # ROUND_LEASE_SECONDS instead of waiting an entire idle interval.
            await asyncio.sleep(INTERVAL)

    async def start():
        nonlocal task
        app.state.pc_maintenance_store = store  # the admin column reads the self-heal journal through it
        logger.warning("pc_maintenance_timer_started")
        task = asyncio.create_task(loop())

    async def stop():
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    hooks = lifespan_hooks(app)
    hooks.on_startup.append(start)
    hooks.on_shutdown.insert(0, stop)

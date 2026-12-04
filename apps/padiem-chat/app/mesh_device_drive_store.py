"""Latest complete drive inventory per server-resolved Mesh PC (#6460).

This inventory is metadata, never a root approval or execution grant. Reads for
the browser occur only after the existing device-directory owner check.

#7987 keeps one more observation from the same executor round beside it: whether
the PC's user-session helper can take a command. It is the same kind of row -
latest value per device, stamped by the server - and it is display evidence
only. It lives on this store so both deployment shapes (the queue and the local
database) serve it through the object they already wire.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

from padiem_ai_core.pc_drive_inventory import DriveInventoryError, validate_drive_inventory
from padiem_ai_core.pc_helper_ready import HELPER_READY_FLAGS, HelperReadyError, validate_helper_ready

from .history import _row_to_dict
from .d1_rows import rows_from_result
from .mesh_device_presence_store import _device, _stamp
from .pc_system_job_capability import with_system_job_support, without_system_job_support


#: A drive list is reused for ten minutes before anybody asks the PC again (2026-12-01).
DRIVE_REUSE_SECONDS = 600  # tier-limit-keep: 4 the owner's ten-minute reuse of a drive list
#: An ask waits this long for the executor's next round before it is forgotten.
DRIVE_REQUEST_TTL_SECONDS = 120  # tier-limit-keep: 4 two executor rounds of thirty seconds and a bridge wait
#: A PC that did not answer is not asked about again inside this window.
DRIVE_REQUEST_RETRY_SECONDS = 120  # tier-limit-keep: 6 an unreachable PC cannot be asked every round by an open screen
_MAX_DRIVE_REQUESTS = 256  # tier-limit-keep: 4 one bounded in-memory table of asked-for PCs
#: A helper report (readiness, versions, parser digest) is reused this long before the PC is read
#: again. Every reader refuses a report older than 180 s, so a report taken at the edge of this
#: window still has a minute left when the reader looks at it (2026-12-02).
HELPER_REUSE_SECONDS = 120  # tier-limit-keep: 3 readers refuse a report older than 180 s
#: An ask for a helper report waits this long for the executor, which listens for asks
#: continuously, before it is forgotten.
HELPER_REQUEST_TTL_SECONDS = 30  # tier-limit-keep: 4 one executor read: a status file, a short command
#: A PC that did not answer is not asked again inside this window, so readers behind a dead path wait once.
HELPER_REQUEST_RETRY_SECONDS = 60  # tier-limit-keep: 6 an unreachable PC cannot be read for every request


class MeshDeviceDriveStoreError(RuntimeError):
    """Unusable store data; no reported metadata appears in the error."""


class D1MeshDeviceDriveStore:
    """D1/SQLite adapter over migration 086's mesh_device_drives table."""

    def __init__(self, db: Any):
        if db is None:
            raise ValueError("D1 binding is required")
        self.db = db
        # Which PCs a person asked about, in this process only. A restart forgets the
        # asks, and the next look at the device list asks again.
        self._drive_requests: dict[str, datetime] = {}
        self._drive_asked: dict[str, datetime] = {}
        # The same, for the helper report: who is waiting on a read, and who was asked recently.
        self._helper_requests: dict[str, datetime] = {}
        self._helper_asked: dict[str, datetime] = {}
        self._now = lambda: datetime.now(timezone.utc)

    async def upsert_drives(
        self, *, device_id: str, drives: list[dict[str, Any]], received_at: datetime,
    ) -> bool:
        device, stamp = _device(device_id), _stamp(received_at)
        snapshot = validate_drive_inventory(drives)
        await self.db.prepare(
            "INSERT INTO mesh_device_drives (device_id, drives_json, received_at) "
            "VALUES (?, ?, ?) ON CONFLICT(device_id) DO UPDATE SET "
            "drives_json=excluded.drives_json, received_at=excluded.received_at"
        ).bind(device, json.dumps(snapshot, separators=(",", ":")), stamp).run()
        stored = await self.load_drives(device_id=device)
        written = stored == {"device_id": device, "drives": snapshot, "received_at": stamp}
        if written:
            self._drive_requests.pop(device, None)
        return written

    async def request_drive_refresh(self, *, device_id: str) -> bool:
        """A person looked at this PC's drives: remember it unless the list is still fresh.

        True means the executor will be told to read this PC. The last list is reused for
        ten minutes, and a PC that was just asked about is not asked about again at once,
        so an open screen cannot make the executor knock on an unreachable PC every round.
        """
        device = _device(device_id)
        now = self._now()
        try:
            snapshot = await self.load_drives(device_id=device)
        except MeshDeviceDriveStoreError:
            snapshot = None  # an unreadable row is replaced by the next report
        if snapshot is not None:
            received = datetime.fromisoformat(snapshot["received_at"].replace("Z", "+00:00"))
            if timedelta(0) <= now - received < timedelta(seconds=DRIVE_REUSE_SECONDS):
                return False
        asked = self._drive_asked.get(device)
        if asked is not None and now - asked < timedelta(seconds=DRIVE_REQUEST_RETRY_SECONDS):
            return False
        self._drive_asked = {key: value for key, value in self._drive_asked.items()
                             if now - value < timedelta(seconds=DRIVE_REQUEST_RETRY_SECONDS)}
        self._drive_asked[device] = now
        self._drive_requests[device] = now
        while len(self._drive_requests) > _MAX_DRIVE_REQUESTS:
            self._drive_requests.pop(min(self._drive_requests, key=self._drive_requests.get))
        return True

    async def requested_drive_devices(self) -> list[str]:
        """The PCs somebody asked about and the executor has not reported yet."""
        now = self._now()
        ttl = timedelta(seconds=DRIVE_REQUEST_TTL_SECONDS)
        self._drive_requests = {key: value for key, value in self._drive_requests.items()
                                if now - value < ttl}
        return sorted(self._drive_requests)

    async def request_helper_refresh(
        self, *, device_id: str, stale_if_pipe_closed: bool = False,
        stale_if_manifest_missing: bool = False,
    ) -> str:
        """A reader needs this PC's helper report: say whether to wait for one.

        ``fresh`` the stored report is inside the reuse window, nothing is asked.
        ``asked`` a read is outstanding (this call made it, or joined one that another request
        or worker made): the reader may wait for the report. ``backoff`` the PC was asked a
        moment ago and did not answer, so nothing is asked and nobody should wait. One PC has
        one outstanding ask, whoever and however many readers there are.

        With `stale_if_pipe_closed` a stored report that says the helper's pipe is closed is not answered
        `fresh` inside the reuse window: a pipe closes and opens within moments (a helper that has just
        started), so a reader that decides on it asks once more. The ask and retry windows below still apply, so
        a PC whose pipe stays closed is read at most once per retry window however many requests come.
        """
        device = _device(device_id)
        now = self._now()
        try:
            row = await self.load_helper_ready(device_id=device)
        except MeshDeviceDriveStoreError:
            row = None  # an unreadable row is replaced by the next report
        if row is not None:
            received = datetime.fromisoformat(row["received_at"].replace("Z", "+00:00"))
            inside = timedelta(0) <= now - received < timedelta(seconds=HELPER_REUSE_SECONDS)
            observed = row.get("state")
            closed = (stale_if_pipe_closed and isinstance(observed, dict)
                      and observed.get("pipe_open") is False)
            # Old reports predate the paired manifest digest. Document readers
            # ask for a new report through the same deduplication/backoff path.
            manifest_missing = (stale_if_manifest_missing and isinstance(observed, dict)
                                and not observed.get("release_manifest_sha256"))
            if inside and not closed and not manifest_missing:
                return "fresh"
        ttl = timedelta(seconds=HELPER_REQUEST_TTL_SECONDS)
        outstanding = self._helper_requests.get(device)
        if outstanding is not None and now - outstanding < ttl:
            return "asked"
        asked = self._helper_asked.get(device)
        if asked is not None and now - asked < timedelta(seconds=HELPER_REQUEST_RETRY_SECONDS):
            return "backoff"
        self._helper_asked = {key: value for key, value in self._helper_asked.items()
                              if now - value < timedelta(seconds=HELPER_REQUEST_RETRY_SECONDS)}
        self._helper_asked[device] = now
        self._helper_requests[device] = now
        while len(self._helper_requests) > _MAX_DRIVE_REQUESTS:
            self._helper_requests.pop(min(self._helper_requests, key=self._helper_requests.get))
        return "asked"

    async def requested_helper_devices(self) -> list[str]:
        """The PCs a reader is waiting on and the executor has not reported yet."""
        now = self._now()
        ttl = timedelta(seconds=HELPER_REQUEST_TTL_SECONDS)
        self._helper_requests = {key: value for key, value in self._helper_requests.items()
                                 if now - value < ttl}
        return sorted(self._helper_requests)

    async def load_drives(self, *, device_id: str) -> dict[str, Any] | None:
        device = _device(device_id)
        row = _row_to_dict(await self.db.prepare(
            "SELECT device_id, drives_json, received_at FROM mesh_device_drives "
            "WHERE device_id=?"
        ).bind(device).first())
        if row is None:
            return None
        try:
            drives = validate_drive_inventory(json.loads(row["drives_json"]))
            stamp = datetime.fromisoformat(row["received_at"].replace("Z", "+00:00"))
            if row["device_id"] != device or _stamp(stamp) != row["received_at"]:
                raise ValueError("invalid stored snapshot")
        except (KeyError, TypeError, ValueError, DriveInventoryError) as exc:
            raise MeshDeviceDriveStoreError("drive snapshot unavailable") from exc
        return {"device_id": device, "drives": drives, "received_at": row["received_at"]}

    async def upsert_helper_ready(
        self, *, device_id: str, state: dict[str, Any], received_at: datetime,
    ) -> bool:
        """#7987: replace this PC's readiness with what the executor just observed."""
        device, stamp = _device(device_id), _stamp(received_at)
        observed = validate_helper_ready(state)
        sha = observed.get("helper_sha256")
        release = observed.get("helper_version")
        version = observed.get("mesh_agent_version")
        healthy = stamp if (observed["helper_build"] is not None
                            and all(observed[key] is True for key in HELPER_READY_FLAGS)) else None
        await self.db.prepare(
            "INSERT INTO mesh_device_helper_ready "
            "(device_id, state_json, received_at, helper_sha256, helper_version, mesh_agent_version, last_healthy_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(device_id) DO UPDATE SET "
            "state_json=excluded.state_json, received_at=excluded.received_at, "
            "helper_sha256=excluded.helper_sha256, helper_version=excluded.helper_version, "
            "mesh_agent_version=excluded.mesh_agent_version, "
            "last_healthy_at=CASE WHEN mesh_device_helper_ready.last_healthy_at IS NULL "
            "OR julianday(excluded.last_healthy_at) > julianday(mesh_device_helper_ready.last_healthy_at) "
            "THEN excluded.last_healthy_at ELSE mesh_device_helper_ready.last_healthy_at END"
        ).bind(device, json.dumps(with_system_job_support(observed), sort_keys=True, separators=(",", ":")),
               stamp, sha, release, version, healthy).run()
        target = observed.get("update_target_sha256")
        result = observed.get("update_result")
        # #8961: a run that stopped at a named stage (`run_failed`, with `update_failed_step` in the same record) is a
        # failure of this release for the rollout count, not silently absent as before.
        outcome = ("rollback" if result == "rollback" else
                   "failed" if result in ("hash_mismatch", "signature_mismatch", "download_failed", "run_failed") else
                   "updated" if target == sha and result in ("success", "current") else None)
        if target and outcome:
            await self.db.prepare(
                "INSERT INTO pc_helper_rollout_outcomes (device_id, release_sha256, outcome, received_at) "
                "VALUES (?,?,?,?) ON CONFLICT(device_id, release_sha256) DO UPDATE SET "
                "outcome=excluded.outcome, received_at=excluded.received_at "
                "WHERE julianday(excluded.received_at)>=julianday(pc_helper_rollout_outcomes.received_at)"
            ).bind(device, target, outcome, stamp).run()
        stored = await self.load_helper_ready(device_id=device)
        written = stored == {"device_id": device, "state": observed, "received_at": stamp}
        if written:
            self._helper_requests.pop(device, None)
        return written

    async def load_updater_registration(self, *, device_id: str, sha256: str) -> dict | None:
        row = await self.db.prepare(
            "SELECT actor_user_id, attempt_id, dispatch_id, reason, requested_at FROM pc_helper_registration "
            "WHERE device_id=? AND source_sha256=?"
        ).bind(_device(device_id), sha256).first()
        return _row_to_dict(row)

    async def reserve_updater_registration(self, *, device_id: str, sha256: str, actor: str,
                                           attempt_id: str, now: datetime) -> bool:
        await self.db.prepare(
            "INSERT INTO pc_helper_registration(device_id,source_sha256,actor_user_id,attempt_id,requested_at) "
            "VALUES(?,?,?,?,?) ON CONFLICT(device_id,source_sha256) DO NOTHING"
        ).bind(_device(device_id), sha256, actor, attempt_id, _stamp(now)).run()
        row = await self.load_updater_registration(device_id=device_id, sha256=sha256)
        if not row:
            return False
        if row["attempt_id"] == attempt_id:
            return True
        # #8359 후속3: 이 행은 관측된 updater 해시가 키라서 새 원본이 배포돼도
        # 같은 행에 남는다. 이전 시도가 끝난(terminal) 행이면 새 시도가 이어받는다.
        # 진행 중인 시도(reason 없음)는 중복 실행을 막기 위해 그대로 거절한다.
        if row["reason"] is None:
            return False
        await self.db.prepare(
            "UPDATE pc_helper_registration SET actor_user_id=?, attempt_id=?, requested_at=?, "
            "dispatch_id=NULL, reason=NULL WHERE device_id=? AND source_sha256=? "
            "AND attempt_id=? AND reason IS NOT NULL"
        ).bind(actor, attempt_id, _stamp(now), _device(device_id), sha256, row["attempt_id"]).run()
        row = await self.load_updater_registration(device_id=device_id, sha256=sha256)
        return bool(row and row["attempt_id"] == attempt_id)

    async def record_updater_registration(self, *, device_id: str, sha256: str, attempt_id: str,
                                          dispatch_id: str | None = None, reason: str | None = None) -> None:
        if reason is not None:
            # #8359 배포 후 관찰: 디스패치를 받은 시도가 terminal이 되어도 reason을
            # 못 썼다. reason은 dispatch_id가 있어도 한 번 쓸 수 있어야 다음 원본이
            # 이 행을 이어받는다. 이미 끝난 행은 덮어쓰지 않는다.
            await self.db.prepare(
                "UPDATE pc_helper_registration SET reason=? WHERE device_id=? "
                "AND source_sha256=? AND attempt_id=? AND reason IS NULL"
            ).bind(reason, _device(device_id), sha256, attempt_id).run()
            return
        await self.db.prepare(
            "UPDATE pc_helper_registration SET dispatch_id=? WHERE device_id=? "
            "AND source_sha256=? AND attempt_id=? AND dispatch_id IS NULL AND reason IS NULL"
        ).bind(dispatch_id, _device(device_id), sha256, attempt_id).run()

    async def load_rollout_outcomes(self, *, sha256: str) -> dict[str, str]:
        result = await self.db.prepare(
            "SELECT device_id, outcome FROM pc_helper_rollout_outcomes WHERE release_sha256=?"
        ).bind(sha256).run()
        return {row["device_id"]: row["outcome"] for item in rows_from_result(result)
                if (row := _row_to_dict(item)) is not None}

    async def load_helper_ready(self, *, device_id: str, include_versions: bool = False) -> dict[str, Any] | None:
        """The last observation and when the server received it, or ``None``."""
        device = _device(device_id)
        row = _row_to_dict(await self.db.prepare(
            "SELECT device_id, state_json, received_at, helper_sha256, helper_version, mesh_agent_version, "
            "last_healthy_at FROM mesh_device_helper_ready "
            "WHERE device_id=?"
        ).bind(device).first())
        if row is None:
            return None
        try:
            state = validate_helper_ready(without_system_job_support(json.loads(row["state_json"])))
            stamp = datetime.fromisoformat(row["received_at"].replace("Z", "+00:00"))
            if row["device_id"] != device or _stamp(stamp) != row["received_at"]:
                raise ValueError("invalid stored readiness")
        except (KeyError, TypeError, ValueError, HelperReadyError) as exc:
            raise MeshDeviceDriveStoreError("helper readiness unavailable") from exc
        result = {"device_id": device, "state": state, "received_at": row["received_at"]}
        if include_versions:
            result["helper_sha256"] = row.get("helper_sha256")
            result["helper_version"] = row.get("helper_version")
            result["mesh_agent_version"] = row.get("mesh_agent_version")
            result["last_healthy_at"] = row.get("last_healthy_at")
        return result


__all__ = ["D1MeshDeviceDriveStore", "MeshDeviceDriveStoreError"]

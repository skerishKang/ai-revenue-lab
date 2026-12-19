"""#2834 Native Padiem Calendar store: protocol, in-memory reference, and durable D1.

Phase B-2 state (as of #2844):
- DOMAIN_CONTRACT = YES
- STORE_PROTOCOL = YES
- REFERENCE_IN_MEMORY_STORE = YES
- DURABLE_STORE = IMPLEMENTED (migration 013_padiem_calendar.sql)
- D1_CALENDAR_STORE = IMPLEMENTED

Behavior:
- in-memory reference store remains available when no D1 binding exists
- durable D1 Calendar store is implemented (D1CalendarStore)
- when D1 binding exists, construction failure fails closed (no silent InMemory fallback)
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timezone
from typing import Any, Protocol, runtime_checkable

from .calendar_contracts import (
    AppointmentType,
    CalendarAppointment,
    CalendarContractError,
    CalendarWorkLog,
    MAX_CALENDAR_LIST_LIMIT,
    _safe_identifier,
    parse_aware_datetime,
    parse_date,
)
from .project_files import project_file_trash_expired
from .trash_cursor import trash_after, trash_after_sql, trash_page
from .workspace_storage import WorkspaceStorageError, _row_to_dict

DOMAIN_CONTRACT_READY = True
STORE_PROTOCOL_READY = True
REFERENCE_IN_MEMORY_STORE_READY = True
DURABLE_STORE_DEFERRED = False
DURABLE_STORE_DEFERRED_REASON = (
    "resolved_in_phase_b2: D1CalendarStore implemented with migration 013"
)
DURABLE_STORE_READY = True
D1_CALENDAR_STORE_READY = True


def _trash_now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _trash_iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _purging_marker_value(value: Any) -> datetime | None:
    try:
        return parse_aware_datetime(value, "purging_at")
    except (CalendarContractError, TypeError):
        return None


def _trash_page_size(limit: Any) -> int:
    """The calendar list's own bound; a missing or unusable size is the whole bound."""
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        return MAX_CALENDAR_LIST_LIMIT
    return min(limit, MAX_CALENDAR_LIST_LIMIT)


def trash_position(entry: Any, key: str) -> tuple[str | None, str]:
    """The shared (deleted_at, id) trash position of one calendar row."""
    return _trash_iso(entry.deleted_at), getattr(entry, key)


def _memory_trash_page(items: list[Any], key: str, limit: Any, cursor: str | None):
    size = _trash_page_size(limit)
    after = trash_after(cursor)
    ordered = sorted((item for item in items if item.deleted_at is not None),
                     key=lambda item: trash_position(item, key), reverse=True)
    rows = [item for item in ordered if after is None or trash_position(item, key) < after]
    return trash_page(rows, size, lambda item: trash_position(item, key))


@runtime_checkable
class CalendarStore(Protocol):
    """Canonical store protocol for native Padiem Calendar records."""

    async def add_work_log(self, log: CalendarWorkLog) -> CalendarWorkLog:
        """Store a native daily work log entry."""
        ...

    # #2952: every native-calendar READ is owner-scoped, not workspace-scoped.
    # A workspace is the canonical tenant id, and a tenant can hold more than one
    # product user, so "same workspace" is not "same person". `owner_id` is
    # keyword-only and required: a read that does not name its owner cannot be
    # written, so a future caller cannot silently reintroduce the leak.
    async def get_work_log(
        self, workspace_id: str, log_id: str, *, owner_id: str
    ) -> CalendarWorkLog | None:
        """Fetch one work log owned by ``owner_id`` in this workspace."""
        ...

    async def list_work_logs(
        self,
        workspace_id: str,
        *,
        owner_id: str,
        start_date: date | None = None,
        end_date: date | None = None,
        limit: int = 100,
    ) -> tuple[CalendarWorkLog, ...]:
        """List this owner's work logs, optionally filtered by date range."""
        ...

    async def add_appointment(
        self, appointment: CalendarAppointment
    ) -> CalendarAppointment:
        """Store a native appointment entry."""
        ...

    async def get_appointment(
        self, workspace_id: str, appointment_id: str, *, owner_id: str
    ) -> CalendarAppointment | None:
        """Fetch one appointment owned by ``owner_id`` in this workspace."""
        ...

    async def list_appointments(
        self,
        workspace_id: str,
        *,
        owner_id: str,
        start_date: date | None = None,
        end_date: date | None = None,
        limit: int = 100,
    ) -> tuple[CalendarAppointment, ...]:
        """List this owner's appointments, optionally filtered by date range."""
        ...


    async def update_work_log(self, log: CalendarWorkLog) -> CalendarWorkLog: ...
    async def delete_work_log(self, workspace_id: str, owner_id: str, log_id: str) -> None: ...
    async def trash_work_log(self, workspace_id: str, owner_id: str, log_id: str) -> bool: ...
    async def get_trashed_work_log(
        self, workspace_id: str, log_id: str, *, owner_id: str
    ) -> CalendarWorkLog | None: ...
    async def list_trashed_work_logs(
        self, workspace_id: str, *, owner_id: str, limit: int = 100  # tier-limit-keep: 3 기존 캘린더 목록과 같은 조회 상한
    ) -> tuple[CalendarWorkLog, ...]: ...
    async def list_trashed_work_logs_page(
        self, workspace_id: str, *, owner_id: str, limit: int | None = None, cursor: str | None = None
    ) -> tuple[list[CalendarWorkLog], str | None]: ...
    async def restore_work_log(self, workspace_id: str, owner_id: str, log_id: str) -> bool: ...
    async def mark_work_log_purging(self, workspace_id: str, owner_id: str, log_id: str) -> bool: ...
    async def unmark_work_log_purging(
        self, workspace_id: str, owner_id: str, log_id: str, *, purging_at: datetime | str | None = None
    ) -> bool: ...
    async def purge_work_log(self, workspace_id: str, owner_id: str, log_id: str) -> bool: ...
    async def update_appointment(self, apt: CalendarAppointment) -> CalendarAppointment: ...
    async def delete_appointment(self, workspace_id: str, owner_id: str, appointment_id: str) -> None: ...
    async def trash_appointment(self, workspace_id: str, owner_id: str, appointment_id: str) -> bool: ...
    async def get_trashed_appointment(
        self, workspace_id: str, appointment_id: str, *, owner_id: str
    ) -> CalendarAppointment | None: ...
    async def list_trashed_appointments(
        self, workspace_id: str, *, owner_id: str, limit: int = 100  # tier-limit-keep: 3 기존 캘린더 목록과 같은 조회 상한
    ) -> tuple[CalendarAppointment, ...]: ...
    async def list_trashed_appointments_page(
        self, workspace_id: str, *, owner_id: str, limit: int | None = None, cursor: str | None = None
    ) -> tuple[list[CalendarAppointment], str | None]: ...
    async def restore_appointment(self, workspace_id: str, owner_id: str, appointment_id: str) -> bool: ...
    async def mark_appointment_purging(self, workspace_id: str, owner_id: str, appointment_id: str) -> bool: ...
    async def unmark_appointment_purging(
        self, workspace_id: str, owner_id: str, appointment_id: str, *, purging_at: datetime | str | None = None
    ) -> bool: ...
    async def purge_appointment(self, workspace_id: str, owner_id: str, appointment_id: str) -> bool: ...
    async def set_work_log_completed(
        self, workspace_id: str, owner_id: str, log_id: str,
        completed_at: datetime | None, *, now: datetime,
    ) -> CalendarWorkLog | None: ...
    async def set_appointment_completed(
        self, workspace_id: str, owner_id: str, appointment_id: str,
        completed_at: datetime | None, *, now: datetime,
    ) -> CalendarAppointment | None: ...
    async def find_work_log_owner(self, workspace_id: str, log_id: str) -> str | None: ...
    async def find_appointment_owner(self, workspace_id: str, appointment_id: str) -> str | None: ...


class InMemoryCalendarStore:
    """In-memory reference implementation of CalendarStore.

    Guarantees:
    - Strict workspace isolation: workspace A cannot read or mutate workspace B.
    - #2952 owner isolation inside one workspace: a read only returns rows whose
      owner is the caller, so a tenant-mate's records stay invisible.
    - Non-disclosing lookups: foreign ids resolve to None.
    - Parameter bounds.
    - Deterministic ordering.
    """

    def __init__(self) -> None:
        # Keyed by workspace_id -> dict[id, record]
        self._work_logs: dict[str, dict[str, CalendarWorkLog]] = {}
        self._appointments: dict[str, dict[str, CalendarAppointment]] = {}

    async def add_work_log(self, log: CalendarWorkLog) -> CalendarWorkLog:
        _safe_identifier("workspace_id", log.workspace_id)
        _safe_identifier("log_id", log.log_id)
        ws_logs = self._work_logs.setdefault(log.workspace_id, {})
        ws_logs[log.log_id] = log
        return log

    async def get_work_log(
        self, workspace_id: str, log_id: str, *, owner_id: str
    ) -> CalendarWorkLog | None:
        _safe_identifier("workspace_id", workspace_id)
        _safe_identifier("log_id", log_id)
        _safe_identifier("owner_id", owner_id)
        ws_logs = self._work_logs.get(workspace_id)
        if ws_logs is None:
            return None
        found = ws_logs.get(log_id)
        return found if found is not None and found.owner_id == owner_id and found.deleted_at is None else None

    async def list_work_logs(
        self,
        workspace_id: str,
        *,
        owner_id: str,
        start_date: date | None = None,
        end_date: date | None = None,
        limit: int = 100,
    ) -> tuple[CalendarWorkLog, ...]:
        _safe_identifier("workspace_id", workspace_id)
        _safe_identifier("owner_id", owner_id)
        bounded_limit = max(1, min(limit, MAX_CALENDAR_LIST_LIMIT))
        ws_logs = self._work_logs.get(workspace_id, {})
        results: list[CalendarWorkLog] = []
        for item in ws_logs.values():
            if item.owner_id != owner_id or item.deleted_at is not None:
                continue
            if start_date is not None and item.date < start_date:
                continue
            if end_date is not None and item.date > end_date:
                continue
            results.append(item)
        # Sort by date ascending, then created_at ascending, then log_id ascending
        results.sort(key=lambda x: (x.date, x.created_at, x.log_id))
        return tuple(results[:bounded_limit])

    async def add_appointment(
        self, appointment: CalendarAppointment
    ) -> CalendarAppointment:
        _safe_identifier("workspace_id", appointment.workspace_id)
        _safe_identifier("appointment_id", appointment.appointment_id)
        ws_apts = self._appointments.setdefault(appointment.workspace_id, {})
        ws_apts[appointment.appointment_id] = appointment
        return appointment

    async def get_appointment(
        self, workspace_id: str, appointment_id: str, *, owner_id: str
    ) -> CalendarAppointment | None:
        _safe_identifier("workspace_id", workspace_id)
        _safe_identifier("appointment_id", appointment_id)
        _safe_identifier("owner_id", owner_id)
        ws_apts = self._appointments.get(workspace_id)
        if ws_apts is None:
            return None
        found = ws_apts.get(appointment_id)
        return found if found is not None and found.owner_id == owner_id and found.deleted_at is None else None

    async def list_appointments(
        self,
        workspace_id: str,
        *,
        owner_id: str,
        start_date: date | None = None,
        end_date: date | None = None,
        limit: int = 100,
    ) -> tuple[CalendarAppointment, ...]:
        _safe_identifier("workspace_id", workspace_id)
        _safe_identifier("owner_id", owner_id)
        bounded_limit = max(1, min(limit, MAX_CALENDAR_LIST_LIMIT))
        ws_apts = self._appointments.get(workspace_id, {})
        results: list[CalendarAppointment] = []
        for item in ws_apts.values():
            if item.owner_id != owner_id or item.deleted_at is not None:
                continue
            if start_date is not None and item.date < start_date:
                continue
            if end_date is not None and item.date > end_date:
                continue
            results.append(item)
        # Sort by date ascending, then start_at or min, then appointment_id ascending
        results.sort(
            key=lambda x: (
                x.date,
                x.start_at.isoformat() if x.start_at else "",
                x.appointment_id,
            )
        )
        return tuple(results[:bounded_limit])


    async def update_work_log(self, log: CalendarWorkLog) -> CalendarWorkLog:
        existing = await self.get_work_log(
            log.workspace_id, log.log_id, owner_id=log.owner_id
        )
        if existing is None:
            raise WorkspaceStorageError("work log not found")
        self._work_logs[log.workspace_id][log.log_id] = log
        return log

    async def delete_work_log(self, workspace_id: str, owner_id: str, log_id: str) -> None:
        existing = await self.get_work_log(workspace_id, log_id, owner_id=owner_id)
        if existing is None:
            raise WorkspaceStorageError("work log not found")
        del self._work_logs[workspace_id][log_id]

    async def update_appointment(self, apt: CalendarAppointment) -> CalendarAppointment:
        existing = await self.get_appointment(
            apt.workspace_id, apt.appointment_id, owner_id=apt.owner_id
        )
        if existing is None:
            raise WorkspaceStorageError("appointment not found")
        self._appointments[apt.workspace_id][apt.appointment_id] = apt
        return apt

    async def delete_appointment(self, workspace_id: str, owner_id: str, appointment_id: str) -> None:
        existing = await self.get_appointment(
            workspace_id, appointment_id, owner_id=owner_id
        )
        if existing is None:
            raise WorkspaceStorageError("appointment not found")
        del self._appointments[workspace_id][appointment_id]

    async def set_work_log_completed(
        self, workspace_id: str, owner_id: str, log_id: str,
        completed_at: datetime | None, *, now: datetime,
    ) -> CalendarWorkLog | None:
        existing = await self.get_work_log(workspace_id, log_id, owner_id=owner_id)
        if existing is None:
            return None
        updated = replace(existing, completed_at=completed_at, updated_at=now)
        self._work_logs[workspace_id][log_id] = updated
        return updated

    async def set_appointment_completed(
        self, workspace_id: str, owner_id: str, appointment_id: str,
        completed_at: datetime | None, *, now: datetime,
    ) -> CalendarAppointment | None:
        existing = await self.get_appointment(
            workspace_id, appointment_id, owner_id=owner_id
        )
        if existing is None:
            return None
        updated = replace(existing, completed_at=completed_at, updated_at=now)
        self._appointments[workspace_id][appointment_id] = updated
        return updated

    async def find_work_log_owner(self, workspace_id: str, log_id: str) -> str | None:
        _safe_identifier("workspace_id", workspace_id)
        _safe_identifier("log_id", log_id)
        found = self._work_logs.get(workspace_id, {}).get(log_id)
        return found.owner_id if found is not None and found.deleted_at is None else None

    async def find_appointment_owner(self, workspace_id: str, appointment_id: str) -> str | None:
        _safe_identifier("workspace_id", workspace_id)
        _safe_identifier("appointment_id", appointment_id)
        found = self._appointments.get(workspace_id, {}).get(appointment_id)
        return found.owner_id if found is not None and found.deleted_at is None else None

    async def trash_work_log(self, workspace_id: str, owner_id: str, log_id: str) -> bool:
        _safe_identifier("workspace_id", workspace_id)
        _safe_identifier("owner_id", owner_id)
        _safe_identifier("log_id", log_id)
        found = self._work_logs.get(workspace_id, {}).get(log_id)
        if found is None or found.owner_id != owner_id:
            return False
        if found.deleted_at is None:
            self._work_logs[workspace_id][log_id] = replace(found, deleted_at=_trash_now())
        return True

    async def get_trashed_work_log(
        self, workspace_id: str, log_id: str, *, owner_id: str
    ) -> CalendarWorkLog | None:
        _safe_identifier("workspace_id", workspace_id)
        _safe_identifier("owner_id", owner_id)
        _safe_identifier("log_id", log_id)
        found = self._work_logs.get(workspace_id, {}).get(log_id)
        if found is None or found.owner_id != owner_id or found.deleted_at is None:
            return None
        return found

    async def list_trashed_work_logs(
        self, workspace_id: str, *, owner_id: str, limit: int = 100  # tier-limit-keep: 3 기존 캘린더 목록과 같은 조회 상한
    ) -> tuple[CalendarWorkLog, ...]:
        _safe_identifier("workspace_id", workspace_id)
        _safe_identifier("owner_id", owner_id)
        bounded_limit = max(1, min(limit, MAX_CALENDAR_LIST_LIMIT))  # tier-limit-keep: 3 기존 캘린더 목록과 같은 조회 상한
        results = [
            item for item in self._work_logs.get(workspace_id, {}).values()
            if item.owner_id == owner_id and item.deleted_at is not None
        ]
        results.sort(key=lambda x: (x.deleted_at, x.log_id), reverse=True)
        return tuple(results[:bounded_limit])

    async def list_trashed_work_logs_page(
        self, workspace_id: str, *, owner_id: str, limit: int | None = None, cursor: str | None = None
    ) -> tuple[list[CalendarWorkLog], str | None]:
        _safe_identifier("workspace_id", workspace_id)
        _safe_identifier("owner_id", owner_id)
        owned = [item for item in self._work_logs.get(workspace_id, {}).values() if item.owner_id == owner_id]
        return _memory_trash_page(owned, "log_id", limit, cursor)

    async def restore_work_log(self, workspace_id: str, owner_id: str, log_id: str) -> bool:
        found = await self.get_trashed_work_log(workspace_id, log_id, owner_id=owner_id)
        if found is None or found.purging_at is not None:
            return False
        if project_file_trash_expired(_trash_iso(found.deleted_at)):
            return False
        self._work_logs[workspace_id][log_id] = replace(found, deleted_at=None)
        return True

    async def mark_work_log_purging(self, workspace_id: str, owner_id: str, log_id: str) -> bool:
        found = await self.get_trashed_work_log(workspace_id, log_id, owner_id=owner_id)
        if found is None or found.purging_at is not None:
            return False
        self._work_logs[workspace_id][log_id] = replace(found, purging_at=_trash_now())
        return True

    async def unmark_work_log_purging(
        self, workspace_id: str, owner_id: str, log_id: str, *, purging_at: datetime | str | None = None
    ) -> bool:
        found = await self.get_trashed_work_log(workspace_id, log_id, owner_id=owner_id)
        if found is None or found.purging_at is None:
            return False
        if purging_at is not None:
            wanted = _purging_marker_value(purging_at)
            if wanted is None or _purging_marker_value(found.purging_at) != wanted:
                return False
        self._work_logs[workspace_id][log_id] = replace(found, purging_at=None)
        return True

    async def purge_work_log(self, workspace_id: str, owner_id: str, log_id: str) -> bool:
        found = await self.get_trashed_work_log(workspace_id, log_id, owner_id=owner_id)
        if found is None:
            return False
        del self._work_logs[workspace_id][log_id]
        return True

    async def trash_appointment(self, workspace_id: str, owner_id: str, appointment_id: str) -> bool:
        _safe_identifier("workspace_id", workspace_id)
        _safe_identifier("owner_id", owner_id)
        _safe_identifier("appointment_id", appointment_id)
        found = self._appointments.get(workspace_id, {}).get(appointment_id)
        if found is None or found.owner_id != owner_id:
            return False
        if found.deleted_at is None:
            self._appointments[workspace_id][appointment_id] = replace(found, deleted_at=_trash_now())
        return True

    async def get_trashed_appointment(
        self, workspace_id: str, appointment_id: str, *, owner_id: str
    ) -> CalendarAppointment | None:
        _safe_identifier("workspace_id", workspace_id)
        _safe_identifier("owner_id", owner_id)
        _safe_identifier("appointment_id", appointment_id)
        found = self._appointments.get(workspace_id, {}).get(appointment_id)
        if found is None or found.owner_id != owner_id or found.deleted_at is None:
            return None
        return found

    async def list_trashed_appointments(
        self, workspace_id: str, *, owner_id: str, limit: int = 100  # tier-limit-keep: 3 기존 캘린더 목록과 같은 조회 상한
    ) -> tuple[CalendarAppointment, ...]:
        _safe_identifier("workspace_id", workspace_id)
        _safe_identifier("owner_id", owner_id)
        bounded_limit = max(1, min(limit, MAX_CALENDAR_LIST_LIMIT))  # tier-limit-keep: 3 기존 캘린더 목록과 같은 조회 상한
        results = [
            item for item in self._appointments.get(workspace_id, {}).values()
            if item.owner_id == owner_id and item.deleted_at is not None
        ]
        results.sort(key=lambda x: (x.deleted_at, x.appointment_id), reverse=True)
        return tuple(results[:bounded_limit])

    async def list_trashed_appointments_page(
        self, workspace_id: str, *, owner_id: str, limit: int | None = None, cursor: str | None = None
    ) -> tuple[list[CalendarAppointment], str | None]:
        _safe_identifier("workspace_id", workspace_id)
        _safe_identifier("owner_id", owner_id)
        owned = [item for item in self._appointments.get(workspace_id, {}).values() if item.owner_id == owner_id]
        return _memory_trash_page(owned, "appointment_id", limit, cursor)

    async def restore_appointment(self, workspace_id: str, owner_id: str, appointment_id: str) -> bool:
        found = await self.get_trashed_appointment(workspace_id, appointment_id, owner_id=owner_id)
        if found is None or found.purging_at is not None:
            return False
        if project_file_trash_expired(_trash_iso(found.deleted_at)):
            return False
        self._appointments[workspace_id][appointment_id] = replace(found, deleted_at=None)
        return True

    async def mark_appointment_purging(self, workspace_id: str, owner_id: str, appointment_id: str) -> bool:
        found = await self.get_trashed_appointment(workspace_id, appointment_id, owner_id=owner_id)
        if found is None or found.purging_at is not None:
            return False
        self._appointments[workspace_id][appointment_id] = replace(found, purging_at=_trash_now())
        return True

    async def unmark_appointment_purging(
        self, workspace_id: str, owner_id: str, appointment_id: str, *, purging_at: datetime | str | None = None
    ) -> bool:
        found = await self.get_trashed_appointment(workspace_id, appointment_id, owner_id=owner_id)
        if found is None or found.purging_at is None:
            return False
        if purging_at is not None:
            wanted = _purging_marker_value(purging_at)
            if wanted is None or _purging_marker_value(found.purging_at) != wanted:
                return False
        self._appointments[workspace_id][appointment_id] = replace(found, purging_at=None)
        return True

    async def purge_appointment(self, workspace_id: str, owner_id: str, appointment_id: str) -> bool:
        found = await self.get_trashed_appointment(workspace_id, appointment_id, owner_id=owner_id)
        if found is None:
            return False
        del self._appointments[workspace_id][appointment_id]
        return True


class D1CalendarStore:
    """Durable, workspace-scoped D1 implementation of CalendarStore for native
    Padiem Calendar work-log entries and appointments (#2834 Phase B-2).

    Guarantees:
    - Strict workspace isolation: workspace A cannot read or mutate workspace B.
    - Non-disclosing lookups: foreign ids resolve to None.
    - Parameter bounds and limits strictly enforced (MAX_CALENDAR_LIST_LIMIT).
    - Deterministic ordering matching InMemoryCalendarStore.
    - Preserves explicit timezones and UTC-normalized timestamps.
    - D1 failures fail closed, raising WorkspaceStorageError.
    """

    def __init__(self, db: Any | None) -> None:
        if db is None:
            raise ValueError("D1 binding (PADIEM_CHAT_DB) is required")
        self.db = db

    def _stmt(self, sql: str, *values: Any) -> Any:
        stmt = self.db.prepare(sql)
        if values:
            stmt = stmt.bind(*values)
        return stmt

    async def _run(self, sql: str, *values: Any) -> Any:
        stmt = self._stmt(sql, *values)
        try:
            return await stmt.run()
        except Exception as exc:
            raise WorkspaceStorageError(f"D1 write failed: {exc}") from exc

    async def _first(self, sql: str, *values: Any) -> dict[str, Any] | None:
        stmt = self._stmt(sql, *values)
        try:
            raw = await stmt.first()
            return _row_to_dict(raw)
        except Exception as exc:
            raise WorkspaceStorageError(f"D1 read failed: {exc}") from exc

    async def _all(self, sql: str, *values: Any) -> list[dict[str, Any]]:
        stmt = self._stmt(sql, *values)
        try:
            raw = await stmt.all()
        except Exception as exc:
            raise WorkspaceStorageError(f"D1 read failed: {exc}") from exc
        if isinstance(raw, (list, tuple)):
            rows = raw
        elif isinstance(raw, dict):
            rows = raw.get("results")
        else:
            rows = getattr(raw, "results", None)
            if rows is None:
                try:
                    rows = list(raw)
                except (TypeError, ValueError) as exc:
                    raise WorkspaceStorageError(f"D1 read failed: {exc}") from exc
        if rows is None:
            raise WorkspaceStorageError("D1 read failed: missing results")
        results: list[dict[str, Any]] = []
        for r in rows:
            d = _row_to_dict(r)
            if d is not None:
                results.append(d)
        return results

    def _work_log_from_row(self, row: dict[str, Any]) -> CalendarWorkLog:
        try:
            return CalendarWorkLog(
                log_id=str(row["id"]),
                workspace_id=str(row["workspace_id"]),
                owner_id=str(row["owner_id"]),
                date=parse_date(str(row["date"]), "date"),
                title=str(row["title"]),
                content=str(row["content"]) if row.get("content") is not None else None,
                created_at=parse_aware_datetime(row["created_at"], "created_at"),
                updated_at=parse_aware_datetime(row["updated_at"], "updated_at"),
                completed_at=parse_aware_datetime(row["completed_at"], "completed_at") if row.get("completed_at") else None,
                deleted_at=parse_aware_datetime(row["deleted_at"], "deleted_at") if row.get("deleted_at") else None,
                purging_at=parse_aware_datetime(row["purging_at"], "purging_at") if row.get("purging_at") else None,
            )
        except Exception as exc:
            raise WorkspaceStorageError(f"invalid calendar work log row: {exc}") from exc

    def _appointment_from_row(self, row: dict[str, Any]) -> CalendarAppointment:
        try:
            rem = row.get("reminder_minutes")
            return CalendarAppointment(
                appointment_id=str(row["id"]),
                workspace_id=str(row["workspace_id"]),
                owner_id=str(row["owner_id"]),
                appointment_type=AppointmentType(str(row["appointment_type"])),
                title=str(row["title"]),
                description=str(row["description"]) if row.get("description") is not None else None,
                date=parse_date(str(row["date"]), "date"),
                start_at=parse_aware_datetime(row["start_at"], "start_at") if row.get("start_at") else None,
                end_at=parse_aware_datetime(row["end_at"], "end_at") if row.get("end_at") else None,
                timezone=str(row["timezone"]) if row.get("timezone") else None,
                reminder_minutes=int(rem) if rem is not None else None,
                created_at=parse_aware_datetime(row["created_at"], "created_at"),
                updated_at=parse_aware_datetime(row["updated_at"], "updated_at"),
                completed_at=parse_aware_datetime(row["completed_at"], "completed_at") if row.get("completed_at") else None,
                deleted_at=parse_aware_datetime(row["deleted_at"], "deleted_at") if row.get("deleted_at") else None,
                purging_at=parse_aware_datetime(row["purging_at"], "purging_at") if row.get("purging_at") else None,
            )
        except Exception as exc:
            raise WorkspaceStorageError(f"invalid calendar appointment row: {exc}") from exc

    async def add_work_log(self, log: CalendarWorkLog) -> CalendarWorkLog:
        _safe_identifier("workspace_id", log.workspace_id)
        _safe_identifier("log_id", log.log_id)
        _safe_identifier("owner_id", log.owner_id)
        await self._run(
            "INSERT INTO padiem_calendar_work_log "
            "(id, workspace_id, owner_id, date, title, content, created_at, updated_at, completed_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            log.log_id,
            log.workspace_id,
            log.owner_id,
            log.date.isoformat(),
            log.title,
            log.content,
            log.created_at.isoformat(),
            log.updated_at.isoformat(),
            log.completed_at.isoformat() if log.completed_at else None,
        )
        return log

    async def get_work_log(
        self, workspace_id: str, log_id: str, *, owner_id: str
    ) -> CalendarWorkLog | None:
        _safe_identifier("workspace_id", workspace_id)
        _safe_identifier("log_id", log_id)
        _safe_identifier("owner_id", owner_id)
        # #2952: the owner predicate is part of the read, not a post-filter, so a
        # tenant-mate's row is never even loaded into this request.
        row = await self._first(
            "SELECT id, workspace_id, owner_id, date, title, content, created_at, updated_at, "
            "completed_at, deleted_at, purging_at "
            "FROM padiem_calendar_work_log "
            "WHERE workspace_id = ? AND owner_id = ? AND id = ? AND deleted_at IS NULL",
            workspace_id,
            owner_id,
            log_id,
        )
        if row is None:
            return None
        return self._work_log_from_row(row)

    async def list_work_logs(
        self,
        workspace_id: str,
        *,
        owner_id: str,
        start_date: date | None = None,
        end_date: date | None = None,
        limit: int = 100,
    ) -> tuple[CalendarWorkLog, ...]:
        _safe_identifier("workspace_id", workspace_id)
        _safe_identifier("owner_id", owner_id)
        bounded_limit = max(1, min(limit, MAX_CALENDAR_LIST_LIMIT))
        clauses = ["workspace_id = ?", "owner_id = ?", "deleted_at IS NULL"]
        params: list[Any] = [workspace_id, owner_id]
        if start_date is not None:
            clauses.append("date >= ?")
            params.append(start_date.isoformat())
        if end_date is not None:
            clauses.append("date <= ?")
            params.append(end_date.isoformat())
        params.append(bounded_limit)
        sql = (
            f"SELECT id, workspace_id, owner_id, date, title, content, created_at, updated_at, "
            f"completed_at, deleted_at, purging_at "
            f"FROM padiem_calendar_work_log "
            f"WHERE {' AND '.join(clauses)} "
            f"ORDER BY date ASC, created_at ASC, id ASC LIMIT ?"
        )
        rows = await self._all(sql, *params)
        return tuple(self._work_log_from_row(r) for r in rows)

    async def add_appointment(
        self, appointment: CalendarAppointment
    ) -> CalendarAppointment:
        _safe_identifier("workspace_id", appointment.workspace_id)
        _safe_identifier("appointment_id", appointment.appointment_id)
        _safe_identifier("owner_id", appointment.owner_id)
        await self._run(
            "INSERT INTO padiem_calendar_appointment "
            "(id, workspace_id, owner_id, appointment_type, title, description, "
            " date, start_at, end_at, timezone, reminder_minutes, created_at, updated_at, completed_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            appointment.appointment_id,
            appointment.workspace_id,
            appointment.owner_id,
            appointment.appointment_type.value,
            appointment.title,
            appointment.description,
            appointment.date.isoformat(),
            appointment.start_at.isoformat() if appointment.start_at else None,
            appointment.end_at.isoformat() if appointment.end_at else None,
            appointment.timezone,
            appointment.reminder_minutes,
            appointment.created_at.isoformat(),
            appointment.updated_at.isoformat(),
            appointment.completed_at.isoformat() if appointment.completed_at else None,
        )
        return appointment

    async def get_appointment(
        self, workspace_id: str, appointment_id: str, *, owner_id: str
    ) -> CalendarAppointment | None:
        _safe_identifier("workspace_id", workspace_id)
        _safe_identifier("appointment_id", appointment_id)
        _safe_identifier("owner_id", owner_id)
        row = await self._first(
            "SELECT id, workspace_id, owner_id, appointment_type, title, description, "
            "date, start_at, end_at, timezone, reminder_minutes, created_at, updated_at, "
            "completed_at, deleted_at, purging_at "
            "FROM padiem_calendar_appointment "
            "WHERE workspace_id = ? AND owner_id = ? AND id = ? AND deleted_at IS NULL",
            workspace_id,
            owner_id,
            appointment_id,
        )
        if row is None:
            return None
        return self._appointment_from_row(row)

    async def list_appointments(
        self,
        workspace_id: str,
        *,
        owner_id: str,
        start_date: date | None = None,
        end_date: date | None = None,
        limit: int = 100,
    ) -> tuple[CalendarAppointment, ...]:
        _safe_identifier("workspace_id", workspace_id)
        _safe_identifier("owner_id", owner_id)
        bounded_limit = max(1, min(limit, MAX_CALENDAR_LIST_LIMIT))
        clauses = ["workspace_id = ?", "owner_id = ?", "deleted_at IS NULL"]
        params: list[Any] = [workspace_id, owner_id]
        if start_date is not None:
            clauses.append("date >= ?")
            params.append(start_date.isoformat())
        if end_date is not None:
            clauses.append("date <= ?")
            params.append(end_date.isoformat())
        params.append(bounded_limit)
        sql = (
            f"SELECT id, workspace_id, owner_id, appointment_type, title, description, "
            f"date, start_at, end_at, timezone, reminder_minutes, created_at, updated_at, "
            f"completed_at, deleted_at, purging_at "
            f"FROM padiem_calendar_appointment "
            f"WHERE {' AND '.join(clauses)} "
            f"ORDER BY date ASC, COALESCE(start_at, '') ASC, id ASC LIMIT ?"
        )
        rows = await self._all(sql, *params)
        return tuple(self._appointment_from_row(r) for r in rows)



    async def update_work_log(self, log: CalendarWorkLog) -> CalendarWorkLog:
        _safe_identifier("workspace_id", log.workspace_id)
        _safe_identifier("log_id", log.log_id)
        _safe_identifier("owner_id", log.owner_id)
        await self._run(
            "UPDATE padiem_calendar_work_log SET date=?, title=?, content=?, updated_at=?, completed_at=? "
            "WHERE workspace_id=? AND owner_id=? AND id=? AND deleted_at IS NULL",
            log.date.isoformat(), log.title, log.content, log.updated_at.isoformat(),
            log.completed_at.isoformat() if log.completed_at else None,
            log.workspace_id, log.owner_id, log.log_id,
        )
        if await self.get_work_log(log.workspace_id, log.log_id, owner_id=log.owner_id) is None:
            raise WorkspaceStorageError("work log not found")
        return log

    async def delete_work_log(self, workspace_id: str, owner_id: str, log_id: str) -> None:
        _safe_identifier("workspace_id", workspace_id)
        _safe_identifier("owner_id", owner_id)
        _safe_identifier("log_id", log_id)
        await self._run(
            "DELETE FROM padiem_calendar_work_log WHERE workspace_id=? AND owner_id=? AND id=?",
            workspace_id, owner_id, log_id,
        )

    async def update_appointment(self, apt: CalendarAppointment) -> CalendarAppointment:
        _safe_identifier("workspace_id", apt.workspace_id)
        _safe_identifier("owner_id", apt.owner_id)
        _safe_identifier("appointment_id", apt.appointment_id)
        await self._run(
            "UPDATE padiem_calendar_appointment SET appointment_type=?, title=?, description=?, "
            "date=?, start_at=?, end_at=?, timezone=?, reminder_minutes=?, updated_at=?, completed_at=? "
            "WHERE workspace_id=? AND owner_id=? AND id=? AND deleted_at IS NULL",
            apt.appointment_type.value, apt.title, apt.description, apt.date.isoformat(),
            apt.start_at.isoformat() if apt.start_at else None,
            apt.end_at.isoformat() if apt.end_at else None,
            apt.timezone, apt.reminder_minutes, apt.updated_at.isoformat(),
            apt.completed_at.isoformat() if apt.completed_at else None,
            apt.workspace_id, apt.owner_id, apt.appointment_id,
        )
        if await self.get_appointment(apt.workspace_id, apt.appointment_id, owner_id=apt.owner_id) is None:
            raise WorkspaceStorageError("appointment not found")
        return apt

    async def delete_appointment(self, workspace_id: str, owner_id: str, appointment_id: str) -> None:
        _safe_identifier("workspace_id", workspace_id)
        _safe_identifier("owner_id", owner_id)
        _safe_identifier("appointment_id", appointment_id)
        await self._run(
            "DELETE FROM padiem_calendar_appointment WHERE workspace_id=? AND owner_id=? AND id=?",
            workspace_id, owner_id, appointment_id,
        )

    async def set_work_log_completed(
        self, workspace_id: str, owner_id: str, log_id: str,
        completed_at: datetime | None, *, now: datetime,
    ) -> CalendarWorkLog | None:
        _safe_identifier("workspace_id", workspace_id)
        _safe_identifier("owner_id", owner_id)
        _safe_identifier("log_id", log_id)
        await self._run(
            "UPDATE padiem_calendar_work_log SET completed_at=?, updated_at=? "
            "WHERE workspace_id=? AND owner_id=? AND id=? AND deleted_at IS NULL",
            completed_at.isoformat() if completed_at else None,
            now.isoformat(), workspace_id, owner_id, log_id,
        )
        return await self.get_work_log(workspace_id, log_id, owner_id=owner_id)

    async def set_appointment_completed(
        self, workspace_id: str, owner_id: str, appointment_id: str,
        completed_at: datetime | None, *, now: datetime,
    ) -> CalendarAppointment | None:
        _safe_identifier("workspace_id", workspace_id)
        _safe_identifier("owner_id", owner_id)
        _safe_identifier("appointment_id", appointment_id)
        await self._run(
            "UPDATE padiem_calendar_appointment SET completed_at=?, updated_at=? "
            "WHERE workspace_id=? AND owner_id=? AND id=? AND deleted_at IS NULL",
            completed_at.isoformat() if completed_at else None,
            now.isoformat(), workspace_id, owner_id, appointment_id,
        )
        return await self.get_appointment(workspace_id, appointment_id, owner_id=owner_id)

    async def find_work_log_owner(self, workspace_id: str, log_id: str) -> str | None:
        _safe_identifier("workspace_id", workspace_id)
        _safe_identifier("log_id", log_id)
        row = await self._first(
            "SELECT owner_id FROM padiem_calendar_work_log WHERE workspace_id=? AND id=? AND deleted_at IS NULL",
            workspace_id, log_id,
        )
        return str(row["owner_id"]) if row is not None else None

    async def find_appointment_owner(self, workspace_id: str, appointment_id: str) -> str | None:
        _safe_identifier("workspace_id", workspace_id)
        _safe_identifier("appointment_id", appointment_id)
        row = await self._first(
            "SELECT owner_id FROM padiem_calendar_appointment WHERE workspace_id=? AND id=? AND deleted_at IS NULL",
            workspace_id, appointment_id,
        )
        return str(row["owner_id"]) if row is not None else None

    async def _including_trashed_work_log(
        self, workspace_id: str, owner_id: str, log_id: str
    ) -> CalendarWorkLog | None:
        _safe_identifier("workspace_id", workspace_id)
        _safe_identifier("owner_id", owner_id)
        _safe_identifier("log_id", log_id)
        row = await self._first(
            "SELECT id, workspace_id, owner_id, date, title, content, created_at, updated_at, "
            "completed_at, deleted_at, purging_at FROM padiem_calendar_work_log "
            "WHERE workspace_id=? AND owner_id=? AND id=?",
            workspace_id, owner_id, log_id,
        )
        return self._work_log_from_row(row) if row is not None else None

    async def _including_trashed_appointment(
        self, workspace_id: str, owner_id: str, appointment_id: str
    ) -> CalendarAppointment | None:
        _safe_identifier("workspace_id", workspace_id)
        _safe_identifier("owner_id", owner_id)
        _safe_identifier("appointment_id", appointment_id)
        row = await self._first(
            "SELECT id, workspace_id, owner_id, appointment_type, title, description, "
            "date, start_at, end_at, timezone, reminder_minutes, created_at, updated_at, "
            "completed_at, deleted_at, purging_at FROM padiem_calendar_appointment "
            "WHERE workspace_id=? AND owner_id=? AND id=?",
            workspace_id, owner_id, appointment_id,
        )
        return self._appointment_from_row(row) if row is not None else None

    async def trash_work_log(self, workspace_id: str, owner_id: str, log_id: str) -> bool:
        found = await self._including_trashed_work_log(workspace_id, owner_id, log_id)
        if found is None:
            return False
        if found.deleted_at is None:
            await self._run(
                "UPDATE padiem_calendar_work_log SET deleted_at=? "
                "WHERE workspace_id=? AND owner_id=? AND id=? AND deleted_at IS NULL",
                _trash_iso(_trash_now()), workspace_id, owner_id, log_id,
            )
        return True

    async def get_trashed_work_log(
        self, workspace_id: str, log_id: str, *, owner_id: str
    ) -> CalendarWorkLog | None:
        found = await self._including_trashed_work_log(workspace_id, owner_id, log_id)
        return found if found is not None and found.deleted_at is not None else None

    async def list_trashed_work_logs(
        self, workspace_id: str, *, owner_id: str, limit: int = 100  # tier-limit-keep: 3 기존 캘린더 목록과 같은 조회 상한
    ) -> tuple[CalendarWorkLog, ...]:
        _safe_identifier("workspace_id", workspace_id)
        _safe_identifier("owner_id", owner_id)
        bounded_limit = max(1, min(limit, MAX_CALENDAR_LIST_LIMIT))  # tier-limit-keep: 3 기존 캘린더 목록과 같은 조회 상한
        rows = await self._all(
            "SELECT id, workspace_id, owner_id, date, title, content, created_at, updated_at, "
            "completed_at, deleted_at, purging_at FROM padiem_calendar_work_log "
            "WHERE workspace_id=? AND owner_id=? AND deleted_at IS NOT NULL "
            "ORDER BY deleted_at DESC, id DESC LIMIT ?",
            workspace_id, owner_id, bounded_limit,
        )
        return tuple(self._work_log_from_row(row) for row in rows)

    async def list_trashed_work_logs_page(
        self, workspace_id: str, *, owner_id: str, limit: int | None = None, cursor: str | None = None
    ) -> tuple[list[CalendarWorkLog], str | None]:
        rows, next_cursor = await self._trash_page(
            "padiem_calendar_work_log", "id, workspace_id, owner_id, date, title, content, created_at, updated_at, "
            "completed_at, deleted_at, purging_at", workspace_id, owner_id, limit, cursor)
        return [self._work_log_from_row(row) for row in rows], next_cursor

    async def _trash_page(self, table: str, columns: str, workspace_id: str, owner_id: str,
                          limit: Any, cursor: str | None) -> tuple[list[dict[str, Any]], str | None]:
        _safe_identifier("workspace_id", workspace_id)
        _safe_identifier("owner_id", owner_id)
        size = _trash_page_size(limit)
        after, values = trash_after_sql(cursor)
        rows = await self._all(
            f"SELECT {columns} FROM {table} WHERE workspace_id=? AND owner_id=? AND deleted_at IS NOT NULL"
            + after + " ORDER BY deleted_at DESC, id DESC LIMIT ?",
            workspace_id, owner_id, *values, size + 1,
        )
        return trash_page(rows, size)

    async def restore_work_log(self, workspace_id: str, owner_id: str, log_id: str) -> bool:
        found = await self.get_trashed_work_log(workspace_id, log_id, owner_id=owner_id)
        if found is None or found.purging_at is not None:
            return False
        if project_file_trash_expired(_trash_iso(found.deleted_at)):
            return False
        await self._run(
            "UPDATE padiem_calendar_work_log SET deleted_at=NULL "
            "WHERE workspace_id=? AND owner_id=? AND id=? AND deleted_at IS NOT NULL AND purging_at IS NULL",
            workspace_id, owner_id, log_id,
        )
        return await self.get_work_log(workspace_id, log_id, owner_id=owner_id) is not None

    async def mark_work_log_purging(self, workspace_id: str, owner_id: str, log_id: str) -> bool:
        _safe_identifier("workspace_id", workspace_id)
        _safe_identifier("owner_id", owner_id)
        _safe_identifier("log_id", log_id)
        found = await self._including_trashed_work_log(workspace_id, owner_id, log_id)
        if found is None or found.deleted_at is None or found.purging_at is not None:
            return False
        marked_at = _trash_iso(_trash_now())
        await self._run(
            "UPDATE padiem_calendar_work_log SET purging_at=? "
            "WHERE workspace_id=? AND owner_id=? AND id=? AND deleted_at IS NOT NULL AND purging_at IS NULL",
            marked_at, workspace_id, owner_id, log_id,
        )
        row = await self._first(
            "SELECT purging_at FROM padiem_calendar_work_log WHERE workspace_id=? AND owner_id=? AND id=?",
            workspace_id, owner_id, log_id,
        )
        return row is not None and row.get("purging_at") == marked_at

    async def unmark_work_log_purging(
        self, workspace_id: str, owner_id: str, log_id: str, *, purging_at: datetime | str | None = None
    ) -> bool:
        _safe_identifier("workspace_id", workspace_id)
        _safe_identifier("owner_id", owner_id)
        _safe_identifier("log_id", log_id)
        if purging_at is None:
            await self._run(
                "UPDATE padiem_calendar_work_log SET purging_at=NULL "
                "WHERE workspace_id=? AND owner_id=? AND id=? AND deleted_at IS NOT NULL AND purging_at IS NOT NULL",
                workspace_id, owner_id, log_id,
            )
        else:
            current = await self._first(
                "SELECT purging_at FROM padiem_calendar_work_log WHERE workspace_id=? AND owner_id=? AND id=?",
                workspace_id, owner_id, log_id,
            )
            stored = current.get("purging_at") if current is not None else None
            wanted = _purging_marker_value(purging_at)
            if wanted is not None and _purging_marker_value(stored) == wanted:
                await self._run(
                    "UPDATE padiem_calendar_work_log SET purging_at=NULL "
                    "WHERE workspace_id=? AND owner_id=? AND id=? AND deleted_at IS NOT NULL AND purging_at=?",
                    workspace_id, owner_id, log_id, stored,
                )
        row = await self._first(
            "SELECT deleted_at, purging_at FROM padiem_calendar_work_log WHERE workspace_id=? AND owner_id=? AND id=?",
            workspace_id, owner_id, log_id,
        )
        return row is not None and row.get("deleted_at") is not None and not row.get("purging_at")

    async def purge_work_log(self, workspace_id: str, owner_id: str, log_id: str) -> bool:
        if await self.get_trashed_work_log(workspace_id, log_id, owner_id=owner_id) is None:
            return False
        await self._run(
            "DELETE FROM padiem_calendar_work_log WHERE workspace_id=? AND owner_id=? AND id=? AND deleted_at IS NOT NULL",
            workspace_id, owner_id, log_id,
        )
        row = await self._first(
            "SELECT 1 AS present FROM padiem_calendar_work_log WHERE workspace_id=? AND id=?",
            workspace_id, log_id,
        )
        return row is None

    async def trash_appointment(self, workspace_id: str, owner_id: str, appointment_id: str) -> bool:
        found = await self._including_trashed_appointment(workspace_id, owner_id, appointment_id)
        if found is None:
            return False
        if found.deleted_at is None:
            await self._run(
                "UPDATE padiem_calendar_appointment SET deleted_at=? "
                "WHERE workspace_id=? AND owner_id=? AND id=? AND deleted_at IS NULL",
                _trash_iso(_trash_now()), workspace_id, owner_id, appointment_id,
            )
        return True

    async def get_trashed_appointment(
        self, workspace_id: str, appointment_id: str, *, owner_id: str
    ) -> CalendarAppointment | None:
        found = await self._including_trashed_appointment(workspace_id, owner_id, appointment_id)
        return found if found is not None and found.deleted_at is not None else None

    async def list_trashed_appointments(
        self, workspace_id: str, *, owner_id: str, limit: int = 100  # tier-limit-keep: 3 기존 캘린더 목록과 같은 조회 상한
    ) -> tuple[CalendarAppointment, ...]:
        _safe_identifier("workspace_id", workspace_id)
        _safe_identifier("owner_id", owner_id)
        bounded_limit = max(1, min(limit, MAX_CALENDAR_LIST_LIMIT))  # tier-limit-keep: 3 기존 캘린더 목록과 같은 조회 상한
        rows = await self._all(
            "SELECT id, workspace_id, owner_id, appointment_type, title, description, "
            "date, start_at, end_at, timezone, reminder_minutes, created_at, updated_at, "
            "completed_at, deleted_at, purging_at FROM padiem_calendar_appointment "
            "WHERE workspace_id=? AND owner_id=? AND deleted_at IS NOT NULL "
            "ORDER BY deleted_at DESC, id DESC LIMIT ?",
            workspace_id, owner_id, bounded_limit,
        )
        return tuple(self._appointment_from_row(row) for row in rows)

    async def list_trashed_appointments_page(
        self, workspace_id: str, *, owner_id: str, limit: int | None = None, cursor: str | None = None
    ) -> tuple[list[CalendarAppointment], str | None]:
        rows, next_cursor = await self._trash_page(
            "padiem_calendar_appointment", "id, workspace_id, owner_id, appointment_type, title, description, "
            "date, start_at, end_at, timezone, reminder_minutes, created_at, updated_at, "
            "completed_at, deleted_at, purging_at", workspace_id, owner_id, limit, cursor)
        return [self._appointment_from_row(row) for row in rows], next_cursor

    async def restore_appointment(self, workspace_id: str, owner_id: str, appointment_id: str) -> bool:
        found = await self.get_trashed_appointment(workspace_id, appointment_id, owner_id=owner_id)
        if found is None or found.purging_at is not None:
            return False
        if project_file_trash_expired(_trash_iso(found.deleted_at)):
            return False
        await self._run(
            "UPDATE padiem_calendar_appointment SET deleted_at=NULL "
            "WHERE workspace_id=? AND owner_id=? AND id=? AND deleted_at IS NOT NULL AND purging_at IS NULL",
            workspace_id, owner_id, appointment_id,
        )
        return await self.get_appointment(workspace_id, appointment_id, owner_id=owner_id) is not None

    async def mark_appointment_purging(self, workspace_id: str, owner_id: str, appointment_id: str) -> bool:
        _safe_identifier("workspace_id", workspace_id)
        _safe_identifier("owner_id", owner_id)
        _safe_identifier("appointment_id", appointment_id)
        found = await self._including_trashed_appointment(workspace_id, owner_id, appointment_id)
        if found is None or found.deleted_at is None or found.purging_at is not None:
            return False
        marked_at = _trash_iso(_trash_now())
        await self._run(
            "UPDATE padiem_calendar_appointment SET purging_at=? "
            "WHERE workspace_id=? AND owner_id=? AND id=? AND deleted_at IS NOT NULL AND purging_at IS NULL",
            marked_at, workspace_id, owner_id, appointment_id,
        )
        row = await self._first(
            "SELECT purging_at FROM padiem_calendar_appointment WHERE workspace_id=? AND owner_id=? AND id=?",
            workspace_id, owner_id, appointment_id,
        )
        return row is not None and row.get("purging_at") == marked_at

    async def unmark_appointment_purging(
        self, workspace_id: str, owner_id: str, appointment_id: str, *, purging_at: datetime | str | None = None
    ) -> bool:
        _safe_identifier("workspace_id", workspace_id)
        _safe_identifier("owner_id", owner_id)
        _safe_identifier("appointment_id", appointment_id)
        if purging_at is None:
            await self._run(
                "UPDATE padiem_calendar_appointment SET purging_at=NULL "
                "WHERE workspace_id=? AND owner_id=? AND id=? AND deleted_at IS NOT NULL AND purging_at IS NOT NULL",
                workspace_id, owner_id, appointment_id,
            )
        else:
            current = await self._first(
                "SELECT purging_at FROM padiem_calendar_appointment WHERE workspace_id=? AND owner_id=? AND id=?",
                workspace_id, owner_id, appointment_id,
            )
            stored = current.get("purging_at") if current is not None else None
            wanted = _purging_marker_value(purging_at)
            if wanted is not None and _purging_marker_value(stored) == wanted:
                await self._run(
                    "UPDATE padiem_calendar_appointment SET purging_at=NULL "
                    "WHERE workspace_id=? AND owner_id=? AND id=? AND deleted_at IS NOT NULL AND purging_at=?",
                    workspace_id, owner_id, appointment_id, stored,
                )
        row = await self._first(
            "SELECT deleted_at, purging_at FROM padiem_calendar_appointment WHERE workspace_id=? AND owner_id=? AND id=?",
            workspace_id, owner_id, appointment_id,
        )
        return row is not None and row.get("deleted_at") is not None and not row.get("purging_at")

    async def purge_appointment(self, workspace_id: str, owner_id: str, appointment_id: str) -> bool:
        if await self.get_trashed_appointment(workspace_id, appointment_id, owner_id=owner_id) is None:
            return False
        await self._run(
            "DELETE FROM padiem_calendar_appointment WHERE workspace_id=? AND owner_id=? AND id=? AND deleted_at IS NOT NULL",
            workspace_id, owner_id, appointment_id,
        )
        row = await self._first(
            "SELECT 1 AS present FROM padiem_calendar_appointment WHERE workspace_id=? AND id=?",
            workspace_id, appointment_id,
        )
        return row is None

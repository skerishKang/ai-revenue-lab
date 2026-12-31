"""Owner-scoped work ledger for the PDF to Markdown utility (#5568).

D1 stores names, bounded status and the bounded verification report only. The
original PDF and the converted Markdown live as R2 objects under the signed-in
owner's own key prefix, so a record never carries document content and a read
cannot address another owner's bytes.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import Any

from .document_convert_trash import DocumentConvertTrash, Target, UPLOAD_PENDING
from .d1_rows import rows_from_result

JOB_STATUS_QUEUED = "queued"
JOB_STATUS_WORKING = "working"
JOB_STATUS_REVIEWED = "reviewed"
JOB_STATUS_DONE = "done"
JOB_STATUS_FAILED = "failed"
#: The owner's UX vocabulary: 준비중 -> 변환중 -> 검토중 -> 완료, plus failure.
DOCUMENT_STATUS_SEQUENCE = (
    JOB_STATUS_QUEUED,
    JOB_STATUS_WORKING,
    JOB_STATUS_REVIEWED,
    JOB_STATUS_DONE,
)
_DOCUMENT_STATUSES = frozenset((*DOCUMENT_STATUS_SEQUENCE, JOB_STATUS_FAILED))

MAX_DOCUMENT_JOBS_PAGE = 50  # tier-limit-keep: 5 회원 기본 목록 값
MAX_REPORT_JSON_CHARS = 12_000  # tier-limit-keep: 2 migration 066 report_json CHECK

#: #7834: a row that never reached a terminal state within this window is shown
#: as a timed-out failure. The judgement is made when the row is read, so the
#: stored bytes stay untouched — no migration, no batch rewrite — and a run
#: that is genuinely still alive (a 30 page scan) is far inside the window.
ABANDONED_AFTER_SECONDS = 3600.0
ABANDONED_ERROR_CODE = "convert_timed_out"
_NON_TERMINAL_STATUSES = frozenset((JOB_STATUS_QUEUED, JOB_STATUS_WORKING))


def _as_utc(value: Any) -> datetime | None:
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)


def abandoned_row(status: Any, updated_at: Any, now: datetime | None = None) -> bool:
    """True when a non-terminal row is older than ``ABANDONED_AFTER_SECONDS``.

    An unreadable timestamp is not treated as abandoned: the stored status is
    the answer, which is what the row said before this rule existed.
    """

    if status not in _NON_TERMINAL_STATUSES:
        return False
    updated = _as_utc(updated_at)
    if updated is None:
        return False
    reference = now or datetime.now(timezone.utc)
    return (reference - updated).total_seconds() >= ABANDONED_AFTER_SECONDS


def _presented_status(status: Any, updated_at: Any) -> tuple[Any, str | None]:
    """The status the owner sees, and the code that explains a timed-out row."""

    if abandoned_row(status, updated_at):
        return JOB_STATUS_FAILED, ABANDONED_ERROR_CODE
    return status, None

#: One page of a scan conversion. A page that reached a terminal state is not
#: read again, which is what makes a host restart resume instead of restart.
PAGE_STATUS_PENDING = "pending"
PAGE_STATUS_WORKING = "working"
PAGE_STATUS_OK = "ok"
PAGE_STATUS_PARTIAL_LENGTH = "partial_length"
PAGE_STATUS_FAILED = "failed"
PAGE_STATUSES = frozenset(
    (
        PAGE_STATUS_PENDING,
        PAGE_STATUS_WORKING,
        PAGE_STATUS_OK,
        PAGE_STATUS_PARTIAL_LENGTH,
        PAGE_STATUS_FAILED,
    )
)
#: A page whose text was obtained, whole or partial.
PAGE_STATUS_READ = frozenset((PAGE_STATUS_OK, PAGE_STATUS_PARTIAL_LENGTH))
PAGE_KIND_TEXT = "text"
PAGE_KIND_SCAN = "scan"
PAGE_KINDS = frozenset((PAGE_KIND_TEXT, PAGE_KIND_SCAN))


def _summarize_agreement(report: Any) -> Any:
    """Bound the verification report to fit MAX_REPORT_JSON_CHARS as valid JSON.

    Per-page agreement rows never fit for long documents (100 pages already
    overflow), and cutting the JSON string corrupts it, so the whole report
    was discarded on read. Instead keep the document-level minimum/mean plus
    the page numbers that need review and the first few mismatches.
    """
    if not isinstance(report, dict):
        return report
    agreement = report.get("agreement")
    if not isinstance(agreement, list):
        return report
    if len(json.dumps(report, ensure_ascii=False)) <= MAX_REPORT_JSON_CHARS:
        return report
    rows = agreement
    coverages = [r.get("character_coverage") for r in rows if isinstance(r, dict) and isinstance(r.get("character_coverage"), (int, float))]
    digits = [r.get("digit_preservation") for r in rows if isinstance(r, dict) and isinstance(r.get("digit_preservation"), (int, float))]
    orders = [r.get("reading_order") for r in rows if isinstance(r, dict) and isinstance(r.get("reading_order"), (int, float))]
    review_pages = [r.get("page") for r in rows if isinstance(r, dict) and isinstance(r.get("page"), int) and (not isinstance(r.get("character_coverage"), (int, float)) or r.get("character_coverage") < 0.99)]

    def mean(values: list[float]) -> float | None:
        return round(sum(values) / len(values), 4) if values else None

    def lowest(values: list[float]) -> float | None:
        return round(min(values), 4) if values else None

    summary = {
        "page_count": report.get("page_count"),
        "agreement_summary": {
            "page_count": len(rows),
            "min_character_coverage": lowest(coverages),
            "mean_character_coverage": mean(coverages),
            "min_digit_preservation": lowest(digits),
            "mean_digit_preservation": mean(digits),
            "min_reading_order": lowest(orders),
            "mean_reading_order": mean(orders),
            "review_pages": review_pages[:50],
            "review_page_count": len(review_pages),
            "summarized": True,
        },
        "mismatches": (report.get("mismatches") if isinstance(report.get("mismatches"), list) else [])[:20],
        "warnings": (report.get("warnings") if isinstance(report.get("warnings"), list) else [])[:20],
    }
    if len(json.dumps(summary, ensure_ascii=False)) > MAX_REPORT_JSON_CHARS:
        summary["mismatches"] = summary["mismatches"][:5]
        summary["warnings"] = summary["warnings"][:5]
    return summary


def _encode_report(report: Any) -> str | None:
    if report is None:
        return None
    summarized = _summarize_agreement(report)
    return json.dumps(summarized, ensure_ascii=False)[:MAX_REPORT_JSON_CHARS]


def _now_iso() -> str:
    return (
        datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    )


def _claim_timestamp(observed_updated_at: str) -> str:
    """The ``updated_at`` a run claim writes: now, and always later than observed.

    The claim and its release recognise "this exact claim" by its timestamp.
    ``updated_at`` has millisecond resolution, so an upload followed at once by
    its run (or another process's clock a little behind) would otherwise write
    the very value it read, and a release given the observed row would then
    match a claim it does not own. One millisecond past the observed value is
    still "just now" to every reader of this column.
    """

    now = _now_iso()
    try:
        observed = datetime.fromisoformat(str(observed_updated_at).replace("Z", "+00:00"))
        current = datetime.fromisoformat(now.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return now
    if current > observed:
        return now
    later = observed + timedelta(milliseconds=1)
    return later.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace(
        "+00:00", "Z"
    )


def _job_id() -> str:
    return "dcj_" + uuid.uuid4().hex


def _item_id() -> str:
    return "dci_" + uuid.uuid4().hex


def _validate_id(value: object, prefix: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{prefix} 형식이 올바르지 않습니다.")
    text = value.strip()
    if len(text) != len(prefix) + 32 or not text.startswith(prefix):
        raise ValueError(f"{prefix} 형식이 올바르지 않습니다.")
    if any(ch not in "0123456789abcdef" for ch in text[len(prefix):]):
        raise ValueError(f"{prefix} 형식이 올바르지 않습니다.")
    return text


def validate_job_id(value: object) -> str | None:
    return _validate_id(value, "dcj_")


def validate_item_id(value: object) -> str | None:
    return _validate_id(value, "dci_")


def original_object_key(user_id: str, job_id: str, item_id: str) -> str:
    # Every component comes from a verified session or a validated opaque id.
    return f"documents/{user_id}/convert/{job_id}/{item_id}.pdf"


def markdown_object_key(user_id: str, job_id: str, item_id: str) -> str:
    return f"documents/{user_id}/convert/{job_id}/{item_id}.md"


def scan_page_image_key(user_id: str, job_id: str, item_id: str, page_number: int) -> str:
    """The page image is a transient object; it is removed when the page ends."""

    return f"documents/{user_id}/convert/{job_id}/{item_id}/pages/{page_number}.jpg"


def scan_page_markdown_key(user_id: str, job_id: str, item_id: str, page_number: int) -> str:
    return f"documents/{user_id}/convert/{job_id}/{item_id}/pages/{page_number}.md"


def _row_to_dict(row: Any) -> dict[str, Any] | None:
    if row is None:
        return None
    if isinstance(row, dict):
        return dict(row)
    to_py = getattr(row, "to_py", None)
    if callable(to_py):
        converted = to_py()
        if isinstance(converted, dict):
            return dict(converted)
    try:
        return dict(row)
    except (TypeError, ValueError):
        return None


def _rows_from_result(result: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in rows_from_result(result):
        converted = _row_to_dict(row)
        if converted is not None:
            out.append(converted)
    return out


@dataclass(frozen=True, slots=True)
class ConvertItemRecord:
    id: str
    job_id: str
    name: str
    status: str
    page_count: int
    character_count: int
    original_key: str
    markdown_key: str | None
    report: dict[str, Any] | None
    error_code: str | None
    created_at: str
    updated_at: str

    def public_dict(self) -> dict[str, Any]:
        status, timeout_code = _presented_status(self.status, self.updated_at)
        return {
            "id": self.id,
            "job_id": self.job_id,
            "name": self.name,
            "status": status,
            "page_count": self.page_count,
            "character_count": self.character_count,
            "has_markdown": self.markdown_key is not None,
            "has_original": True,
            "report": self.report,
            "error_code": self.error_code or timeout_code,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass(frozen=True, slots=True)
class ScanPageRecord:
    """One page's sub-work state. The text itself is not in this row."""

    id: str
    item_id: str
    page_number: int
    kind: str
    status: str
    attempts: int
    prompt_tokens: int | None
    reasoning_tokens: int | None
    completion_tokens: int | None
    seconds: float | None
    error_code: str | None
    markdown_key: str | None
    completed_at: str | None

    @property
    def read(self) -> bool:
        return self.status in PAGE_STATUS_READ

    def public_dict(self) -> dict[str, Any]:
        return {
            "page": self.page_number,
            "kind": self.kind,
            "status": self.status,
            "attempts": self.attempts,
            "tokens": {
                "prompt": self.prompt_tokens,
                "reasoning": self.reasoning_tokens,
                "completion": self.completion_tokens,
            },
            "seconds": self.seconds,
            "error_code": self.error_code,
        }


def _scan_page_from_row(row: dict[str, Any]) -> ScanPageRecord:
    def as_int(value: Any) -> int | None:
        return value if isinstance(value, int) else None

    seconds = row.get("seconds")
    return ScanPageRecord(
        id=str(row.get("id", "")),
        item_id=str(row.get("item_id", "")),
        page_number=int(row.get("page_number") or 0),
        kind=str(row.get("kind", PAGE_KIND_SCAN)),
        status=str(row.get("status", PAGE_STATUS_PENDING)),
        attempts=int(row.get("attempts") or 0),
        prompt_tokens=as_int(row.get("prompt_tokens")),
        reasoning_tokens=as_int(row.get("reasoning_tokens")),
        completion_tokens=as_int(row.get("completion_tokens")),
        seconds=float(seconds) if isinstance(seconds, (int, float)) else None,
        error_code=row.get("error_code") or None,
        markdown_key=row.get("markdown_key") or None,
        completed_at=row.get("completed_at") or None,
    )


#: #7955: the counts a batch's own items add up to, in the owner's vocabulary.
#: ``done`` and ``reviewed`` are one 완료 to the owner, ``queued`` and ``working``
#: one 변환중; a row past the abandoned window counts as a failure here for the
#: same reason the badge does.
JOB_OUTCOME_KEYS = ("done", "working", "failed")


@dataclass(frozen=True, slots=True)
class _OutcomeRow:
    """The two fields an outcome count needs from an item row."""

    status: str
    updated_at: Any


def job_outcome_counts(items: Any) -> dict[str, int]:
    """Count a batch's items by the outcome the owner reads, not the raw state."""

    counts = {key: 0 for key in JOB_OUTCOME_KEYS}
    for item in items or ():
        status, _code = _presented_status(item.status, item.updated_at)
        if status in (JOB_STATUS_DONE, JOB_STATUS_REVIEWED):
            counts["done"] += 1
        elif status == JOB_STATUS_FAILED:
            counts["failed"] += 1
        else:
            counts["working"] += 1
    return counts


@dataclass(frozen=True, slots=True)
class ConvertJobRecord:
    id: str
    mode: str
    status: str
    item_count: int
    created_at: str
    updated_at: str
    #: #7955: a two file batch with one failure is not "실패". The list row needs
    #: the per-outcome counts to say "1개 완료 · 1개 실패"; the rolled-up status
    #: alone cannot express it. Absent (an older reader) means "not counted".
    outcomes: dict[str, int] | None = None
    first_item_name: str | None = None

    def public_dict(self) -> dict[str, Any]:
        # #7865: the #7842 timeout code stops here no longer. The job list
        # (the 작업 이력 the owner scrolls) needs the same convert_timed_out
        # explanation the item dict already carries, or a stale queued row can
        # only ever read as a plain failure. Same single rule, nothing stored.
        status, timeout_code = _presented_status(self.status, self.updated_at)
        payload = {
            "id": self.id,
            "mode": self.mode,
            "status": status,
            "error_code": timeout_code,
            "item_count": self.item_count,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }
        if self.outcomes is not None:
            payload["outcomes"] = dict(self.outcomes)
        if self.first_item_name:
            payload["first_item_name"] = self.first_item_name
        return payload


def _item_from_row(row: dict[str, Any]) -> ConvertItemRecord:
    raw_report = row.get("report_json")
    report: dict[str, Any] | None = None
    if isinstance(raw_report, str) and raw_report:
        try:
            decoded = json.loads(raw_report)
        except json.JSONDecodeError:
            decoded = None
        if isinstance(decoded, dict):
            report = decoded
    return ConvertItemRecord(
        id=str(row.get("id", "")),
        job_id=str(row.get("job_id", "")),
        name=str(row.get("name", "")),
        status=str(row.get("status", JOB_STATUS_QUEUED)),
        page_count=int(row.get("page_count") or 0),
        character_count=int(row.get("character_count") or 0),
        original_key=str(row.get("original_key", "")),
        markdown_key=row.get("markdown_key") or None,
        report=report,
        error_code=row.get("error_code") or None,
        created_at=str(row.get("created_at", "")),
        updated_at=str(row.get("updated_at", "")),
    )


def _job_from_row(row: dict[str, Any]) -> ConvertJobRecord:
    return ConvertJobRecord(
        id=str(row.get("id", "")),
        mode=str(row.get("mode", "fast")),
        status=str(row.get("status", JOB_STATUS_QUEUED)),
        item_count=int(row.get("item_count") or 0),
        created_at=str(row.get("created_at", "")),
        updated_at=str(row.get("updated_at", "")),
    )


class D1DocumentConvertStore:
    """D1-backed ledger. Every statement selects on the verified owner id."""

    def __init__(self, db: Any) -> None:
        self.trash = DocumentConvertTrash(self)
        if db is None:
            raise ValueError("D1 binding is required")
        self.db = db

    async def _first(self, sql: str, *values: Any) -> dict[str, Any] | None:
        statement = self.db.prepare(sql)
        if values:
            statement = statement.bind(*values)
        return _row_to_dict(await statement.first())

    async def _all(self, sql: str, *values: Any) -> list[dict[str, Any]]:
        statement = self.db.prepare(sql)
        if values:
            statement = statement.bind(*values)
        result = await statement.all()
        return _rows_from_result(result)

    async def _run(self, sql: str, *values: Any) -> Any:
        statement = self.db.prepare(sql)
        if values:
            statement = statement.bind(*values)
        return await statement.run()

    async def create_job(self, user_id: str, *, mode: str) -> ConvertJobRecord:
        now = _now_iso()
        record_id = _job_id()
        await self._run(
            "INSERT INTO document_convert_jobs "
            "(id, user_id, mode, status, item_count, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, 0, ?, ?)",
            record_id,
            user_id,
            mode,
            JOB_STATUS_QUEUED,
            now,
            now,
        )
        return ConvertJobRecord(
            id=record_id,
            mode=mode,
            status=JOB_STATUS_QUEUED,
            item_count=0,
            created_at=now,
            updated_at=now,
        )

    async def add_item(
        self,
        user_id: str,
        job_id: str,
        *,
        name: str,
        page_count: int = 0,
        probe: dict[str, Any] | None = None,
        put_original=None,
        discard_original=None,
    ) -> ConvertItemRecord:
        """Reserve the original key before writing bytes, then publish the item."""

        now = _now_iso()
        record_id = _item_id()
        key = original_object_key(user_id, job_id, record_id)
        visible = await self.trash.active(Target.JOB)
        pending = put_original is not None
        inserted = await self._first(
            "INSERT INTO document_convert_items "
            "(id, job_id, user_id, name, status, page_count, character_count, "
            "original_key, markdown_key, report_json, error_code, created_at, updated_at) "
            "SELECT ?, ?, ?, ?, ?, ?, 0, ?, NULL, ?, ?, ?, ? "
            "FROM document_convert_jobs WHERE id=? AND user_id=?" + visible + " RETURNING id",
            record_id,
            job_id,
            user_id,
            name[:120],
            JOB_STATUS_WORKING if pending else JOB_STATUS_QUEUED,
            max(page_count, 0),
            key,
            _encode_report(probe),
            UPLOAD_PENDING if pending else None,
            now,
            now,
            job_id,
            user_id,
        )
        if not inserted:
            raise LookupError("conversion job is no longer active")
        if put_original is not None:
            try:
                await put_original(key)
            except Exception:
                if visible:
                    await self.trash.abandon_upload(user_id, record_id)
                elif discard_original is not None:
                    await discard_original(key)
                    await self._run(
                        "DELETE FROM document_convert_items WHERE id=? AND user_id=? AND error_code=?",
                        record_id, user_id, UPLOAD_PENDING,
                    )
                raise
            published = await self._first(
                "UPDATE document_convert_items SET status=?, error_code=NULL, updated_at=? "
                "WHERE id=? AND user_id=? AND error_code=?"
                + (" AND deleted_at IS NULL" if visible else "") + " RETURNING id",
                JOB_STATUS_QUEUED, _now_iso(), record_id, user_id, UPLOAD_PENDING,
            )
            if not published:
                if discard_original is not None:
                    await discard_original(key)
                raise LookupError("conversion upload is no longer active")
        count_sql = (
            "(SELECT COUNT(*) FROM document_convert_items i WHERE i.job_id=document_convert_jobs.id "
            f"AND i.user_id=document_convert_jobs.user_id AND i.deleted_at IS NULL AND i.error_code IS NOT '{UPLOAD_PENDING}')"
            if visible else "item_count + 1"
        )
        await self._run(
            "UPDATE document_convert_jobs SET item_count = " + count_sql + ", updated_at = ? "
            "WHERE id = ? AND user_id = ?" + visible,
            now,
            job_id,
            user_id,
        )
        return ConvertItemRecord(
            id=record_id,
            job_id=job_id,
            name=name[:120],
            status=JOB_STATUS_QUEUED,
            page_count=max(page_count, 0),
            character_count=0,
            original_key=key,
            markdown_key=None,
            report=probe,
            error_code=None,
            created_at=now,
            updated_at=now,
        )

    async def get_job(self, user_id: str, job_id: str) -> ConvertJobRecord | None:
        visible = await self.trash.active(Target.JOB)
        row = await self._first(
            "SELECT id, mode, status, item_count, created_at, updated_at "
            "FROM document_convert_jobs WHERE id = ? AND user_id = ?" + visible,
            job_id,
            user_id,
        )
        return _job_from_row(row) if row is not None else None

    async def list_jobs(self, user_id: str, *, limit: int) -> list[ConvertJobRecord]:
        # A ledger the owner never filled is not history: it leaves the list once
        # its last item is gone, and get_job still serves an in-flight job by id.
        visible = await self.trash.active(Target.JOB)
        rows = await self._all(
            "SELECT id, mode, status, item_count, created_at, updated_at "
            "FROM document_convert_jobs WHERE user_id = ? AND item_count > 0 "
            + visible + " ORDER BY updated_at DESC LIMIT ?",
            user_id,
            limit,
        )
        return await self._with_outcomes(user_id, [_job_from_row(row) for row in rows])

    async def _with_outcomes(
        self, user_id: str, jobs: list[ConvertJobRecord]
    ) -> list[ConvertJobRecord]:
        """#7955: attach each listed batch's own per-outcome counts.

        One owner-scoped read for the whole page, not one per job. A batch whose
        items are gone keeps no counts, so the row falls back to its own status.
        """

        if not jobs:
            return jobs
        wanted = [job.id for job in jobs]
        marks = ", ".join("?" for _ in wanted)
        visible = await self.trash.active(Target.ITEM)
        rows = await self._all(
            "SELECT job_id, name, status, updated_at FROM document_convert_items "
            f"WHERE user_id = ? AND job_id IN ({marks})" + visible + " ORDER BY rowid",
            user_id,
            *wanted,
        )
        grouped: dict[str, list[Any]] = {}
        first_names: dict[str, str] = {}
        for row in rows:
            job_id = str(row.get("job_id", ""))
            if job_id in wanted:
                grouped.setdefault(job_id, []).append(
                    _OutcomeRow(str(row.get("status", "")), row.get("updated_at"))
                )
                if job_id not in first_names and row.get("name"):
                    first_names[job_id] = str(row["name"])
        return [
            replace(job, outcomes=job_outcome_counts(grouped[job.id]),
                    first_item_name=first_names.get(job.id))
            if job.id in grouped
            else job
            for job in jobs
        ]

    async def get_item(self, user_id: str, item_id: str) -> ConvertItemRecord | None:
        visible = await self.trash.active(Target.ITEM)
        row = await self._first(
            "SELECT id, job_id, user_id, name, status, page_count, character_count, "
            "original_key, markdown_key, report_json, error_code, created_at, updated_at "
            "FROM document_convert_items WHERE id = ? AND user_id = ?" + visible,
            item_id,
            user_id,
        )
        return _item_from_row(row) if row is not None else None

    async def list_items(self, user_id: str, job_id: str) -> list[ConvertItemRecord]:
        visible = await self.trash.active(Target.ITEM)
        rows = await self._all(
            "SELECT id, job_id, user_id, name, status, page_count, character_count, "
            "original_key, markdown_key, report_json, error_code, created_at, updated_at "
            "FROM document_convert_items WHERE job_id = ? AND user_id = ?" + visible + " ORDER BY rowid",
            job_id,
            user_id,
        )
        return [_item_from_row(row) for row in rows]

    async def set_item_status(
        self, user_id: str, item_id: str, status: str
    ) -> ConvertItemRecord | None:
        if status not in _DOCUMENT_STATUSES:
            raise ValueError("변환 상태 값이 올바르지 않습니다.")
        await self._run(
            "UPDATE document_convert_items SET status = ?, updated_at = ? "
            "WHERE id = ? AND user_id = ?",
            status,
            _now_iso(),
            item_id,
            user_id,
        )
        return await self.get_item(user_id, item_id)

    async def claim_item_run(
        self, user_id: str, observed: ConvertItemRecord
    ) -> ConvertItemRecord | None:
        """Move one item to ``working`` for exactly one caller (#7543 S09).

        ``observed`` is the row the caller read before deciding the item may
        start. The update matches only while the row is still that exact row —
        same status, same ``updated_at``, no result yet — so when two run
        requests for one item reach the database, on one worker process or two,
        the first changes the row and the second matches nothing. The winner
        gets the working record back; everyone else gets ``None`` and must not
        start a conversion. Deciding *whether* the observed row may start
        (queued, failed, or a working row past the restart deadline) stays with
        the caller. The timestamp written is always later than the observed
        one (``_claim_timestamp``), so the claimed row is never mistaken for
        the row it replaced.
        """

        visible = await self.trash.active(Target.ITEM)
        row = await self._first(
            "UPDATE document_convert_items SET status = ?, updated_at = ?, "
            "markdown_key = NULL, report_json = NULL, error_code = NULL, "
            "character_count = 0 "
            "WHERE id = ? AND user_id = ? AND (markdown_key IS NULL OR status = ?) "
            "AND status = ? AND updated_at = ?" + visible + " "
            "RETURNING id, job_id, user_id, name, status, page_count, character_count, "
            "original_key, markdown_key, report_json, error_code, created_at, updated_at",
            JOB_STATUS_WORKING,
            _claim_timestamp(observed.updated_at),
            observed.id,
            user_id,
            JOB_STATUS_FAILED,
            observed.status,
            observed.updated_at,
        )
        return _item_from_row(row) if row is not None else None

    async def release_item_run(
        self, user_id: str, claimed: ConvertItemRecord, observed: ConvertItemRecord
    ) -> bool:
        """Undo a claim whose run was refused before it started.

        Puts back the status, timestamp and result pointer the claim replaced,
        and only while the row is still exactly that claim, so a run somebody
        else has started since is never touched. ``False`` when nothing was put
        back.
        """

        row = await self._first(
            "UPDATE document_convert_items SET status = ?, updated_at = ?, "
            "markdown_key = ?, report_json = ?, error_code = ?, character_count = ? "
            "WHERE id = ? AND user_id = ? AND markdown_key IS NULL "
            "AND status = ? AND updated_at = ? RETURNING id",
            observed.status,
            observed.updated_at,
            observed.markdown_key,
            _encode_report(observed.report),
            observed.error_code,
            observed.character_count,
            claimed.id,
            user_id,
            JOB_STATUS_WORKING,
            claimed.updated_at,
        )
        return row is not None

    async def complete_item(
        self,
        user_id: str,
        item_id: str,
        *,
        status: str,
        page_count: int,
        character_count: int,
        markdown_key: str | None,
        report: dict[str, Any] | None,
        error_code: str | None,
    ) -> ConvertItemRecord | None:
        if status not in _DOCUMENT_STATUSES:
            raise ValueError("변환 상태 값이 올바르지 않습니다.")
        encoded = _encode_report(report)
        visible = await self.trash.active(Target.ITEM)
        row = await self._first(
            "UPDATE document_convert_items SET status = ?, page_count = ?, "
            "character_count = ?, markdown_key = ?, report_json = ?, error_code = ?, "
            "updated_at = ? WHERE id = ? AND user_id = ?" + visible + " "
            "RETURNING id, job_id, user_id, name, status, page_count, character_count, "
            "original_key, markdown_key, report_json, error_code, created_at, updated_at",
            status,
            max(page_count, 0),
            max(character_count, 0),
            markdown_key,
            encoded,
            error_code,
            _now_iso(),
            item_id,
            user_id,
        )
        return _item_from_row(row) if row is not None else None

    # -- scan page sub-work (#5568 S3) ----------------------------------
    #
    # One row per page, scoped to the verified owner at every statement. The
    # page text lives in R2; this table holds the state, counters and pointer
    # only, so no document content enters D1.

    async def ensure_scan_pages(
        self, user_id: str, item_id: str, pages: list[tuple[int, str]]
    ) -> None:
        """Create the page rows once; an existing row is never reset here."""

        now = _now_iso()
        for page_number, kind in pages:
            if kind not in PAGE_KINDS:
                raise ValueError("쪽 종류 값이 올바르지 않습니다.")
            if isinstance(page_number, bool) or not isinstance(page_number, int) or page_number < 1:
                raise ValueError("쪽 번호가 올바르지 않습니다.")
            await self._run(
                "INSERT OR IGNORE INTO document_convert_scan_pages "
                "(id, item_id, user_id, page_number, kind, status, attempts, "
                "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?)",
                uuid.uuid4().hex,
                item_id,
                user_id,
                page_number,
                kind,
                PAGE_STATUS_PENDING,
                now,
                now,
            )

    async def list_scan_pages(
        self, user_id: str, item_id: str
    ) -> list[ScanPageRecord]:
        rows = await self._all(
            "SELECT id, item_id, page_number, kind, status, attempts, "
            "prompt_tokens, reasoning_tokens, completion_tokens, seconds, "
            "error_code, markdown_key, completed_at "
            "FROM document_convert_scan_pages "
            "WHERE user_id = ? AND item_id = ? ORDER BY page_number",
            user_id,
            item_id,
        )
        return [_scan_page_from_row(row) for row in rows]

    async def get_scan_page(
        self, user_id: str, item_id: str, page_number: int
    ) -> ScanPageRecord | None:
        row = await self._first(
            "SELECT id, item_id, page_number, kind, status, attempts, "
            "prompt_tokens, reasoning_tokens, completion_tokens, seconds, "
            "error_code, markdown_key, completed_at "
            "FROM document_convert_scan_pages "
            "WHERE user_id = ? AND item_id = ? AND page_number = ?",
            user_id,
            item_id,
            page_number,
        )
        return _scan_page_from_row(row) if row is not None else None

    async def reset_working_scan_pages(self, user_id: str, item_id: str) -> None:
        """A claim from a process that is gone goes back to ``pending``.

        The attempt counter stays: a page that was being read when the host
        stopped has already spent that attempt, and the next run must be able
        to see how many times it was tried.
        """

        await self._run(
            "UPDATE document_convert_scan_pages SET status = ?, updated_at = ? "
            "WHERE user_id = ? AND item_id = ? AND status = ?",
            PAGE_STATUS_PENDING,
            _now_iso(),
            user_id,
            item_id,
            PAGE_STATUS_WORKING,
        )

    async def claim_scan_page(
        self, user_id: str, item_id: str, page_number: int
    ) -> ScanPageRecord | None:
        """Claim one pending page. A second claimant matches nothing."""

        row = await self._first(
            "UPDATE document_convert_scan_pages "
            "SET status = ?, attempts = attempts + 1, updated_at = ? "
            "WHERE user_id = ? AND item_id = ? AND page_number = ? AND status = ? "
            "RETURNING id, item_id, page_number, kind, status, attempts, "
            "prompt_tokens, reasoning_tokens, completion_tokens, seconds, "
            "error_code, markdown_key, completed_at",
            PAGE_STATUS_WORKING,
            _now_iso(),
            user_id,
            item_id,
            page_number,
            PAGE_STATUS_PENDING,
        )
        return _scan_page_from_row(row) if row is not None else None

    async def complete_scan_page(
        self,
        user_id: str,
        item_id: str,
        page_number: int,
        *,
        status: str,
        attempts: int,
        prompt_tokens: int | None = None,
        reasoning_tokens: int | None = None,
        completion_tokens: int | None = None,
        seconds: float | None = None,
        error_code: str | None = None,
        markdown_key: str | None = None,
    ) -> ScanPageRecord | None:
        if status not in PAGE_STATUS_READ and status != PAGE_STATUS_FAILED:
            raise ValueError("쪽 상태 값이 올바르지 않습니다.")
        now = _now_iso()
        await self._run(
            "UPDATE document_convert_scan_pages SET status = ?, attempts = ?, "
            "prompt_tokens = ?, reasoning_tokens = ?, completion_tokens = ?, "
            "seconds = ?, error_code = ?, markdown_key = ?, completed_at = ?, "
            "updated_at = ? WHERE user_id = ? AND item_id = ? AND page_number = ?",
            status,
            max(attempts, 0),
            prompt_tokens,
            reasoning_tokens,
            completion_tokens,
            seconds,
            error_code,
            markdown_key,
            now,
            now,
            user_id,
            item_id,
            page_number,
        )
        return await self.get_scan_page(user_id, item_id, page_number)

    async def count_scan_pages_since(self, user_id: str, since_iso: str) -> int:
        """Pages that finished today for this owner, across every document."""

        row = await self._first(
            "SELECT COUNT(*) AS page_total FROM document_convert_scan_pages "
            "WHERE user_id = ? AND kind = ? AND status IN (?, ?, ?) "
            "AND completed_at >= ?",
            user_id,
            PAGE_KIND_SCAN,
            PAGE_STATUS_OK,
            PAGE_STATUS_PARTIAL_LENGTH,
            PAGE_STATUS_FAILED,
            since_iso,
        )
        total = row.get("page_total") if row is not None else 0
        return total if isinstance(total, int) else 0

    async def delete_scan_pages(self, user_id: str, item_id: str) -> None:
        await self._run(
            "DELETE FROM document_convert_scan_pages WHERE user_id = ? AND item_id = ?",
            user_id,
            item_id,
        )

    async def delete_item(self, user_id: str, item_id: str) -> bool:
        before = await self.get_item(user_id, item_id)
        if before is None:
            return False
        await self.delete_scan_pages(user_id, item_id)
        await self._run(
            "DELETE FROM document_convert_items WHERE id = ? AND user_id = ?",
            item_id,
            user_id,
        )
        await self._run(
            "UPDATE document_convert_jobs SET item_count = "
            "MAX(item_count - 1, 0), updated_at = ? WHERE id = ? AND user_id = ?",
            _now_iso(),
            before.job_id,
            user_id,
        )
        return True

    async def delete_job(
        self, user_id: str, job_id: str
    ) -> list[ConvertItemRecord] | None:
        """Remove one whole bundle and answer the objects it held.

        Every statement is scoped to the verified owner, so another owner's
        ledger id matches nothing and ``None`` is returned. Rows go first: the
        caller deletes the bytes after, and a row that named a removed object
        is already gone by then — the order ``delete_item`` already uses.
        """

        job = await self.get_job(user_id, job_id)
        if job is None:
            return None
        items = await self.list_items(user_id, job_id)
        for item in items:
            await self.delete_scan_pages(user_id, item.id)
            await self._run(
                "DELETE FROM document_convert_items WHERE id = ? AND user_id = ?",
                item.id,
                user_id,
            )
        await self._run(
            "DELETE FROM document_convert_jobs WHERE id = ? AND user_id = ?",
            job_id,
            user_id,
        )
        return items

    async def refresh_job(self, user_id: str, job_id: str) -> ConvertJobRecord | None:
        """Roll the item states up into the job state the owner sees."""

        items = await self.list_items(user_id, job_id)
        if not items:
            status = JOB_STATUS_QUEUED
        elif any(item.status == JOB_STATUS_FAILED for item in items) and not any(
            item.status == JOB_STATUS_DONE for item in items
        ):
            status = JOB_STATUS_FAILED
        elif all(item.status == JOB_STATUS_DONE for item in items):
            status = JOB_STATUS_DONE
        elif any(item.status == JOB_STATUS_REVIEWED for item in items):
            status = JOB_STATUS_REVIEWED
        elif any(item.status == JOB_STATUS_WORKING for item in items):
            status = JOB_STATUS_WORKING
        else:
            status = JOB_STATUS_QUEUED
        visible = await self.trash.active(Target.JOB)
        await self._run(
            "UPDATE document_convert_jobs SET status = ?, updated_at = ? "
            "WHERE id = ? AND user_id = ?" + visible,
            status,
            _now_iso(),
            job_id,
            user_id,
        )
        return await self.get_job(user_id, job_id)

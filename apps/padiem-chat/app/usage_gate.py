from __future__ import annotations

import hashlib
import ipaddress
import logging
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping, Protocol

from .config import Settings
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

#: Bucket key for PDF→Markdown conversion takes. Kept apart from the chat
#: minute/day/global buckets so a conversion never consumes chat capacity.
CONVERSION_BUCKET_TYPE = "conversion_day"
#: Bucket key for BookAI AI-question takes (#6821). Separate from conversion
#: and chat buckets.
BOOKAI_ASK_BUCKET_TYPE = "bookai_ask_day"
_CONVERSION_GRADE_KEYS = ("free", "plus", "pro", "max", "admin")


@dataclass(frozen=True, slots=True)
class UsageDecision:
    allowed: bool
    code: str | None = None
    status_code: int = 200
    user_message: str | None = None
    subject_type: str | None = None
    bucket_type: str | None = None
    count: int | None = None
    limit: int | None = None
    retry_after_seconds: int | None = None
    receipt: tuple[str, str, str, str, str] | None = field(default=None, repr=False, compare=False)


class UsageCounterStore(Protocol):
    async def consume(
        self,
        *,
        subject_type: str,
        subject_key: str,
        minute_bucket: str,
        day_bucket: str,
        burst_limit: int,
        daily_limit: int,
        global_daily_limit: int,
        updated_at: str,
        unlimited: bool = False,
    ) -> UsageDecision: ...

    async def consume_conversion(
        self,
        *,
        subject_type: str,
        subject_key: str,
        day_bucket: str,
        limit: int,
        updated_at: str,
        unlimited: bool = False,
        bucket_type: str = CONVERSION_BUCKET_TYPE,
        limit_code: str = "conversion_quota_exhausted",
    ) -> UsageDecision: ...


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


def _limit_decision(
    code: str,
    *,
    subject_type: str,
    bucket_type: str,
    limit: int,
    retry_after_seconds: int | None,
) -> UsageDecision:
    messages = {
        "rate_limited": "요청이 잠시 많습니다. 잠시 후 다시 시도해 주세요.",
        "quota_exhausted": "오늘 사용할 수 있는 AI 요청 한도에 도달했습니다.",
        "service_limit_reached": "오늘의 서비스 사용 한도에 도달했습니다. 다음에 다시 이용해 주세요.",
        "conversion_quota_exhausted": "오늘 변환 한도를 다 썼어요. 내일 다시 이용해 주세요.",
        "bookai_ask_limit_reached": "오늘 AI 질문을 다 썼어요",
    }
    return UsageDecision(
        allowed=False,
        code=code,
        status_code=429,
        user_message=messages[code],
        subject_type=subject_type,
        bucket_type=bucket_type,
        limit=limit,
        retry_after_seconds=retry_after_seconds,
    )


def _batch_rows(result: Any) -> list[Any]:
    if result is None:
        return []
    if isinstance(result, dict):
        rows = result.get("results")
    else:
        rows = getattr(result, "results", None)
    if not rows:
        return []
    return list(rows)


def _batch_count(result: Any) -> int | None:
    """Mirror the single-take semantics: None means the take was not granted."""
    rows = _batch_rows(result)
    if not rows:
        return None
    row = _row_to_dict(rows[0])
    if row is None:
        return None
    try:
        return int(row.get("request_count"))
    except (TypeError, ValueError):
        return None


class D1UsageCounterStore:
    """Cloudflare D1-backed bounded counters using prepared statements only.

    All three bucket takes execute as one atomic env.DB.batch() round trip. The
    minute take keeps the guarded INSERT/UPDATE semantics; the day and global takes
    chain through the SQLite changes() guard (proven in the #2543 V2 local D1
    runtime experiments), so a denied earlier take turns later takes into no-ops
    inside the same batch. A granted take is identified by a RETURNING row.

    A rejected request is compensated by decrementing any earlier bucket increments
    from the same authorization attempt. If compensation itself fails, the result is
    conservative over-counting; provider execution still remains fail-closed.
    Cleanup stays outside the batch as a separate best-effort round trip.
    """

    def __init__(self, db: Any):
        if db is None:
            raise ValueError("D1 binding is required")
        self.db = db

    async def _refund(
        self,
        *,
        subject_type: str,
        subject_key: str,
        bucket_type: str,
        bucket_start: str,
        updated_at: str,
    ) -> None:
        statement = self.db.prepare(
            "UPDATE live_usage_buckets SET request_count=request_count - 1, updated_at=? "
            "WHERE subject_type=? AND subject_key=? AND bucket_type=? AND bucket_start=? AND request_count > 0"
        ).bind(updated_at, subject_type, subject_key, bucket_type, bucket_start)
        await statement.run()

    async def _cleanup(self, cutoff: str) -> None:
        statement = self.db.prepare("DELETE FROM live_usage_buckets WHERE updated_at < ?").bind(cutoff)
        await statement.run()

    async def consume_conversion(
        self,
        *,
        subject_type: str,
        subject_key: str,
        day_bucket: str,
        limit: int,
        updated_at: str,
        unlimited: bool = False,
        bucket_type: str = CONVERSION_BUCKET_TYPE,
        limit_code: str = "conversion_quota_exhausted",
    ) -> UsageDecision:
        """Atomic single take on one bounded daily bucket; chat buckets untouched."""
        if bucket_type == BOOKAI_ASK_BUCKET_TYPE:
            return await self._consume_bookai_ask(
                subject_type=subject_type, subject_key=subject_key, day_bucket=day_bucket,
                limit=limit, updated_at=updated_at, unlimited=unlimited, limit_code=limit_code)
        take = self._take_statement(
            subject_type=subject_type,
            subject_key=subject_key,
            bucket_type=bucket_type,
            bucket_start=day_bucket,
            limit=limit,
            updated_at=updated_at,
            unlimited=unlimited,
        )
        results = await self.db.batch([take])
        count = _batch_count(results[0]) if len(results) > 0 else None
        if count is None:
            return _limit_decision(
                limit_code,
                subject_type=subject_type,
                bucket_type=bucket_type,
                limit=limit,
                retry_after_seconds=None,
            )
        try:
            parsed = datetime.fromisoformat(updated_at.replace("Z", "+00:00"))
            cutoff = (parsed - timedelta(days=8)).isoformat(timespec="seconds").replace("+00:00", "Z")
            await self._cleanup(cutoff)
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="usage_gate", stage="consume_conversion", exc=exc)
        return UsageDecision(
            allowed=True,
            subject_type=subject_type,
            bucket_type=bucket_type,
            count=count,
            limit=limit,
        )

    async def _consume_bookai_ask(
        self, *, subject_type: str, subject_key: str, day_bucket: str,
        limit: int, updated_at: str, unlimited: bool, limit_code: str,
    ) -> UsageDecision:
        """Atomic daily take for #6821 on the dedicated bookai_ask_daily table."""
        if unlimited:
            statement = self.db.prepare(
                "INSERT INTO bookai_ask_daily "
                "(subject_type, subject_key, day, request_count, updated_at) "
                "VALUES (?, ?, ?, 1, ?) "
                "ON CONFLICT(subject_type, subject_key, day) DO UPDATE SET "
                "request_count=bookai_ask_daily.request_count + 1, updated_at=excluded.updated_at "
                "RETURNING request_count"
            ).bind(subject_type, subject_key, day_bucket, updated_at)
        else:
            statement = self.db.prepare(
                "INSERT INTO bookai_ask_daily "
                "(subject_type, subject_key, day, request_count, updated_at) "
                "VALUES (?, ?, ?, 1, ?) "
                "ON CONFLICT(subject_type, subject_key, day) DO UPDATE SET "
                "request_count=bookai_ask_daily.request_count + 1, updated_at=excluded.updated_at "
                "WHERE bookai_ask_daily.request_count < ? "
                "RETURNING request_count"
            ).bind(subject_type, subject_key, day_bucket, updated_at, limit)
        try:
            results = await self.db.batch([statement])
        except Exception as exc:
            log_swallowed_failure(_LOG, event="usage_gate", stage="consume_bookai_ask", exc=exc)
            return UsageDecision(
                allowed=False, code="usage_gate_unavailable", status_code=503,
                subject_type=subject_type, bucket_type=BOOKAI_ASK_BUCKET_TYPE)
        count = _batch_count(results[0]) if len(results) > 0 else None
        if count is None:
            return _limit_decision(
                limit_code, subject_type=subject_type,
                bucket_type=BOOKAI_ASK_BUCKET_TYPE, limit=limit, retry_after_seconds=None)
        try:
            parsed = datetime.fromisoformat(updated_at.replace("Z", "+00:00"))
            cutoff = (parsed - timedelta(days=8)).isoformat(timespec="seconds").replace("+00:00", "Z")
            await self.db.prepare("DELETE FROM bookai_ask_daily WHERE updated_at < ?").bind(cutoff).run()
        except Exception as exc:
            log_swallowed_failure(_LOG, event="usage_gate", stage="bookai_ask_cleanup", exc=exc)
        return UsageDecision(
            allowed=True, subject_type=subject_type, bucket_type=BOOKAI_ASK_BUCKET_TYPE,
            count=count, limit=limit)

    def _take_statement(
        self,
        *,
        subject_type: str,
        subject_key: str,
        bucket_type: str,
        bucket_start: str,
        limit: int,
        updated_at: str,
        unlimited: bool = False,
    ) -> Any:
        if unlimited:
            # Exempt recording take: the bucket is still counted, the count
            # guard is the only part dropped.
            return self.db.prepare(
                "INSERT INTO live_usage_buckets "
                "(subject_type, subject_key, bucket_type, bucket_start, request_count, updated_at) "
                "VALUES (?, ?, ?, ?, 1, ?) "
                "ON CONFLICT(subject_type, subject_key, bucket_type, bucket_start) DO UPDATE SET "
                "request_count=live_usage_buckets.request_count + 1, updated_at=excluded.updated_at "
                "RETURNING request_count"
            ).bind(subject_type, subject_key, bucket_type, bucket_start, updated_at)
        return self.db.prepare(
            "INSERT INTO live_usage_buckets "
            "(subject_type, subject_key, bucket_type, bucket_start, request_count, updated_at) "
            "VALUES (?, ?, ?, ?, 1, ?) "
            "ON CONFLICT(subject_type, subject_key, bucket_type, bucket_start) DO UPDATE SET "
            "request_count=live_usage_buckets.request_count + 1, updated_at=excluded.updated_at "
            "WHERE live_usage_buckets.request_count < ? "
            "RETURNING request_count"
        ).bind(subject_type, subject_key, bucket_type, bucket_start, updated_at, limit)

    def _chained_take_statement(
        self,
        *,
        subject_type: str,
        subject_key: str,
        bucket_type: str,
        bucket_start: str,
        limit: int,
        updated_at: str,
        unlimited: bool = False,
    ) -> Any:
        # Guarded by (SELECT changes()) > 0 on both the INSERT-SELECT branch and the
        # DO UPDATE WHERE clause: after a denied/no-op previous take inside the same
        # batch this statement changes nothing and returns no row.
        if unlimited:
            return self.db.prepare(
                "INSERT INTO live_usage_buckets "
                "(subject_type, subject_key, bucket_type, bucket_start, request_count, updated_at) "
                "SELECT ?, ?, ?, ?, 1, ? "
                "WHERE (SELECT changes()) > 0 "
                "ON CONFLICT(subject_type, subject_key, bucket_type, bucket_start) DO UPDATE SET "
                "request_count=live_usage_buckets.request_count + 1, updated_at=excluded.updated_at "
                "WHERE (SELECT changes()) > 0 "
                "RETURNING request_count"
            ).bind(subject_type, subject_key, bucket_type, bucket_start, updated_at)
        return self.db.prepare(
            "INSERT INTO live_usage_buckets "
            "(subject_type, subject_key, bucket_type, bucket_start, request_count, updated_at) "
            "SELECT ?, ?, ?, ?, 1, ? "
            "WHERE (SELECT changes()) > 0 "
            "ON CONFLICT(subject_type, subject_key, bucket_type, bucket_start) DO UPDATE SET "
            "request_count=live_usage_buckets.request_count + 1, updated_at=excluded.updated_at "
            "WHERE live_usage_buckets.request_count < ? AND (SELECT changes()) > 0 "
            "RETURNING request_count"
        ).bind(subject_type, subject_key, bucket_type, bucket_start, updated_at, limit)

    async def consume(
        self,
        *,
        subject_type: str,
        subject_key: str,
        minute_bucket: str,
        day_bucket: str,
        burst_limit: int,
        daily_limit: int,
        global_daily_limit: int,
        updated_at: str,
        unlimited: bool = False,
    ) -> UsageDecision:
        acquired: list[tuple[str, str, str, str]] = []

        async def refund_acquired() -> None:
            for stype, skey, btype, bstart in reversed(acquired):
                try:
                    await self._refund(
                        subject_type=stype,
                        subject_key=skey,
                        bucket_type=btype,
                        bucket_start=bstart,
                        updated_at=updated_at,
                    )
                except Exception as exc:
                    # Conservative over-counting is safer than allowing provider execution.
                    log_swallowed_failure(_LOG, event="usage_gate", stage="refund_acquired", exc=exc)

        minute_stmt = self._take_statement(
            subject_type=subject_type,
            subject_key=subject_key,
            bucket_type="minute",
            bucket_start=minute_bucket,
            limit=burst_limit,
            updated_at=updated_at,
            unlimited=unlimited,
        )
        day_stmt = self._chained_take_statement(
            subject_type=subject_type,
            subject_key=subject_key,
            bucket_type="day",
            bucket_start=day_bucket,
            limit=daily_limit,
            updated_at=updated_at,
            unlimited=unlimited,
        )
        global_stmt = self._chained_take_statement(
            subject_type="global",
            subject_key="global",
            bucket_type="global_day",
            bucket_start=day_bucket,
            limit=global_daily_limit,
            updated_at=updated_at,
            unlimited=unlimited,
        )
        results = await self.db.batch([minute_stmt, day_stmt, global_stmt])

        minute_count = _batch_count(results[0]) if len(results) > 0 else None
        if minute_count is not None:
            acquired.append((subject_type, subject_key, "minute", minute_bucket))
        daily_count = _batch_count(results[1]) if len(results) > 1 else None
        if daily_count is not None:
            acquired.append((subject_type, subject_key, "day", day_bucket))
        global_count = _batch_count(results[2]) if len(results) > 2 else None
        if global_count is not None:
            acquired.append(("global", "global", "global_day", day_bucket))

        if minute_count is None:
            return _limit_decision(
                "rate_limited",
                subject_type=subject_type,
                bucket_type="minute",
                limit=burst_limit,
                retry_after_seconds=60,
            )

        if daily_count is None:
            await refund_acquired()
            return _limit_decision(
                "quota_exhausted",
                subject_type=subject_type,
                bucket_type="day",
                limit=daily_limit,
                retry_after_seconds=None,
            )

        if global_count is None:
            await refund_acquired()
            return _limit_decision(
                "service_limit_reached",
                subject_type=subject_type,
                bucket_type="global_day",
                limit=global_daily_limit,
                retry_after_seconds=None,
            )

        try:
            parsed = datetime.fromisoformat(updated_at.replace("Z", "+00:00"))
            cutoff = (parsed - timedelta(days=8)).isoformat(timespec="seconds").replace("+00:00", "Z")
            await self._cleanup(cutoff)
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="usage_gate", stage="consume", exc=exc)

        return UsageDecision(
            allowed=True,
            subject_type=subject_type,
            bucket_type="day",
            count=daily_count,
            limit=daily_limit,
        )


class InMemoryUsageCounterStore:
    """Deterministic network-free test store with the same policy semantics."""

    def __init__(self):
        self.counts: dict[tuple[str, str, str, str], int] = {}
        self.consume_calls = 0

    async def consume(
        self,
        *,
        subject_type: str,
        subject_key: str,
        minute_bucket: str,
        day_bucket: str,
        burst_limit: int,
        daily_limit: int,
        global_daily_limit: int,
        updated_at: str,
        unlimited: bool = False,
    ) -> UsageDecision:
        self.consume_calls += 1
        keys = [
            ((subject_type, subject_key, "minute", minute_bucket), burst_limit, "rate_limited", 60),
            ((subject_type, subject_key, "day", day_bucket), daily_limit, "quota_exhausted", None),
            (("global", "global", "global_day", day_bucket), global_daily_limit, "service_limit_reached", None),
        ]
        acquired: list[tuple[str, str, str, str]] = []
        for key, limit, code, retry_after in keys:
            current = self.counts.get(key, 0)
            if not unlimited and current >= limit:
                for acquired_key in acquired:
                    self.counts[acquired_key] = max(0, self.counts.get(acquired_key, 0) - 1)
                return _limit_decision(
                    code,
                    subject_type=subject_type,
                    bucket_type=key[2],
                    limit=limit,
                    retry_after_seconds=retry_after,
                )
            self.counts[key] = current + 1
            acquired.append(key)
        return UsageDecision(
            allowed=True,
            subject_type=subject_type,
            bucket_type="day",
            count=self.counts[(subject_type, subject_key, "day", day_bucket)],
            limit=daily_limit,
        )

    async def consume_conversion(
        self,
        *,
        subject_type: str,
        subject_key: str,
        day_bucket: str,
        limit: int,
        updated_at: str,
        unlimited: bool = False,
        bucket_type: str = CONVERSION_BUCKET_TYPE,
        limit_code: str = "conversion_quota_exhausted",
    ) -> UsageDecision:
        self.consume_calls += 1
        key = (subject_type, subject_key, bucket_type, day_bucket)
        current = self.counts.get(key, 0)
        if not unlimited and current >= limit:
            return _limit_decision(
                limit_code,
                subject_type=subject_type,
                bucket_type=bucket_type,
                limit=limit,
                retry_after_seconds=None,
            )
        self.counts[key] = current + 1
        return UsageDecision(
            allowed=True,
            subject_type=subject_type,
            bucket_type=bucket_type,
            count=self.counts[key],
            limit=limit,
        )

    async def _refund(
        self,
        *,
        subject_type: str,
        subject_key: str,
        bucket_type: str,
        bucket_start: str,
        updated_at: str,
    ) -> None:
        del updated_at
        key = (subject_type, subject_key, bucket_type, bucket_start)
        self.counts[key] = max(0, self.counts.get(key, 0) - 1)


class UsageGate:
    def __init__(
        self,
        settings: Settings,
        store: UsageCounterStore | None,
        *,
        clock: Callable[[], datetime] | None = None,
        exempt_check: Callable[[str], Any] | None = None,
    ):
        self.settings = settings
        self.store = store
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._exempt_check = exempt_check

    async def _is_exempt(self, user_id: str | None) -> bool:
        if not user_id or self._exempt_check is None:
            return False
        try:
            return bool(await self._exempt_check(user_id))
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="usage_gate", stage="is_exempt", exc=exc)
            return False

    @property
    def quota_store_bound(self) -> bool:
        return self.store is not None

    @property
    def ready(self) -> bool:
        return self.store is not None and bool(self.settings.quota_salt)

    def _anonymous_subject(self, raw_ip: str | None) -> str | None:
        if not self.settings.quota_salt or not raw_ip:
            return None
        try:
            normalized = ipaddress.ip_address(raw_ip.strip()).compressed
        except ValueError:
            return None
        digest = hashlib.sha256(
            self.settings.quota_salt.encode("utf-8") + b"\x00" + normalized.encode("ascii")
        ).hexdigest()
        return "anon_" + digest

    async def authorize(self, *, raw_ip: str | None, user_id: str | None) -> UsageDecision:
        # Mock execution makes zero B14/provider calls and must consume zero quota.
        if self.settings.runtime_mode != "b14":
            return UsageDecision(allowed=True, subject_type="mock")

        if self.store is None or not self.settings.quota_salt:
            return UsageDecision(
                allowed=False,
                code="live_abuse_gate_unavailable",
                status_code=503,
                user_message="현재 AI 연결을 안전하게 사용할 준비가 되지 않았습니다.",
            )

        if user_id is not None:
            subject_type = "user"
            subject_key = user_id
            burst_limit = self.settings.user_burst_limit
            daily_limit = self.settings.user_daily_limit
        else:
            subject_type = "anonymous"
            subject_key = self._anonymous_subject(raw_ip)
            if subject_key is None:
                return UsageDecision(
                    allowed=False,
                    code="live_identity_unavailable",
                    status_code=503,
                    user_message="현재 익명 AI 사용을 안전하게 확인할 수 없습니다.",
                    subject_type="anonymous",
                )
            burst_limit = self.settings.anonymous_burst_limit
            daily_limit = self.settings.anonymous_daily_limit

        now = self._clock().astimezone(timezone.utc).replace(microsecond=0)
        minute_bucket = now.replace(second=0).isoformat().replace("+00:00", "Z")
        day_bucket = now.replace(hour=0, minute=0, second=0).isoformat().replace("+00:00", "Z")
        updated_at = now.isoformat().replace("+00:00", "Z")

        try:
            return await self.store.consume(
                subject_type=subject_type,
                subject_key=subject_key,
                minute_bucket=minute_bucket,
                day_bucket=day_bucket,
                burst_limit=burst_limit,
                daily_limit=daily_limit,
                global_daily_limit=self.settings.global_daily_limit,
                updated_at=updated_at,
                unlimited=await self._is_exempt(user_id),
            )
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="usage_gate", stage="authorize_abuse_gate", exc=exc)
            return UsageDecision(
                allowed=False,
                code="live_abuse_gate_unavailable",
                status_code=503,
                user_message="현재 AI 사용 한도를 확인할 수 없습니다.",
                subject_type=subject_type,
            )

    def _conversion_limit(self, grade: str) -> int:
        values = getattr(self.settings, "conversion_daily_limits", None)
        if isinstance(values, Mapping):
            limit = values.get(grade)
            if limit is None:
                limit = values.get("free")
            if isinstance(limit, int) and not isinstance(limit, bool) and limit >= 0:
                return limit
        return 0

    def _conversion_unavailable(self) -> UsageDecision:
        return UsageDecision(
            allowed=False,
            code="live_abuse_gate_unavailable",
            status_code=503,
            user_message="현재 사용 한도를 확인할 수 없습니다.",
            subject_type="user",
            bucket_type=CONVERSION_BUCKET_TYPE,
        )

    async def authorize_conversion(
        self,
        *,
        user_id: str,
        grade: str,
        day_bucket: str | None = None,
    ) -> UsageDecision:
        # Conversion takes never touch the chat minute/day/global buckets.
        normalized_grade = str(grade or "").strip().lower()
        if normalized_grade not in _CONVERSION_GRADE_KEYS:
            normalized_grade = "free"
        if self.settings.runtime_mode != "b14":
            return UsageDecision(
                allowed=True,
                subject_type="mock",
                bucket_type=CONVERSION_BUCKET_TYPE,
            )
        if self.store is None or not self.settings.quota_salt:
            return self._conversion_unavailable()
        if not isinstance(user_id, str) or not user_id:
            return self._conversion_unavailable()
        now = self._clock().astimezone(timezone.utc).replace(microsecond=0)
        if day_bucket is None:
            day_bucket = now.replace(hour=0, minute=0, second=0).isoformat().replace("+00:00", "Z")
        updated_at = now.isoformat().replace("+00:00", "Z")
        limit = self._conversion_limit(normalized_grade)
        try:
            decision = await self.store.consume_conversion(
                subject_type="user",
                subject_key=user_id,
                day_bucket=day_bucket,
                limit=limit,
                updated_at=updated_at,
                unlimited=await self._is_exempt(user_id),
            )
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="usage_gate", stage="authorize_conversion", exc=exc)
            return self._conversion_unavailable()
        if decision.allowed and decision.count is not None:
            return replace(decision, receipt=(
                decision.subject_type or "user", user_id, CONVERSION_BUCKET_TYPE,
                day_bucket, updated_at,
            ))
        return decision

    async def refund_conversion(self, decision: UsageDecision) -> bool:
        receipt = getattr(decision, "receipt", None)
        refund = getattr(self.store, "_refund", None)
        if receipt is None or not callable(refund):
            return False
        subject_type, subject_key, bucket_type, bucket_start, updated_at = receipt
        await refund(
            subject_type=subject_type,
            subject_key=subject_key,
            bucket_type=bucket_type,
            bucket_start=bucket_start,
            updated_at=updated_at,
        )
        return True

    async def authorize_bookai_ask(
        self,
        *,
        subject_type: str,
        subject_key: str,
        limit: int,
        unlimited: bool = False,
        day_bucket: str | None = None,
    ) -> UsageDecision:
        """Take one daily BookAI ask slot from its own bucket (#6821).

        ``limit`` is the Chat grade table value for this account. ``unlimited``
        keeps recording the take without a cap (AI customer, beta, admin).
        """
        if self.settings.runtime_mode != "b14":
            return UsageDecision(allowed=True, subject_type=subject_type,
                                 bucket_type=BOOKAI_ASK_BUCKET_TYPE)
        if self.store is None:
            return UsageDecision(
                allowed=False, code="usage_gate_unavailable", status_code=503,
                user_message="현재 사용 한도를 확인할 수 없습니다.",
                subject_type=subject_type, bucket_type=BOOKAI_ASK_BUCKET_TYPE,
            )
        if not isinstance(subject_key, str) or not subject_key:
            return UsageDecision(
                allowed=False, code="usage_gate_unavailable", status_code=503,
                user_message="현재 사용 한도를 확인할 수 없습니다.",
                subject_type=subject_type, bucket_type=BOOKAI_ASK_BUCKET_TYPE,
            )
        now = self._clock().astimezone(timezone.utc).replace(microsecond=0)
        if day_bucket is None:
            day_bucket = now.replace(hour=0, minute=0, second=0).isoformat().replace("+00:00", "Z")
        updated_at = now.isoformat().replace("+00:00", "Z")
        try:
            decision = await self.store.consume_conversion(
                subject_type=subject_type, subject_key=subject_key,
                day_bucket=day_bucket, limit=limit, updated_at=updated_at,
                unlimited=unlimited, bucket_type=BOOKAI_ASK_BUCKET_TYPE,
                limit_code="bookai_ask_limit_reached",
            )
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="usage_gate", stage="authorize_bookai_ask", exc=exc)
            return UsageDecision(
                allowed=False, code="usage_gate_unavailable", status_code=503,
                user_message="현재 사용 한도를 확인할 수 없습니다.",
                subject_type=subject_type, bucket_type=BOOKAI_ASK_BUCKET_TYPE,
            )
        if not decision.allowed and decision.code == "bookai_ask_limit_reached":
            return replace(decision, user_message="오늘 AI 질문을 다 썼어요")
        return decision

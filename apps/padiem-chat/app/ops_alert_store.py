"""#8105: 운영센터 알림 대기함 저장소 — 새 의견·회차 점수.

B66 회원 문의(`b66_member_inquiries.deliver_inquiry`)와 같은 모양이다:
채널별 영수증이 있어 재시도해도 이미 보낸 채널로는 다시 가지 않는다.

담는 값은 종류·분류·대상 번호뿐이다. 의견 본문·이메일·회원 이름·회원 id는
어떤 컬럼에도 넣지 않는다(외부 서비스 경유). 시계는 주입한다.
"""
from __future__ import annotations

import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from .d1_rows import rows_from_result
from .ops_notify_event import SITE_LINKS, event_target, valid_event

ALERT_ID = re.compile(r"opsalr_[0-9a-f]{32}\Z")
TARGET_ID = re.compile(r"[A-Za-z0-9_]{1,128}\Z")
KINDS = ("product_feedback", "site_feedback", "round_score")
CHANNELS = ("telegram", "discord", "email")
#: 채널별 시도 상한과 만료 — 넘으면 그 채널은 포기하고 건을 닫는다.
MAX_ATTEMPTS = 5
ABANDON_AFTER = timedelta(hours=24)
_LABEL = re.compile(r"[A-Za-z0-9_-]{1,40}\Z")
_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")
_COLUMNS = (
    "alert_id, kind, target_id, label, created_at, delivered_at,"
    " notify_site, notify_audience, notify_kind, notify_title,"
    " notify_source_id, notify_day, notify_count"
)
_KST = timezone(timedelta(hours=9))


class OpsAlertInvalid(Exception):
    pass


class OpsAlertUnavailable(Exception):
    pass


def _stamp(now: Callable[[], datetime] | None) -> str:
    moment = (now or (lambda: datetime.now(timezone.utc)))()
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


class D1OpsAlertStore:
    def __init__(self, db: Any, *, now: Callable[[], datetime] | None = None):
        if db is None or not callable(getattr(db, "prepare", None)):
            raise ValueError("ops alert binding missing")
        self._db = db
        self._now = now

    async def _rows(self, sql: str, *values):
        try:
            result = await self._db.prepare(sql).bind(*values).run()
        except Exception:
            raise OpsAlertUnavailable() from None
        return [dict(row.to_py() if callable(getattr(row, "to_py", None)) else row)
                for row in rows_from_result(result)]

    async def enqueue(self, *, kind: str, target_id: str, label: str) -> dict | None:
        """같은 대상은 한 번만 쌓는다(이미 있으면 None)."""
        if kind not in KINDS:
            raise OpsAlertInvalid()
        if not isinstance(target_id, str) or TARGET_ID.fullmatch(target_id) is None:
            raise OpsAlertInvalid()
        if not isinstance(label, str) or _LABEL.fullmatch(label) is None:
            raise OpsAlertInvalid()
        same = await self._rows(
            "SELECT alert_id FROM ops_alert_outbox WHERE kind=? AND target_id=?",
            kind, target_id)
        if same:
            return None
        alert_id = "opsalr_" + secrets.token_hex(16)
        await self._rows(
            "INSERT INTO ops_alert_outbox (alert_id, kind, target_id, label,"
            " created_at, delivered_at) VALUES (?,?,?,?,?,NULL)",
            alert_id, kind, target_id, label, _stamp(self._now))
        return {"alert_id": alert_id, "kind": kind, "target_id": target_id,
                "label": label}

    def _moment(self) -> datetime:
        return (self._now or (lambda: datetime.now(timezone.utc)))()

    async def enqueue_event(self, event: dict) -> str | None:
        """One atomic insert, deduplicated even under concurrent requests."""
        if not valid_event(event):
            raise OpsAlertInvalid()
        site, kind, audience = (event[key] for key in ("site", "kind", "audience"))
        source_id = event["source_id"]
        moment = self._moment()
        rows = await self._rows(
            "INSERT INTO ops_alert_outbox (alert_id, kind, target_id, label,"
            " created_at, notify_site, notify_audience, notify_kind, notify_title,"
            " notify_source_id, notify_day) VALUES (?,?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(kind,target_id) DO NOTHING RETURNING alert_id",
            "opsalr_" + secrets.token_hex(16), "site_feedback",
            event_target(site, kind, source_id), site, _stamp(lambda: moment),
            site, audience, kind, event["title"] if audience == "real" else None,
            source_id if audience == "real" else None,
            moment.astimezone(_KST).date().isoformat())
        return rows[0]["alert_id"] if rows else None

    async def materialize_due_summaries(self) -> None:
        """Persist a single receipt-bearing outbox row for each closed KST day/site."""
        moment = self._moment()
        await self._rows(
            "INSERT INTO ops_alert_outbox (alert_id,kind,target_id,label,created_at,"
            " notify_site,notify_audience,notify_day,notify_count)"
            " SELECT 'opsalr_' || lower(hex(randomblob(16))), 'site_feedback',"
            " 'notify_summary_' || notify_site || '_' || notify_day, notify_site,"
            " ?, notify_site, 'summary', notify_day, COUNT(*)"
            " FROM ops_alert_outbox WHERE notify_audience='ai'"
            " AND notify_day < ? AND delivered_at IS NULL"
            " GROUP BY notify_site,notify_day"
            " ON CONFLICT(kind,target_id) DO NOTHING",
            _stamp(lambda: moment), moment.astimezone(_KST).date().isoformat())

    async def summary_breakdown(self, site: str, day: str) -> list[dict]:
        """닫힌 날의 AI 고객 이벤트를 종류별로 센다 — 일일 요약 본문에만 쓴다.

        `delivered_at`으로 거르지 않는다. 요약 발송이 `complete()`로 그날 행을
        닫은 뒤에도 같은 숫자가 나와야 채널 재시도가 같은 본문을 보낸다.
        요약 행(`notify_audience='summary'`)과 사이트가 없는 옛 행은 뺀다.
        """
        if site not in SITE_LINKS or not isinstance(day, str) or _DAY.fullmatch(day) is None:
            return []
        return await self._rows(
            "SELECT notify_kind AS kind, COUNT(*) AS n,"
            " MIN(notify_source_id) AS source_id FROM ops_alert_outbox"
            " WHERE notify_site=? AND notify_day=? AND notify_audience='ai'"
            " AND notify_kind IS NOT NULL GROUP BY notify_kind", site, day)

    async def pending(self, limit: int = 5, *, preferred: str | None = None) -> list[dict]:
        bounded = limit if type(limit) is int and 0 < limit <= 20 else 5
        return await self._rows(
            "SELECT " + _COLUMNS + " FROM ops_alert_outbox"
            " WHERE delivered_at IS NULL AND (notify_audience IS NULL OR notify_audience!='ai')"
            " ORDER BY CASE WHEN alert_id=? THEN 0 ELSE 1 END, created_at ASC, alert_id ASC"
            " LIMIT ?", preferred, bounded)

    async def receipt_exists(self, alert_id: str, channel: str) -> bool:
        if not isinstance(alert_id, str) or ALERT_ID.fullmatch(alert_id) is None:
            return False
        if channel not in CHANNELS:
            return False
        rows = await self._rows(
            "SELECT alert_id FROM ops_alert_delivery"
            " WHERE alert_id=? AND channel=? AND delivered_at IS NOT NULL",
            alert_id, channel)
        return bool(rows)

    async def record_success(self, alert_id: str, channel: str) -> None:
        if not isinstance(alert_id, str) or ALERT_ID.fullmatch(alert_id) is None:
            raise OpsAlertInvalid()
        if channel not in CHANNELS:
            raise OpsAlertInvalid()
        moment = _stamp(self._now)
        await self._rows(
            "INSERT INTO ops_alert_delivery (alert_id, channel, delivered_at,"
            " failed_at, attempts) VALUES (?,?,?,NULL,1)"
            " ON CONFLICT(alert_id, channel) DO UPDATE SET"
            " delivered_at=excluded.delivered_at, attempts=ops_alert_delivery.attempts+1",
            alert_id, channel, moment)

    async def record_failure(self, alert_id: str, channel: str) -> None:
        if not isinstance(alert_id, str) or ALERT_ID.fullmatch(alert_id) is None:
            raise OpsAlertInvalid()
        if channel not in CHANNELS:
            raise OpsAlertInvalid()
        moment = self._moment()
        stamp = _stamp(lambda: moment)
        await self._rows(
            "INSERT INTO ops_alert_delivery (alert_id, channel, delivered_at,"
            " failed_at, attempts) VALUES (?,?,NULL,?,1)"
            " ON CONFLICT(alert_id, channel) DO UPDATE SET"
            " failed_at=excluded.failed_at, attempts=ops_alert_delivery.attempts+1",
            alert_id, channel, stamp)
        row = (await self._rows(
            "SELECT d.attempts AS attempts, o.created_at AS created_at"
            " FROM ops_alert_delivery AS d JOIN ops_alert_outbox AS o"
            " ON o.alert_id=d.alert_id WHERE d.alert_id=? AND d.channel=?",
            alert_id, channel))
        if not row:
            return
        created = datetime.fromisoformat(str(row[0]["created_at"]).replace("Z", "+00:00"))
        expired = (moment - created) >= ABANDON_AFTER
        if int(row[0]["attempts"]) >= MAX_ATTEMPTS or expired:
            await self._rows(
                "UPDATE ops_alert_delivery SET abandoned_at=? WHERE alert_id=?"
                " AND channel=? AND abandoned_at IS NULL",
                stamp, alert_id, channel)

    async def channel_abandoned(self, alert_id: str, channel: str) -> bool:
        """채널 단위 포기 — 한 건에서 상한을 넘으면 뒤 건도 그 채널을 건너뛴다.

        포기 시각이 만료 시간보다 오래되면 다시 시도한다(자동 회복).
        """
        if channel not in CHANNELS:
            return False
        cutoff = _stamp(lambda: self._moment() - ABANDON_AFTER)
        rows = await self._rows(
            "SELECT abandoned_at FROM ops_alert_delivery"
            " WHERE channel=? AND abandoned_at IS NOT NULL AND abandoned_at>=?",
            channel, cutoff)
        return bool(rows)

    async def channel_terminal(self, alert_id: str, channel: str) -> bool:
        """성공 영수증이나 채널 포기 표시가 있으면 더 보내지 않는다."""
        if await self.receipt_exists(alert_id, channel):
            return True
        return await self.channel_abandoned(alert_id, channel)

    async def complete(self, alert_id: str, channels: tuple[str, ...]) -> bool:
        if not channels:
            return False
        for channel in channels:
            if not await self.channel_terminal(alert_id, channel):
                return False
        await self._rows(
            "UPDATE ops_alert_outbox SET delivered_at=? WHERE delivered_at IS NULL"
            " AND (alert_id=? OR (notify_audience='ai' AND EXISTS ("
            " SELECT 1 FROM ops_alert_outbox AS summary WHERE summary.alert_id=?"
            " AND summary.notify_audience='summary'"
            " AND summary.notify_site=ops_alert_outbox.notify_site"
            " AND summary.notify_day=ops_alert_outbox.notify_day)))",
            _stamp(self._now), alert_id, alert_id)
        return True

    async def status(self) -> dict:
        """운영센터가 보는 채널별 상태와 대기 개수(관리자 전용)."""
        waiting = await self._rows(
            "SELECT COUNT(*) AS n FROM ops_alert_outbox WHERE delivered_at IS NULL"
            " AND (notify_audience IS NULL OR notify_audience!='summary')")
        # #7690 후속: 구식 적재(site_feedback, notify_site 없음)는 label이 곧
        # 사이트 키다. notify_site가 있는 건 그 값을 쓴다. 나머지는 Chat.
        site_rows = await self._rows(
            "SELECT COALESCE(notify_site, CASE WHEN kind='site_feedback'"
            " THEN label ELSE 'chat' END) AS site, COUNT(*) AS n"
            " FROM ops_alert_outbox WHERE delivered_at IS NULL"
            " AND (notify_audience IS NULL OR notify_audience!='summary') GROUP BY site")
        pending_by_site = {site: 0 for site in ("chat", *SITE_LINKS)}
        pending_by_site.update({row["site"]: int(row["n"]) for row in site_rows})
        rows = await self._rows(
            "SELECT channel, MAX(delivered_at) AS last_success,"
            " MAX(failed_at) AS last_failure, SUM(attempts) AS attempts,"
            " SUM(CASE WHEN abandoned_at IS NOT NULL THEN 1 ELSE 0 END) AS abandoned"
            " FROM ops_alert_delivery GROUP BY channel")
        by_channel = {row["channel"]: row for row in rows}
        channels = []
        for channel in CHANNELS:
            row = by_channel.get(channel, {})
            channels.append({
                "channel": channel,
                "last_success": row.get("last_success"),
                "last_failure": row.get("last_failure"),
                "attempts": int(row.get("attempts") or 0),
                "abandoned": int(row.get("abandoned") or 0),
            })
        return {"pending": int(waiting[0]["n"]) if waiting else 0,
                "pending_by_site": pending_by_site, "channels": channels}
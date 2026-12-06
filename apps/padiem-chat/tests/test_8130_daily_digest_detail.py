"""#8130 후속 — 일일 요약에 종류별 개수와 목록 바로가기를 싣는다.

대표 지적(12-05 메일): 요약이 "AI 이벤트 N건"만 보내 무엇을 어디서 봐야 할지
알 수 없었다. 본문·개인정보는 그대로 싣지 않고, 종류별 건수와 러브트리
운영센터 목록 주소만 더한다. 텔레그램·디스코드·이메일은 같은 본문을 쓴다.
"""
from __future__ import annotations

import asyncio
import sqlite3
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from _support.migrated_db_template import apply_copied_migrations as apply_migrations
from app.d1_sqlite import SqliteD1
from app.ops_alert_delivery import (
    KIND_LABELS,
    SITE_LABELS,
    LOVETREE_BOARD,
    alert_message,
    deliver_alert,
    summary_details,
)
from app.ops_alert_store import D1OpsAlertStore
from app.ops_notify_event import LOVETREE_ADMIN, SITE_LINKS

BASE = "https://chat.example.test"
DAY = "2026-12-05"


def _summary(site="lovetree", count=3):
    return {
        "alert_id": "opsalr_" + "e" * 32,
        "notify_site": site,
        "notify_audience": "summary",
        "notify_kind": None,
        "notify_day": DAY,
        "notify_count": count,
        "notify_title": "private-title",
        "notify_source_id": None,
    }


def _lines(kind, n, source_id=None):
    return {"kind": kind, "n": n, "source_id": source_id}


def test_the_lovetree_address_comes_from_one_constant():
    """정식 주소로 바꿀 때(`#169`) 고치는 곳은 LOVETREE_ADMIN 한 줄이다."""
    assert SITE_LINKS["lovetree"] == LOVETREE_ADMIN
    # 2026-12-06: PC는 Chat/Claw가 관리한다. PC 알림은 러브트리가 아니라 Chat
    # 관리자 PC 페이지(#9494 이후 `#pc`)로 가야 하므로 옛 러브트리 고정을 바꿨다.
    assert SITE_LINKS["pc"] == "https://chat.padiem.net/admin#pc"
    for kind, link in LOVETREE_BOARD.items():
        assert link.startswith(LOVETREE_ADMIN + "#board"), kind


def test_the_count_line_names_each_kind_and_marks_ai_customers():
    details = [_lines("ai_round_score", 1), _lines("feedback_new", 2)]
    message = alert_message(_summary(), base_url=BASE, details=details)
    lines = message.splitlines()
    assert lines[0] == "[운영센터] 러브트리 일일 요약 (2026-12-05)"
    assert lines[1] == "AI 이벤트: 3건"
    assert lines[2] == "종류: 사용 일지 1건 (AI 고객 1) · %s 2건 (AI 고객 2)" % (
        KIND_LABELS["feedback_new"],)
    assert KIND_LABELS["ai_round_score"] == "사용 일지"


def test_kinds_without_events_are_left_out():
    details = [_lines("feedback_new", 1), _lines("report_new", 0)]
    message = alert_message(_summary(count=1), base_url=BASE, details=details)
    assert KIND_LABELS["report_new"] not in message
    assert "0건" not in message
    assert [line for line in message.splitlines() if line.startswith("- ")] == [
        "- %s: %s" % (KIND_LABELS["feedback_new"], LOVETREE_BOARD["feedback_new"]),
    ]


def test_each_kind_links_to_its_own_board_list():
    details = [_lines("ai_round_score", 1), _lines("feedback_new", 2),
               _lines("feedback_append", 1), _lines("report_new", 4)]
    message = alert_message(_summary(count=8), base_url=BASE, details=details)
    links = [line for line in message.splitlines() if line.startswith("- ")]
    assert links == [
        "- %s: %s#board?kind=journal" % (KIND_LABELS["ai_round_score"], LOVETREE_ADMIN),
        "- %s · %s: %s#board" % (KIND_LABELS["feedback_new"],
                                  KIND_LABELS["feedback_append"], LOVETREE_ADMIN),
        "- %s: %s#board?kind=report" % (KIND_LABELS["report_new"], LOVETREE_ADMIN),
    ]
    assert message.splitlines()[-1] == "운영센터: " + SITE_LINKS["lovetree"]


def test_a_single_feedback_post_with_a_known_number_links_straight_to_it():
    details = [_lines("feedback_new", 1, "feedback-69")]
    message = alert_message(_summary(count=1), base_url=BASE, details=details)
    assert "- %s: %s#feedback/69" % (KIND_LABELS["feedback_new"], LOVETREE_ADMIN) in message
    explicit = [_lines("feedback_new", 1, "opaque")]
    explicit[0]["feedback_id"] = 70
    message = alert_message(_summary(count=1), base_url=BASE, details=explicit)
    assert LOVETREE_ADMIN + "#feedback/70" in message


def test_a_single_post_without_a_number_falls_back_to_the_list():
    """번호를 지어내지 않는다 — 기록에 없으면 목록 링크다."""
    for source in (None, "health_" + "b" * 40, "feedback-", "feedback-12x"):
        details = [_lines("feedback_new", 1, source)]
        message = alert_message(_summary(count=1), base_url=BASE, details=details)
        assert "#feedback/" not in message
        assert "- %s: %s" % (KIND_LABELS["feedback_new"],
                             LOVETREE_BOARD["feedback_new"]) in message


def test_an_append_number_is_not_used_as_a_post_number():
    """덧붙임 번호는 글 번호가 아니다 — 그 글로 바로 보내면 다른 글일 수 있다."""
    details = [_lines("feedback_append", 1, "feedback-7")]
    message = alert_message(_summary(count=1), base_url=BASE, details=details)
    assert "#feedback/" not in message
    assert "- %s: %s" % (KIND_LABELS["feedback_append"],
                         LOVETREE_BOARD["feedback_append"]) in message


def test_other_sites_keep_the_old_summary_shape():
    details = [_lines("feedback_new", 2)]
    for site in ("chat", "pc"):
        message = alert_message(_summary(site=site, count=2), base_url=BASE, details=details)
        assert message.splitlines() == [
            "[운영센터] %s 일일 요약 (%s)" % (SITE_LABELS[site], DAY),
            "AI 이벤트: 2건",
            "운영센터: " + SITE_LINKS[site],
        ]
        assert "바로가기" not in message


def test_private_fields_never_reach_the_digest():
    entry = _summary()
    entry.update({"notify_title": "민원 본문입니다", "account_email": "private@example.test"})
    details = [_lines("feedback_new", 1, "feedback-69")]
    message = alert_message(entry, base_url=BASE, details=details)
    for forbidden in ("민원 본문입니다", "private@example.test"):
        assert forbidden not in message


def test_the_digest_stays_under_the_channel_length_limit():
    """디스코드 웹훅 본문 상한(2000자)을 넘지 않는다 — 세 채널이 같은 본문을 쓴다."""
    details = [_lines(kind, 99) for kind in KIND_LABELS]
    message = alert_message(_summary(count=99 * len(KIND_LABELS)), base_url=BASE, details=details)
    assert len(message) < 2000
    # 목록이 같은 종류는 한 줄로 묶으므로 링크 줄은 서로 다른 주소 수와 같다.
    grouped = [line for line in message.splitlines() if line.startswith("- ")]
    assert len(grouped) == len({line.split(": ")[-1] for line in grouped}) == 4


class _Store:
    def __init__(self, rows, *, broken=False):
        self.rows = rows
        self.broken = broken

    async def summary_breakdown(self, site, day):
        if self.broken:
            raise RuntimeError("unavailable")
        assert (site, day) == ("lovetree", DAY)
        return self.rows

    async def receipt_exists(self, alert_id, channel):
        return False

    async def channel_abandoned(self, alert_id, channel):
        return False

    async def record_success(self, alert_id, channel):
        return None

    async def record_failure(self, alert_id, channel):
        return None

    async def complete(self, alert_id, channels):
        return None


class _Notifier:
    channels = {"telegram": (), "discord": (), "email": ()}

    def __init__(self):
        self.calls = []

    async def _send(self, channel, *, message=None, subject=None):
        self.calls.append({"channel": channel, "message": message, "subject": subject})
        return True


def test_all_three_channels_get_the_same_count_and_link_lines():
    async def scenario():
        notifier = _Notifier()
        store = _Store([_lines("ai_round_score", 1), _lines("report_new", 2)])
        result = await deliver_alert(store, notifier, _summary(), base_url=BASE)
        assert result == {"sent": 3, "failed": 0}
        messages = {call["message"] for call in notifier.calls}
        assert len(messages) == 1
        message = messages.pop()
        assert "종류: %s 1건 (AI 고객 1) · %s 2건 (AI 고객 2)" % (
            KIND_LABELS["ai_round_score"], KIND_LABELS["report_new"]) in message
        assert LOVETREE_BOARD["report_new"] in message

    asyncio.run(scenario())


def test_a_store_that_cannot_count_still_sends_the_plain_summary():
    """건수를 못 읽는다고 요약을 잃지 않는다 — 지금 모양 그대로 보낸다."""
    async def scenario():
        notifier = _Notifier()
        entry = _summary()
        assert await summary_details(_Store([], broken=True), entry) == []
        assert await deliver_alert(_Store([], broken=True), notifier, entry, base_url=BASE) == {
            "sent": 3, "failed": 0}
        for call in notifier.calls:
            assert call["message"].splitlines()[1:] == [
                "AI 이벤트: 3건", "운영센터: " + SITE_LINKS["lovetree"]]

    asyncio.run(scenario())


def test_a_store_without_the_breakdown_keeps_the_plain_summary():
    class _Old:
        async def receipt_exists(self, alert_id, channel):
            return False

        async def channel_abandoned(self, alert_id, channel):
            return False

        async def record_success(self, alert_id, channel):
            return None

        async def record_failure(self, alert_id, channel):
            return None

        async def complete(self, alert_id, channels):
            return None

    async def scenario():
        entry = _summary()
        assert await summary_details(_Old(), entry) == []
        notifier = _Notifier()
        await deliver_alert(_Old(), notifier, entry, base_url=BASE)
        assert "바로가기" not in notifier.calls[0]["message"]

    asyncio.run(scenario())


class _Clock:
    """KST 자정 1분 전에서 시작해 닫힌 날을 만든다."""

    def __init__(self):
        self.moment = datetime(2026, 12, 5, 14, 59, tzinfo=timezone.utc)

    def __call__(self):
        return self.moment


def _store():
    db = sqlite3.connect(":memory:", isolation_level=None)
    db.row_factory = sqlite3.Row
    apply_migrations(db)
    clock = _Clock()
    return db, D1OpsAlertStore(SqliteD1(db), now=clock), clock


def _event(kind, source_id, *, audience="ai", site="lovetree"):
    return {"site": site, "kind": kind, "audience": audience,
            "title": "알림 제목", "source_id": source_id}


def test_the_breakdown_counts_only_that_sites_day_and_ai_audience():
    db, store, clock = _store()

    async def scenario():
        for kind, source in (("ai_round_score", "score-1"),
                             ("feedback_new", "feedback-68"),
                             ("feedback_new", "feedback-69"),
                             ("feedback_append", "feedback-69-2"),
                             ("report_new", "report-3")):
            await store.enqueue_event(_event(kind, source))
        await store.enqueue_event(_event("feedback_new", "feedback-70", audience="real"))
        await store.enqueue_event(_event("feedback_new", "pc-1", site="pc"))
        rows = await store.summary_breakdown("lovetree", "2026-12-05")
        counts = {row["kind"]: int(row["n"]) for row in rows}
        assert counts == {"ai_round_score": 1, "feedback_new": 2,
                          "feedback_append": 1, "report_new": 1}
        # 닫힌 뒤 요약 행이 생겨도 다시 세는 값은 그대로다.
        clock.moment += timedelta(minutes=1)
        await store.materialize_due_summaries()
        again = await store.summary_breakdown("lovetree", "2026-12-05")
        assert {row["kind"]: int(row["n"]) for row in again} == counts
        assert db.execute("SELECT COUNT(*) FROM ops_alert_outbox"
                          " WHERE notify_audience='summary' AND notify_site='lovetree'"
                          ).fetchone()[0] == 1

    asyncio.run(scenario())
    db.close()


def test_the_breakdown_refuses_a_malformed_day_and_unknown_site():
    _, store, _clock = _store()

    async def scenario():
        assert await store.summary_breakdown("lovetree", "2026-12-05' OR 1=1 --") == []
        assert await store.summary_breakdown("nowhere", "2026-12-05") == []

    asyncio.run(scenario())


def test_the_digest_reads_the_day_from_the_outbox_end_to_end():
    db, store, clock = _store()
    notifier = _Notifier()
    entry = _summary(count=3)
    entry["notify_site"] = "lovetree"

    async def scenario():
        for kind, source in (("ai_round_score", "score-1"),
                             ("report_new", "report-2"),
                             ("report_new", "report-3")):
            await store.enqueue_event(_event(kind, source))
        clock.moment += timedelta(minutes=1)
        await store.materialize_due_summaries()
        summary = (await store.pending())[0]
        assert summary["notify_audience"] == "summary" and summary["notify_count"] == 3
        await deliver_alert(store, notifier, summary, base_url=BASE)
        message = notifier.calls[0]["message"]
        assert "종류: %s 1건 (AI 고객 1) · %s 2건 (AI 고객 2)" % (
            KIND_LABELS["ai_round_score"], KIND_LABELS["report_new"]) in message
        assert LOVETREE_ADMIN + "#board?kind=journal" in message
        assert LOVETREE_ADMIN + "#board?kind=report" in message
        # 두 건짜리 신고는 단건 글이 아니다 — 목록 링크만.
        assert "#feedback/" not in message
        assert "알림 제목" not in message

    asyncio.run(scenario())
    db.close()

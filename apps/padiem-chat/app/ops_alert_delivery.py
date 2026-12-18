"""#8105: 새 의견·회차 점수 알림 — B66 알림 채널을 그대로 재사용한다.

채널 판정·발송은 `B66SignupNotifier`(telegram·discord·email)가 이미 하는 일을
그대로 쓴다. 새 비밀값은 없다 — 컴2 환경의 B66_ALERT_* 이름을 그대로 읽는다.
발송기는 `app.state.ops_alert_notifier` 하나만 읽는다(B66 회원 알림의 설정
여부와 서로 영향을 주지 않는다).

문구에는 종류·분류·대상 번호·운영센터 링크만 넣는다. 의견 본문·이메일·회원
이름·회원 id는 넣지 않는다(외부 서비스 경유).

요청 안에서는 **대기함 적재까지만** 한다. 발송은 백그라운드 작업으로 돌리므로
느리거나 멈춘 채널이 접수 응답을 붙잡지 않는다. 작업 참조는 app.state의 set에
보관했다가 끝나면 지운다(작업이 중간에 사라지지 않게). 같은 흐름에서 오래된
대기분 최대 5개도 함께 보내 자동 재시도가 된다. 실패해도 의견·점수 저장은
성공하고, 남은 건은 다음 접수나 운영센터의 다시 보내기로 이어진다.
"""
from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

from .lifespan_hooks import lifespan_hooks
from .swallowed_failure_log import log_swallowed_failure
from .ops_notify_event import LOVETREE_ADMIN, SITE_LINKS

logger = logging.getLogger(__name__)

#: 운영센터 링크는 서버가 정한다 — 요청 값에서 만들지 않는다.
OPS_CENTER_PATH = "/admin#ops-inbox"
#: 새 알림을 적재할 때 같은 흐름에서 함께 보낼 오래된 대기분 상한.
RETRY_BATCH = 5
SITE_LABELS = {
    "lovetree": "러브트리",
    "pc": "PC",
    "chat": "Chat",
}
CHAT_SITE_LABEL = "Chat"
#: 러브트리 운영센터 목록 바로가기 — 러브트리 CTO가 정한 앵커만 쓴다(새 앵커 없음).
#: 일일 요약은 종류별로 이 주소를 안내한다(#8130).
LOVETREE_BOARD = {
    "ai_round_score": LOVETREE_ADMIN + "#board?kind=journal",
    "feedback_new": LOVETREE_ADMIN + "#board",
    "feedback_append": LOVETREE_ADMIN + "#board",
    "report_new": LOVETREE_ADMIN + "#board?kind=report",
}
#: 요약의 종류 순서. 표에 없는 종류는 코드 이름 순서로 뒤에 붙는다.
SUMMARY_KIND_ORDER = ("ai_round_score", "feedback_new", "feedback_append", "report_new")
#: 한 건짜리 글로 바로 갈 수 있는 종류 — `#feedback/<번호>`는 의견 글 주소다.
SINGLE_POST_KINDS = ("feedback_new",)
#: 기록에 남은 의견 번호만 쓸 수 있다. 없는 번호를 지어내지 않는다.
_FEEDBACK_NO = re.compile(r"(?:feedback[-_])?([0-9]{1,12})\Z")
KIND_LABELS = {
    "feedback_new": "새 의견",
    "feedback_append": "의견 덧붙임",
    # 러브트리 운영센터는 같은 것을 '사용 일지'라고 부른다. 알림·요약·화면이
    # 같은 이름을 쓴다(대표 지적: 'AI 회차 점수'를 보고 무엇인지 알 수 없었다).
    "ai_round_score": "사용 일지",
    "agent_stall": "PC 에이전트 응답 없음",
    "pc_maintenance": "PC 자동 유지보수",
    "report_new": "새 신고",
    "server_health_down": "서버 상태 점검 실패",
    "server_health_recovered": "서버 상태 회복",
    "product_feedback": "새 의견",
    "site_feedback": "사이트 의견",
    "round_score": "회차 점수",
}


def _label(table: dict, value: Any) -> str:
    """표에 없는 값은 원래 코드 이름으로 남긴다."""
    return table.get(value, str(value)) if isinstance(value, str) else str(value)


def alert_title(entry: dict) -> str:
    """세 채널이 함께 쓰는 첫 줄 — 텔레그램·디스코드 본문과 이메일 제목."""
    site = entry.get("notify_site")
    if site in SITE_LINKS:
        label = _label(SITE_LABELS, site)
        if entry.get("notify_audience") == "summary":
            return f"[운영센터] {label} 일일 요약 ({entry['notify_day']})"
        return f"[운영센터] {label} · {_label(KIND_LABELS, entry.get('notify_kind'))}"
    return f"[운영센터] {CHAT_SITE_LABEL} · {_label(KIND_LABELS, entry.get('kind'))}"


def feedback_number(item: dict) -> str | None:
    """알림 기록에 남은 의견 번호만 돌려준다 — 없으면 None(추측 금지)."""
    explicit = item.get("feedback_id")
    if type(explicit) is int and 0 < explicit < 10 ** 12:
        return str(explicit)
    source = item.get("source_id")
    if isinstance(source, str):
        match = _FEEDBACK_NO.fullmatch(source.strip())
        if match is not None:
            return match.group(1)
    return None


def _summary_items(details: Any) -> list[dict]:
    """0건 종류는 싣지 않는다 — 그날 없는 종류로 줄을 늘리지 않는다."""
    order = {kind: index for index, kind in enumerate(SUMMARY_KIND_ORDER)}
    items = []
    for item in details or ():
        if not isinstance(item, dict) or not isinstance(item.get("kind"), str):
            continue
        try:
            count = int(item.get("n"))
        except (TypeError, ValueError):
            continue
        if count > 0:
            items.append({**item, "n": count})
    return sorted(items, key=lambda item: (order.get(item["kind"], len(order)), item["kind"]))


def _kind_link(item: dict, site: str) -> str:
    """한 건이고 번호가 확실하면 그 글로, 아니면 그 종류의 목록으로."""
    if item["kind"] in SINGLE_POST_KINDS and item["n"] == 1:
        number = feedback_number(item)
        if number is not None:
            return f"{LOVETREE_ADMIN}#feedback/{number}"
    return LOVETREE_BOARD.get(item["kind"], SITE_LINKS[site])


def lovetree_summary_lines(entry: dict, details: Any) -> list[str]:
    """종류별 개수 + 종류별 바로가기. 본문·이메일·회원 정보는 넣지 않는다."""
    items = _summary_items(details)
    if not items:
        return []
    counts = " · ".join(
        f"{_label(KIND_LABELS, item['kind'])} {item['n']}건 (AI 고객 {item['n']})"
        for item in items)
    # 같은 목록으로 가는 종류는 한 줄로 묶는다 — 같은 주소를 두 번 적지 않는다.
    grouped: dict[str, list[str]] = {}
    for item in items:
        grouped.setdefault(_kind_link(item, "lovetree"), []).append(
            _label(KIND_LABELS, item["kind"]))
    lines = [alert_title(entry), f"AI 이벤트: {entry['notify_count']}건", "종류: " + counts,
             "바로가기:"]
    lines.extend(f"- {' · '.join(labels)}: {link}" for link, labels in grouped.items())
    lines.append("운영센터: " + SITE_LINKS["lovetree"])
    return lines


def alert_message(entry: dict, *, base_url: str, details: Any = None) -> str:
    """종류·분류·번호·링크만. 본문·이메일·회원 정보는 절대 넣지 않는다.

    `details`는 그날 대기함에서 센 종류별 건수다. 러브트리 요약만 쓰고,
    다른 사이트 요약과 실시간 알림은 지금 모양을 그대로 둔다.
    """
    site = entry.get("notify_site")
    if site in SITE_LINKS:
        if entry.get("notify_audience") == "summary":
            if site == "lovetree":
                lines = lovetree_summary_lines(entry, details)
                if lines:
                    return "\n".join(lines)
            return "\n".join((
                alert_title(entry),
                f"AI 이벤트: {entry['notify_count']}건",
                "운영센터: " + SITE_LINKS[site],
            ))
        return "\n".join((
            alert_title(entry),
            f"제목: {entry['notify_title']}",
            f"번호: {entry['notify_source_id']}",
            "운영센터: " + SITE_LINKS[site],
        ))
    label = str(entry.get("label") or "")
    lines = [alert_title(entry)]
    if label:
        lines.append("분류: " + label)
    lines.append("번호: " + str(entry.get("target_id") or ""))
    lines.append("운영센터: " + base_url.rstrip("/") + OPS_CENTER_PATH)
    return "\n".join(lines)


def notifier_of(state: Any) -> Any:
    """운영센터 알림 발송기 하나만 읽는다."""
    return getattr(state, "ops_alert_notifier", None)


def base_url_of(state: Any) -> str:
    return str(getattr(getattr(state, "settings", None), "public_base_url", "") or "")


async def summary_details(store: Any, entry: dict) -> list[dict]:
    """그날 종류별 건수를 대기함에서 다시 센다. 못 읽으면 지금 모양 그대로 둔다.

    숫자를 요약 행에 따로 저장하지 않는다. 요약 행을 만든 그날의 행이 대기함에
    그대로 남아 있어서 발송·재시도 때마다 같은 값을 센다(마이그레이션 없음).
    """
    if entry.get("notify_audience") != "summary" or entry.get("notify_site") != "lovetree":
        return []
    read = getattr(store, "summary_breakdown", None)
    if read is None:
        return []
    try:
        rows = await read(entry.get("notify_site"), entry.get("notify_day"))
    except Exception as exc:
        logger.warning("ops_alert_summary_detail_failed error=%s", type(exc).__name__)
        return []
    return list(rows or ())


async def deliver_alert(store: Any, notifier: Any, entry: dict, *,
                        base_url: str) -> dict:
    """채널별 영수증으로 한 번만 보낸다(B66 deliver_inquiry와 같은 방식)."""
    result = {"sent": 0, "failed": 0}
    if notifier is None or not getattr(notifier, "channels", None):
        return result
    alert_id = entry["alert_id"]
    message = alert_message(entry, base_url=base_url,
                            details=await summary_details(store, entry))
    subject = alert_title(entry)
    for channel in tuple(notifier.channels):
        if await store.receipt_exists(alert_id, channel):
            continue
        if await store.channel_abandoned(alert_id, channel):
            continue
        try:
            sent = await notifier._send(channel, message=message, subject=subject)
        except Exception as exc:
            # 채널 코드와 예외 종류만 남긴다 — 본문·주소·키는 절대 넣지 않는다.
            logger.warning("ops_alert_send_failed channel=%s error=%s",
                           channel, type(exc).__name__)
            sent = False
        if sent:
            await store.record_success(alert_id, channel)
            result["sent"] += 1
        else:
            await store.record_failure(alert_id, channel)
            result["failed"] += 1
    await store.complete(alert_id, tuple(notifier.channels))
    return result


async def retry_pending_alerts(state: Any, *, limit: int = RETRY_BATCH,
                               preferred: str | None = None) -> dict:
    """대기함을 다시 보낸다 — 이미 보낸 채널로는 다시 가지 않는다."""
    store = getattr(state, "ops_alert_store", None)
    notifier = notifier_of(state)
    summary = {"sent": 0, "failed": 0, "processed": 0}
    if store is None or notifier is None or not getattr(notifier, "channels", None):
        return summary
    base_url = base_url_of(state)
    await store.materialize_due_summaries()
    for entry in await store.pending(limit=limit, preferred=preferred):
        result = await deliver_alert(store, notifier, entry, base_url=base_url)
        summary["sent"] += result["sent"]
        summary["failed"] += result["failed"]
        summary["processed"] += 1
    return summary


def _lock_of(state: Any) -> asyncio.Lock:
    """발송 흐름을 한 번에 하나만 돌게 하는 락. 처음 쓸 때 만든다.

    단일 프로세스 기준이다. 접수 두 건이 거의 동시에 들어와 백그라운드 작업
    두 개가 같은 대기분을 집으면, 영수증 확인과 발송 사이 틈 때문에 같은
    채널로 두 번 갈 수 있다. 락이 그 틈을 없앤다.
    CPython에서는 dispatch_pending_alerts가 프로세스 간 파일 락도 잡는다.
    """
    lock = getattr(state, "ops_alert_lock", None)
    if lock is None:
        lock = asyncio.Lock()
        state.ops_alert_lock = lock
    return lock


async def _deliver_in_background(state: Any, *, preferred: str | None = None) -> None:
    """적재된 건과 오래된 대기분을 함께 보낸다. 예외는 밖으로 내지 않는다.

    전체를 락 안에서 돈다 — 동시에 뜬 두 작업이 같은 대기분을 함께 집어
    같은 채널로 두 번 보내는 일을 막는다(CPython은 프로세스 간 락도 사용).
    """
    try:
        await dispatch_pending_alerts(state, preferred=preferred)
    except Exception as exc:
        logger.warning("ops_alert_dispatch_failed stage=background error=%s",
                       type(exc).__name__)
        return


async def dispatch_pending_alerts(state: Any, *, limit: int = RETRY_BATCH,
                                  preferred: str | None = None, sleep=asyncio.sleep) -> dict:
    async with _lock_of(state):
        process_lock = getattr(state, "ops_alert_process_lock", None)
        if process_lock is None:
            return await retry_pending_alerts(state, limit=limit, preferred=preferred)
        # The CPython host may have several workers on one SQLite outbox.
        # Do not block the event loop or leave a lock acquired by a cancelled thread.
        while not process_lock.acquire(wait=False):
            await sleep(0.1)
        try:
            return await retry_pending_alerts(state, limit=limit, preferred=preferred)
        finally:
            process_lock.release()


async def daily_summary_loop(state: Any, *, sleep=asyncio.sleep) -> None:
    """Check on startup, then hourly; only closed KST days become summaries."""
    while True:
        await _deliver_in_background(state)
        await sleep(3600)


def install_daily_summary_timer(app: Any, *, process_lock: Any) -> None:
    """CPython lifespan owns one timer; stop it before database shutdown."""
    task = None

    async def start():
        nonlocal task
        app.state.ops_alert_process_lock = process_lock
        if notifier_of(app.state) is not None:
            task = asyncio.create_task(daily_summary_loop(app.state))

    async def stop():
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await drain_alert_tasks(app.state)
        process_lock.release()

    hooks = lifespan_hooks(app)
    hooks.on_startup.append(start)
    hooks.on_shutdown.insert(0, stop)


def schedule_event_delivery(state: Any, *, alert_id: str) -> None:
    if notifier_of(state) is not None:
        _spawn(state, preferred=alert_id)


def _spawn(state: Any, *, preferred: str | None = None) -> None:
    """발송을 요청 응답 밖으로 뺀다.

    느리거나 멈춘 채널이 접수 응답을 붙잡지 않게 백그라운드 작업으로 돌린다.
    작업 참조를 app.state의 set에 보관했다가 끝나면 지운다 — 참조를 잃으면
    실행 중인 작업이 중간에 사라질 수 있다. 이벤트 루프가 없는 동기 호출
    경로(시험 대역 등)에서는 조용히 넘어가고, 건은 대기함에 남는다.
    """
    try:
        task = asyncio.create_task(_deliver_in_background(state, preferred=preferred))
    except RuntimeError:
        return
    tasks = getattr(state, "ops_alert_tasks", None)
    if tasks is None:
        tasks = set()
        state.ops_alert_tasks = tasks
    tasks.add(task)
    task.add_done_callback(tasks.discard)


async def enqueue_and_deliver(request: Any, *, kind: str, target_id: str,
                              label: str) -> None:
    """저장 성공 뒤 부르는 알림 다리 — 요청 안에서는 적재까지만 한다.

    채널 값이 없으면 쌓아만 둔다(지금 B66과 같은 동작). 어떤 예외도 밖으로
    내보내지 않는다. 발송은 백그라운드에서 이어진다.
    """
    state = request.app.state
    store = getattr(state, "ops_alert_store", None)
    if store is None:
        return
    try:
        entry = await store.enqueue(kind=kind, target_id=target_id, label=label)
    except Exception as exc:
        log_swallowed_failure(
            logger, event="ops_alert_delivery", stage="enqueue_and_deliver", exc=exc)
        return
    if entry is None:
        return
    if notifier_of(state) is None:
        return
    _spawn(state, preferred=entry["alert_id"])


async def drain_alert_tasks(state: Any) -> None:
    """시험·종료 경로가 백그라운드 발송을 기다릴 때 쓴다(요청 경로 아님)."""
    tasks = tuple(getattr(state, "ops_alert_tasks", ()) or ())
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
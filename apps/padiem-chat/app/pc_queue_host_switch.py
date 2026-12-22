"""운영 호스트에서 PC 큐 스위치가 com2 가 아닐 때: 서버는 켜고 PC 기능만 확인 실패.

``PC_QUEUE_BACKEND`` 가 없거나 모르는 값이면 예전에는 조용히 Chat DB 저장소가 남았다.
PC 연결 기록의 원본은 큐 DB 하나이므로 운영에서 그 저장소는 쓸 수 없다. 시작을 멈추면
PC 와 상관없는 대화와 로그인까지 함께 멈추므로, 분명한 이유를 기록하고 PC 저장소를
"큐가 답하지 않음" 과 같은 상태로 둔다. 받는 쪽은 이미 있는 큐 장애 처리로 답한다.
로컬·시험 구성은 지금처럼 Chat DB 저장소를 쓴다.
"""
from __future__ import annotations

import logging
from typing import Any, Mapping

from .journal_host import ensure_journal_visible
from .pc_store_guard import production_host
from .queue_store_proxy import (
    QueueBackedDriveStore, QueueBackedPairingStore, QueueBackedPresenceStore,
    QueueForwardingHistoryStore, QueueUnavailable,
)

_LOG = logging.getLogger(__name__)


class UnconfiguredQueueClient:
    """큐에 연결되지 않은 운영 호스트의 큐 자리: 모든 호출이 확인 실패다."""

    async def call(self, method: str, **_arguments: Any) -> Any:
        raise QueueUnavailable("the PC queue is not configured on this host")

    async def aclose(self) -> None:
        return None


def switch_state(environ: Mapping[str, Any]) -> str:
    """기록에 남길 이유. 설정된 값 자체는 남기지 않는다."""
    value = environ.get("PC_QUEUE_BACKEND", "")
    text = value.strip().lower() if isinstance(value, str) else ""
    if not text:
        return "missing"
    return text if text in ("com2", "d1") else "unknown"


def attach_queue_stores(app: Any, client: Any) -> None:
    """PC 기록을 읽고 쓰는 저장소 네 개를 이 큐 연결로 바꾼다."""
    app.state.pc_device_pairing_store = QueueBackedPairingStore(client)
    app.state.mesh_device_presence_store = QueueBackedPresenceStore(client)
    app.state.mesh_device_drive_store = QueueBackedDriveStore(client)
    app.state.history_store = QueueForwardingHistoryStore(app.state.history_store, client)


def refuse_unswitched_host(app: Any, environ: Mapping[str, Any]) -> bool:
    """큐 연결이 없는 운영 호스트면 PC 저장소를 확인 실패로 바꾼다. 바꾼 경우에만 True."""
    if not production_host(environ):
        return False
    ensure_journal_visible(_LOG)
    _LOG.error("pc_queue_switch_refused reason=%s pc=check_failed", switch_state(environ))
    client = UnconfiguredQueueClient()
    app.state.queue_client = client
    attach_queue_stores(app, client)
    return True


__all__ = [
    "UnconfiguredQueueClient", "attach_queue_stores", "refuse_unswitched_host", "switch_state",
]

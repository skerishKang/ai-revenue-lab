"""PC 연결 기록의 원본은 큐 DB 하나 — 운영 호스트에서 Chat DB 의 같은 이름 표를 막는다.

대표 결정(12-21) 2단계 첫 조각. 큐는 Chat 마이그레이션을 그대로 적용하므로 Chat DB 에도
같은 이름의 PC 표가 빈 채로 남아 있다. 운영에서 그 표를 읽으면 "연결 없음(0건)" 으로 보여
진짜 원인(큐를 못 봄)이 가려진다. 운영 호스트(호스트 실행이고 로컬 개발이 아님)에서는
그 표를 건드리는 SQL 이 준비되는 순간 기록을 남기고 ``PcStoreMisrouted`` 로 끝낸다.
QueueUnavailable 의 한 종류이므로 받는 쪽은 "확인 실패" 로 답한다. 로컬·시험 구성은
가드를 걸지 않아 지금 그대로다.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Mapping

from .queue_store_proxy import QueueUnavailable

_LOG = logging.getLogger(__name__)

#: 큐 schema.QUEUE_TABLES 와 같은 목록(시험이 두 목록이 같은지 확인한다).
PC_QUEUE_TABLES = (
    "oracle_mesh_dispatch",
    "mesh_device_presence",
    "pc_pairing_codes",
    "pc_device_links",
    "mesh_device_drives",
    "pc_install_tokens",
    "mesh_device_helper_ready",
    "pc_helper_rollout",
    "pc_helper_rollout_outcomes",
    "pc_helper_registration",
    "oracle_mesh_result_attempts",
    "oracle_mesh_page_result",
    "pc_search_cursor",
    "pc_device_keys",
    "pc_device_key_nonces",
    "pc_device_key_failures",
)

# 이름 앞이 다른 스키마(예: 붙인 큐 DB 의 queue_db.)로 한정되면 이 DB 의 표가 아니다.
# 한정이 없거나 main. 이면 이 DB 의 표다.
_TABLE = re.compile(
    r"(?<![\w.])(?:main\s*\.\s*)?[\"`\[]?(" + "|".join(PC_QUEUE_TABLES) + r")(?!\w)",
    re.IGNORECASE,
)
_OPERATION = re.compile(r"\s*([A-Za-z]+)")
_ON = frozenset({"1", "true"})


class PcStoreMisrouted(QueueUnavailable):
    """운영 호스트가 Chat DB 의 PC 연결 표에 닿으려 했다: 0건이 아니라 확인 실패."""

    def __init__(self, table: str, operation: str):
        super().__init__("PC 연결 기록은 큐 저장소에만 있습니다")
        self.table = table
        self.operation = operation


def _flag(environ: Mapping[str, Any], name: str) -> bool:
    value = environ.get(name, "")
    return isinstance(value, str) and value.strip().lower() in _ON


def production_host(environ: Mapping[str, Any]) -> bool:
    """운영 구성: 호스트 실행 플래그가 켜져 있고 로컬 개발 플래그가 꺼져 있다."""
    return _flag(environ, "PADIEM_CHAT_CPYTHON_HOST") and not _flag(environ, "PADIEM_LOCAL_DEV")


def refuse_pc_tables(sql: str) -> None:
    """이 SQL 이 Chat DB 의 PC 연결 표를 건드리면 기록하고 멈춘다."""
    match = _TABLE.search(sql) if isinstance(sql, str) else None
    if match is None:
        return
    head = _OPERATION.match(sql)
    operation = head.group(1).lower() if head else "unknown"
    table = match.group(1).lower()
    # 표 이름과 동작만 남긴다. SQL 본문·값·계정은 남기지 않는다.
    _LOG.warning("pc_store_misrouted table=%s operation=%s", table, operation)
    raise PcStoreMisrouted(table, operation)


def refuse_pc_method(name: str) -> None:
    """큐 안에서만 도는 저장소 메서드를 Chat 쪽에서 부르면 SQL 전에 멈춘다."""
    table = "oracle_mesh_dispatch"
    _LOG.warning("pc_store_misrouted table=%s operation=%s", table, name)
    raise PcStoreMisrouted(table, name)


def install_pc_store_guard(db: Any, environ: Mapping[str, Any]) -> bool:
    """운영 구성이면 이 DB 에 가드를 건다. 건 경우에만 True."""
    if db is None or not production_host(environ):
        return False
    db.statement_guard = refuse_pc_tables
    _LOG.info("pc_store_guard on tables=%d", len(PC_QUEUE_TABLES))
    return True


def pc_tables_live_in_queue(db: Any) -> bool:
    """이 DB 에 가드가 걸려 있으면 PC 표의 원본은 큐다. 묻기 전에 다른 길로 가야 한다."""
    return getattr(db, "statement_guard", None) is refuse_pc_tables


__all__ = [
    "PC_QUEUE_TABLES", "PcStoreMisrouted", "install_pc_store_guard",
    "pc_tables_live_in_queue", "production_host", "refuse_pc_method", "refuse_pc_tables",
]

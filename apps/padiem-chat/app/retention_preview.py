"""Operator CLI for the #9315 retention proposal, using offline snapshots."""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .retention_preview_files import original_totals, pc_file_totals
from .retention_preview_queries import (
    connector_call_total, conversation_totals, delivery_totals, expiry_totals, other_totals,
)


_DAY_WINDOWS = (
    "connector_conversations", "connector_originals", "connector_calls", "deleted_conversations",
    "audit", "deletion_audit", "outbox", "closed_alerts", "byok_usage", "queue_page_results",
    "expired_grace", "pc_outputs",
)
_INPUT_HOURS = "pc_input_orphan_hours"


def _snapshot_uri(path: Path) -> str:
    path = path.resolve(strict=True)
    if not path.is_file() or any(path.with_name(path.name + part).exists() for part in ("-wal", "-shm", "-journal")):
        raise ValueError("standalone SQLite snapshot required")
    # Immutable snapshots need neither a writer lock nor a WAL shared-memory file.
    return path.as_uri() + "?mode=ro&immutable=1"


@contextmanager
def open_snapshots(chat_db: Path, queue_db: Path):
    chat_uri, queue_uri = _snapshot_uri(chat_db), _snapshot_uri(queue_db)
    with closing(sqlite3.connect(chat_uri, uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("ATTACH DATABASE ? AS queue_db", (queue_uri,))
        if not db.execute(
            "SELECT 1 FROM queue_db.sqlite_schema WHERE type='table' AND name='queue_schema_applied'"
        ).fetchone():
            raise ValueError("queue snapshot required")
        yield db


def _read_policy(path: Path) -> dict[str, int]:
    values = json.loads(path.read_text(encoding="utf-8"))
    keys = {f"{window}_days" for window in _DAY_WINDOWS} | {_INPUT_HOURS}
    if not isinstance(values, dict) or values.keys() != keys:
        raise ValueError("invalid retention policy fields")
    if any(type(value) is not int or value < 0 for value in values.values()):
        raise ValueError("invalid retention period")
    return values


def _preview(args, policy, now):
    cutoffs = {window: (now - timedelta(days=policy[f"{window}_days"])).isoformat() for window in _DAY_WINDOWS}
    input_cutoff = (now - timedelta(hours=policy[_INPUT_HOURS])).timestamp()
    with open_snapshots(args.chat_db, args.queue_db) as db:
        result = conversation_totals(db, cutoffs)
        result["connector_calls"] = connector_call_total(db, cutoffs["connector_calls"])
        result.update(expiry_totals(db, cutoffs["expired_grace"]))
        result.update(other_totals(db, cutoffs, now.isoformat()))
        result.update(delivery_totals(db, cutoffs["outbox"]))
        if args.objects_dir is not None:
            result.update(original_totals(db, args.objects_dir, cutoffs))
        if args.pc_dir is not None:
            output_cutoff = datetime.fromisoformat(cutoffs["pc_outputs"]).timestamp()
            result.update(pc_file_totals(db, args.pc_dir, output_cutoff, input_cutoff))
    return {kind: total._asdict() for kind, total in result.items()}


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "인수 형식이 올바르지 않습니다. --help로 사용법을 확인합니다.\n")


def main(argv=None) -> int:
    parser = _Parser(description="자료 보관 기준안의 후보를 오프라인 사본에서 집계합니다.")
    parser.add_argument("--enable", action="store_true", help="이번 실행에서 미리 보기를 켭니다.")
    parser.add_argument("--chat-db", type=Path, help="Chat SQLite 사본")
    parser.add_argument("--queue-db", type=Path, help="큐 SQLite 사본")
    parser.add_argument("--policy", type=Path, help="기간을 담은 JSON 파일")
    parser.add_argument("--objects-dir", type=Path, help="Chat 원문 객체 디렉터리 사본")
    parser.add_argument("--pc-dir", type=Path, help="큐의 PC 출력·입력 디렉터리 사본")
    args = parser.parse_args(argv)
    if not args.enable:
        print("자료 보관 미리 보기 꺼짐")
        return 0
    if args.chat_db is None or args.queue_db is None or args.policy is None:
        parser.error("missing snapshot or policy")
    try:
        report = _preview(args, _read_policy(args.policy), datetime.now(timezone.utc))
    except (OSError, OverflowError, ValueError, sqlite3.Error):
        print("미리 보기 실패. 독립 SQLite 사본과 기준안 설정을 확인합니다.", file=sys.stderr)
        return 1
    print(json.dumps(report, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

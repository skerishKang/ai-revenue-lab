"""#9315: the slow-write journal summary splits a write's time by where it went."""
from __future__ import annotations

from datetime import time
import importlib.util
import json
from pathlib import Path

TOOL = Path(__file__).resolve().parents[1] / "tools" / "sqlite_slow_journal_summary.py"


def _tool():
    spec = importlib.util.spec_from_file_location("sqlite_slow_journal_summary_9315", TOOL)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


LINES = [
    "2026-12-02T19:33:13+09:00 host python[2]: [local] wal_checkpoint busy=0 log=0 checkpointed=0 duration_ms=1",
    "2026-12-02T19:34:23+09:00 host python[1]: sqlite_slow_execute request_id=secret-request-1 "
    "operation=update_padiem_mcp_oauth_clients duration_ms=193 wait_ms=0 lock_ms=0 statement_ms=0 commit_ms=193",
    "2026-12-02T19:34:23+09:00 host python[1]: sqlite_slow_execute request_id=secret-request-2 "
    "operation=update_padiem_mcp_tokens duration_ms=4 wait_ms=169 lock_ms=1 statement_ms=3 commit_ms=0",
    "2026-12-03T04:21:00+09:00 host python[1]: sqlite_slow_execute request_id=secret-request-3 "
    "operation=insert_padiem_mcp_audit duration_ms=900 wait_ms=0 lock_ms=0 statement_ms=1 commit_ms=899 checkpoint=1",
    "2026-12-03T04:21:01+09:00 host python[2]: sqlite_slow_execute request_id=secret-request-4 "
    "operation=batch duration_ms=120 wait_ms=0 statements=2 first=insert_messages lock_ms=100 statement_ms=5 commit_ms=15",
    "2026-12-03T04:22:00+09:00 host python[2]: sqlite_slow_execute request_id=secret-request-5 "
    "operation=select_messages duration_ms=80 query_ms=70 reader_setup_ms=10",
    "2026-12-03T04:23:00+09:00 host python[2]: [local] wal_checkpoint_background reason=size busy=0 "
    "log=300 checkpointed=300 primed=1 checkpoint_ms=700 prime_ms=120",
    "2026-12-03T04:23:05+09:00 host python[1]: sqlite_slow_execute request_id=secret-request-6 "
    "operation=update_conversations duration_ms=60 wait_ms=0 lock_ms=0 statement_ms=0 commit_ms=60",
    "2026-12-03T04:24:00+09:00 host python[2]: [local] wal_checkpoint_background reason=quiet busy=0 "
    "log=12 checkpointed=12 primed=0 checkpoint_ms=90 prime_ms=0",
    "2026-12-03T04:24:05+09:00 host python[1]: sqlite_slow_execute request_id=secret-request-7 "
    "operation=SELECT_*_FROM_x;drop duration_ms=70 wait_ms=0 lock_ms=0 statement_ms=0 commit_ms=70",
    "unrelated line",
]


def test_each_cause_is_summed_apart_and_the_restart_after_a_checkpoint_is_named():
    report = _tool().summarize(LINES, windows=[(time(4, 0), time(5, 0))])
    every = report["all"]
    assert every["writes"] == 6 and every["reads"] == 1 and every["read_ms"] == 80
    parts = every["components_ms"]
    assert parts["commit_checkpoint"] == 899
    # 193 after the idle checkpoint, 15 after the commit that checkpointed, 70
    # after the background checkpoint that did not start the next WAL. The
    # commit after a checkpoint that started the next WAL itself (60) is ordinary.
    assert parts["commit_after_checkpoint"] == 193 + 15 + 70
    assert parts["commit_other"] == 60
    assert parts["wait"] == 169 and parts["lock"] == 1 + 100
    assert every["checkpoint_commits"] == 1
    assert round(sum(every["components_share"].values())) == 100
    window = report["windows"]["04:00-05:00"]
    assert window["writes"] == 4 and window["components_ms"]["commit_checkpoint"] == 899
    background = report["background_checkpoints"]
    assert background == {"count": 2, "busy": 0, "complete": 2, "primed": 1, "total_ms": 790,
                          "max_ms": 700, "prime_ms": 120, "prime_max_ms": 120}
    assert report["idle_checkpoints"]["count"] == 1
    assert set(report["hours"]) == {"2026-12-02 19", "2026-12-03 04"}


def test_the_report_holds_labels_and_numbers_never_request_ids_or_free_text():
    tool = _tool()
    report = tool.summarize(LINES)
    text = tool.render(report) + json.dumps(report)
    assert "secret-request" not in text and "drop" not in text
    assert "other" in report["operations"]
    assert report["operations"]["insert_padiem_mcp_audit"]["checkpoint_commits"] == 1


def test_hours_follow_the_requested_offset():
    from datetime import timedelta

    report = _tool().summarize(LINES[:2], utc_offset=timedelta(0))
    assert list(report["hours"]) == ["2026-12-02 10"]

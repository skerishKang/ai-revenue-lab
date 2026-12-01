"""Bounded cleanup for terminal helper receipts and their matching logs."""
from __future__ import annotations

import json
import logging
import math
from pathlib import Path
import threading
import time

from .helper_attempt_store import _exclusive_file_lock


_LOG = logging.getLogger(__name__)
RETENTION_SECONDS = 7 * 24 * 60 * 60  # tier-limit-keep: 4 디스크 보호, 서버 작업 보관보다 길게
CLEANUP_INTERVAL_SECONDS = 24 * 60 * 60  # tier-limit-keep: 4 청소 주기, 사용자 작업 상한 아님
_TERMINAL = {"done", "failed", "killed"}


def _related_paths(receipt):
    name = receipt.name
    base = name.removesuffix(".attempt.json") if name.endswith(".attempt.json") else receipt.stem
    return (
        receipt,
        receipt.with_name(base + ".log"),
        receipt.with_name(name + ".tmp"),
    )


def _remove(path):
    try:
        path.unlink()
        return 1
    except FileNotFoundError:
        return 0
    except OSError as error:
        _LOG.warning("helper receipt cleanup skipped: %s", type(error).__name__)
        return 0


def cleanup_helper_jobs(directory, *, now=None):
    """Remove only terminal records and logs past the shared seven-day boundary."""
    root = Path(directory)
    if not root.exists():
        return 0
    moment = time.time() if now is None else now
    cutoff = moment - RETENTION_SECONDS
    try:
        with _exclusive_file_lock(root / ".jobs.lock"):
            receipts = set(root.glob("*.attempt.json"))
            receipts.update(root.glob("job_*.json"))
            receipts.update(root.glob("dsp_*.json"))
            removed = 0
            for receipt in sorted(receipts):
                try:
                    record = json.loads(receipt.read_text(encoding="utf-8"))
                except (OSError, ValueError, UnicodeDecodeError):
                    continue
                if not isinstance(record, dict) or record.get("state") not in _TERMINAL:
                    continue
                finished = record.get("finished_at")
                if (isinstance(finished, bool) or not isinstance(finished, (int, float))
                        or not math.isfinite(finished) or finished > cutoff):
                    continue
                for path in _related_paths(receipt):
                    removed += _remove(path)
            return removed
    except OSError as error:
        _LOG.warning("helper receipt cleanup unavailable: %s", type(error).__name__)
        return 0


def schedule_helper_job_cleanup(directory):
    """Clean at helper startup and once daily; failures never stop the helper."""
    if directory is None:
        return None
    stop = threading.Event()

    def run():
        while not stop.is_set():
            try:
                cleanup_helper_jobs(directory)
            except Exception as error:
                _LOG.warning("helper receipt cleanup failed: %s", type(error).__name__)
            if stop.wait(CLEANUP_INTERVAL_SECONDS):
                break

    threading.Thread(target=run, daemon=True, name="helper-job-cleanup").start()
    return stop

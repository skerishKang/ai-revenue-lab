#!/usr/bin/env python3
"""Split the council tests into balanced shards without dropping or repeating a file.

Every tests/test_*.py file found on disk is dealt to exactly one shard,
heaviest first onto the currently lightest shard. Files without a measured
weight (for example a newly added test) still join a shard with the default
weight. An empty shard or any missing/duplicated file is an error.

Usage: python ci_shard_tests.py --shards 3 --shard 1
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
REPO_ROOT = APP_DIR.parents[1]
TESTS_DIR = APP_DIR / "tests"
DEFAULT_SECONDS = 3.0

# Estimated seconds per file in the passing PR #10607 run 52170879351
# (645 tests, 550.41 s); the pytest progress timestamps were split across the
# alphabetical test files by collected test count. A file not listed here
# gets DEFAULT_SECONDS, so a new test always runs without editing this table.
WEIGHTS = {
    "test_261220_feedback_sent_toast.py": 0.5,
    "test_261220_feedback_toast_browser.py": 0.2,
    "test_6046_country_selection.py": 1.2,
    "test_6046_mobile_touch_floor.py": 0.5,
    "test_6065_cinematic_design.py": 2.8,
    "test_6065_country_list_refresh.py": 1.2,
    "test_6065_mobile_header_contract.py": 0.7,
    "test_6065_s1_header_skin.py": 1.0,
    "test_6065_s2_card_archive.py": 1.2,
    "test_6065_s3_editor_skin.py": 1.2,
    "test_6065_s4_auth_archive.py": 1.0,
    "test_6065_s5_readback_rules.py": 4.1,
    "test_6127_auth_status_unavailable.py": 6.8,
    "test_7575_batch1.py": 21.2,
    "test_7575_batch2_layout.py": 7.6,
    "test_7575_batch3.py": 2.5,
    "test_7575_batch3_layout.py": 3.4,
    "test_7575_batch4.py": 3.4,
    "test_8778_design_fix1.py": 5.9,
    "test_8778_design_fix2.py": 12.2,
    "test_8778_design_fix3.py": 21.6,
    "test_8778_design_fix4.py": 19.8,
    "test_8824.py": 3.6,
    "test_9554_feedback_widget.py": 1.8,
    "test_activity_book_period.py": 1.8,
    "test_app_structure.py": 14.4,
    "test_book_persistence.py": 12.6,
    "test_council_cache_versioning.py": 18.0,
    "test_council_design_fixes_1220b.py": 7.2,
    "test_council_design_fixes_1222.py": 10.8,
    "test_council_document_export.py": 10.8,
    "test_council_firstuse_fixes_1221.py": 3.5,
    "test_council_firstuse_fixes_1222.py": 6.9,
    "test_council_home_nav_search.py": 6.9,
    "test_council_meeting_tabs_1228.py": 8.6,
    "test_council_mobile_fixes_1220.py": 5.2,
    "test_council_offtopic_notice_1222.py": 13.8,
    "test_council_pc_import_reference.py": 8.6,
    "test_council_pc_save_binary.py": 5.2,
    "test_council_pc_streaming.py": 10.4,
    "test_council_polish_1226.py": 29.7,
    "test_council_round_fixes_1224.py": 42.7,
    "test_council_single_login_1222.py": 35.7,
    "test_council_sns_roster_1227.py": 26.4,
    "test_council_sns_three_1227.py": 19.5,
    "test_council_storage_ui.py": 14.7,
    "test_council_tablet_1226.py": 29.5,
    "test_council_text_guide_1226.py": 24.6,
    "test_council_tier_selection_261105.py": 4.9,
    "test_council_trash_arrow_1220.py": 5.7,
    "test_council_uiux_fixes_1225.py": 28.5,
    "test_entry_session_and_selection.py": 4.2,
    "test_meeting_archive_reopen_261102.py": 2.1,
    "test_mobile_legibility_261102.py": 3.8,
    "test_module_harness.py": 6.3,
    "test_prompt_contract.py": 2.1,
}


class ShardError(Exception):
    pass


def discover(test_dir: Path = TESTS_DIR) -> list[Path]:
    files = sorted(path for path in Path(test_dir).glob("test_*.py") if path.is_file())
    if not files:
        raise ShardError("COUNCIL_SHARD_NO_TEST_FILES")
    return files


def plan(files: list[Path], shards: int, weights: dict[str, float] = WEIGHTS,
         default: float = DEFAULT_SECONDS) -> tuple[list[list[Path]], list[float]]:
    files = [Path(path) for path in files]
    if shards < 1:
        raise ShardError("COUNCIL_SHARD_COUNT_INVALID")
    if not files:
        raise ShardError("COUNCIL_SHARD_NO_TEST_FILES")
    if len({path.name for path in files}) != len(files):
        raise ShardError("COUNCIL_SHARD_DUPLICATE_FILE")
    weight = {path.name: weights.get(path.name, default) for path in files}
    buckets: list[list[Path]] = [[] for _ in range(shards)]
    loads = [0.0] * shards
    for path in sorted(files, key=lambda item: (-weight[item.name], item.name)):
        index = min(range(shards), key=lambda i: (loads[i], i))
        buckets[index].append(path)
        loads[index] += weight[path.name]
    flat = [path.name for bucket in buckets for path in bucket]
    if len(flat) != len(files) or sorted(flat) != sorted(path.name for path in files):
        raise ShardError("COUNCIL_SHARD_NOT_EXACTLY_ONCE")
    if any(not bucket for bucket in buckets):
        raise ShardError("COUNCIL_SHARD_EMPTY")
    buckets = [sorted(bucket, key=lambda path: path.name) for bucket in buckets]
    return buckets, loads


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--shards", type=int, default=3)
    parser.add_argument("--shard", type=int, required=True, help="1-based shard number")
    args = parser.parse_args(argv)
    try:
        if not 1 <= args.shard <= args.shards:
            raise ShardError("COUNCIL_SHARD_INDEX_INVALID")
        buckets, loads = plan(discover(), args.shards)
    except ShardError as error:
        print(str(error), file=sys.stderr)
        return 1
    for index, (bucket, load) in enumerate(zip(buckets, loads), start=1):
        print(f"COUNCIL_SHARD_PLAN shard={index}/{args.shards} files={len(bucket)} "
              f"estimated_seconds={load:.1f}", file=sys.stderr)
    for path in buckets[args.shard - 1]:
        print(path.resolve().relative_to(REPO_ROOT).as_posix())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

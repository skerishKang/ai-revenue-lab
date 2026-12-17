#!/usr/bin/env python3
"""Time-balanced, exactly-once split of the B62 Chat full pytest files.

The job used to deal the sorted test files round-robin. That keeps the file
counts equal but not the time: a handful of files hold most of the slow tests
(one file alone runs about 145 s), so whichever shard drew them ran minutes
longer than the others, and adding one test file reshuffled every later file.

This script reads the same sorted list on stdin, weighs each file with the
measured seconds in b62_chat_pytest_shard_weights.json (a file with no
measured entry gets the measured per-file default), and deals the files
longest-first, each to the currently lightest shard (ties: lower shard).
Before it prints the requested shard it checks that every input file landed in
exactly one shard and that no shard is empty; otherwise it exits non-zero.
The requested shard keeps the input order.

Usage: find tests -name 'test_*.py' -type f | LC_ALL=C sort \\
         | python3 b62_chat_pytest_shards.py --shards 4 --shard 1
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

WEIGHTS = Path(__file__).with_name("b62_chat_pytest_shard_weights.json")


class ShardError(Exception):
    pass


def load_weights(path: Path = WEIGHTS) -> tuple[int, dict[str, int]]:
    """Per-file default and measured extra time, in whole milliseconds."""

    data = json.loads(path.read_text(encoding="utf-8"))
    default = round(float(data["default_seconds"]) * 1000)
    extra = {str(name): round(float(seconds) * 1000)
             for name, seconds in data["measured_extra_seconds"].items()}
    if default <= 0 or any(value < 0 for value in extra.values()):
        raise ShardError("B62_CHAT_SHARD_WEIGHTS_INVALID")
    return default, extra


def plan(files: list[str], shards: int, default: int, extra: dict[str, int]) -> tuple[list[list[str]], list[int]]:
    """Every file in exactly one shard, heaviest first onto the lightest shard."""

    if shards < 1:
        raise ShardError("B62_CHAT_SHARD_COUNT_INVALID")
    if not files or any(not name for name in files):
        raise ShardError("B62_CHAT_SHARD_INPUT_EMPTY")
    if len(set(files)) != len(files):
        raise ShardError("B62_CHAT_SHARD_INPUT_DUPLICATE")
    weight = {name: default + extra.get(name, 0) for name in files}
    loads = [0] * shards
    owner: dict[str, int] = {}
    for name in sorted(files, key=lambda item: (-weight[item], item)):
        shard = min(range(shards), key=lambda index: (loads[index], index))
        owner[name] = shard
        loads[shard] += weight[name]
    buckets = [[name for name in files if owner[name] == index] for index in range(shards)]
    dealt = [name for bucket in buckets for name in bucket]
    if len(dealt) != len(files) or set(dealt) != set(files):
        raise ShardError("B62_CHAT_SHARD_NOT_EXACTLY_ONCE")
    if any(not bucket for bucket in buckets):
        raise ShardError("B62_CHAT_SHARD_EMPTY")
    return buckets, loads


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--shards", type=int, required=True)
    parser.add_argument("--shard", type=int, required=True, help="1-based shard number")
    parser.add_argument("--weights", type=Path, default=WEIGHTS)
    args = parser.parse_args(argv)
    try:
        if not 1 <= args.shard <= args.shards:
            raise ShardError("B62_CHAT_SHARD_INDEX_INVALID")
        files = [line.strip() for line in sys.stdin.read().splitlines() if line.strip()]
        default, extra = load_weights(args.weights)
        buckets, loads = plan(files, args.shards, default, extra)
    except ShardError as error:
        print(str(error), file=sys.stderr)
        return 1
    for index, (bucket, load) in enumerate(zip(buckets, loads), start=1):
        print(f"B62_CHAT_SHARD_PLAN shard={index}/{args.shards} files={len(bucket)} "
              f"estimated_seconds={load / 1000:.0f}", file=sys.stderr)
    print("B62_CHAT_SHARD_EXACTLY_ONCE=PASS", file=sys.stderr)
    sys.stdout.write("".join(name + "\n" for name in buckets[args.shard - 1]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

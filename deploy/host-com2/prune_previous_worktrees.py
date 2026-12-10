#!/usr/bin/env python3
"""Keep only the newest rollback worktrees after a successful deployment.

The release currently rolling out is never a removal candidate. The script
touches only directories inside the configured previous root and never follows a
link. The rule itself lives in prune_deploy_copies.py, which the deploy script
calls directly (one record line for every kind of copy, and the services' live
links are protected too); this file keeps the older entry point and its API.
"""
from __future__ import annotations

import argparse
import importlib.util
import sys
from pathlib import Path

KEEP = 5  # tier-limit-keep: 4 디스크 보호: 롤백용 이전 버전 보관 상한, 배포 스크립트 기본값과 같다(#9696)


def _engine():
    path = Path(__file__).resolve().with_name("prune_deploy_copies.py")
    spec = importlib.util.spec_from_file_location("prune_deploy_copies", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def prune(root: Path, protected: str = "", keep: int = KEEP) -> int:
    engine = _engine()
    root = Path(root)
    target = engine.Target("previous", str(root), str(root.parent), keep)
    report = engine.prune([target], [protected] if protected else [], strict=False)
    return report.removed_total


def main() -> int:
    parser = argparse.ArgumentParser(description="Keep the newest rollback worktrees.")
    parser.add_argument("previous_dir")
    parser.add_argument("protected_sha", nargs="?", default="")
    parser.add_argument("keep", nargs="?", type=int, default=KEEP)
    args = parser.parse_args()
    root = Path(args.previous_dir)
    if not root.is_dir():
        print(f"PREVIOUS_ROOT=MISSING {root}", file=sys.stderr)
        return 1
    removed = prune(root, args.protected_sha, args.keep)
    print(f"PREVIOUS_PRUNED={removed}")
    print(f"PREVIOUS_KEPT={args.keep}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

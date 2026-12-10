#!/usr/bin/env python3
"""Bound the per-release copies a COM2 deploy leaves behind (#9696).

Every successful deploy mirrors the release into <deploy>/src/<sha>, the Oracle
mesh executor into <executor>/src/<sha>, and keeps the release it replaced as a
rollback worktree <deploy>/previous/<sha>. Nothing ever removed them, so the work
folder filled the disk. This helper runs once, after a deploy has succeeded, and
keeps the newest N copies of each kind.

Never removed, whatever their age:
  * a SHA named with --protect: the release this run deployed and the release it
    replaced (the rollback target);
  * a SHA a live service link resolves into. --live names the service paths; the
    helper reads the links themselves (and, for a plain directory, the links
    directly inside it), so a service that was not redeployed and still runs an
    older mirror keeps it.
Protected copies count toward N: the newest copies fill the rest of the N places.

Never done:
  * following a symbolic link. A link entry is left alone and only counted, and a
    link inside a removed copy is unlinked, never entered;
  * touching a path outside the folder named for the target (--target WITHIN). The
    run stops before it deletes anything, for every target;
  * touching a name that is not a full 40-hex commit id (the staging scratch
    folders and anything an operator put there stay).

A copy is renamed to .removing-<name>-<pid> before it is deleted, so a run that is
killed half way never leaves a half-empty folder that still looks like a finished
mirror. The next run sweeps what a killed run left.

Prints one record line, COPY_PRUNE=PASS|DRYRUN|PARTIAL|ABORT removed=N freed_bytes=B ...
(a dry run says would_remove=N would_free_bytes=B instead and deletes nothing)
Exit 0 pass or dry run, 1 some copy could not be removed, 2 the run stopped.
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import stat
import sys

SHA_NAME = re.compile(r"[0-9a-f]{40}")
LEFTOVER = ".removing-"


class Abort(Exception):
    """The run stops here, before anything is deleted."""

    def __init__(self, reason: str, target: str = "") -> None:
        super().__init__(reason)
        self.reason = reason
        self.target = target


class Target:
    """One folder of per-release copies, the folder it must stay inside, and how many to keep."""

    def __init__(self, label: str, root: str, within: str, keep: object) -> None:
        self.label = label
        self.root = os.fspath(root)
        self.within = os.fspath(within)
        self.keep = keep


class Report:
    def __init__(self, dry_run: bool) -> None:
        self.dry_run = dry_run
        self.removed: dict = {}
        self.freed = 0
        self.swept = 0
        self.links = 0
        self.failed = 0

    @property
    def removed_total(self) -> int:
        return sum(self.removed.values())


def below(child: str, parent: str) -> bool:
    """True when child is strictly inside parent. Both are already resolved paths."""
    inner = os.path.normcase(child)
    outer = os.path.normcase(parent).rstrip("\\/")
    return inner.startswith(outer + os.sep)


def resolve_target(target: Target) -> object:
    """The resolved root of a target, or None when there is nothing to prune."""
    if not target.root.strip() or not target.within.strip():
        raise Abort("INVALID_TARGET", target.label)
    try:
        keep = int(str(target.keep).strip())
    except ValueError:
        raise Abort("INVALID_KEEP", target.label)
    if keep < 1:
        raise Abort("INVALID_KEEP", target.label)
    target.keep = keep
    if not os.path.lexists(target.root):
        return None
    if os.path.islink(target.root):
        raise Abort("ROOT_IS_LINK", target.label)
    if not os.path.isdir(target.root):
        raise Abort("ROOT_NOT_DIRECTORY", target.label)
    root = os.path.realpath(target.root)
    if not below(root, os.path.realpath(target.within)):
        raise Abort("OUTSIDE_DEPLOY_DIR", target.label)
    return root


def link_targets(path: str):
    """Where a service path really points: itself, and each link directly inside a plain directory."""
    if not path or not os.path.lexists(path):
        return
    yield os.path.realpath(path)
    if os.path.isdir(path) and not os.path.islink(path):
        try:
            with os.scandir(path) as entries:
                found = sorted(entry.path for entry in entries if entry.is_symlink())
        except OSError:
            raise Abort("LIVE_PATH_UNREADABLE")
        for link in found:
            yield os.path.realpath(link)


def live_names(paths, roots) -> set:
    names = set()
    for path in paths:
        for resolved in link_targets(path):
            for root in roots:
                if below(resolved, root):
                    names.add(resolved[len(root) + 1:].split(os.sep, 1)[0])
    return names


def scan(root: str, strict: bool):
    """(newest-first [(mtime, name)], leftover names, link entries) of one root."""
    copies, leftovers, links = [], [], 0
    try:
        with os.scandir(root) as entries:
            for entry in entries:
                if entry.is_symlink():
                    links += 1
                elif not entry.is_dir(follow_symlinks=False):
                    continue
                elif entry.name.startswith(LEFTOVER):
                    leftovers.append(entry.name)
                elif not strict or SHA_NAME.fullmatch(entry.name):
                    copies.append((entry.stat(follow_symlinks=False).st_mtime_ns, entry.name))
    except OSError:
        raise Abort("ROOT_UNREADABLE")
    copies.sort(reverse=True)
    return copies, sorted(leftovers), links


def tree_bytes(path: str) -> int:
    """Apparent size of the regular files below path. Links are never entered."""
    total, pending = 0, [path]
    while pending:
        try:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    if entry.is_dir(follow_symlinks=False):
                        pending.append(entry.path)
                    elif entry.is_file(follow_symlinks=False):
                        total += entry.stat(follow_symlinks=False).st_size
        except OSError:
            continue
    return total


def remove_tree(root: str, name: str, rename: bool, report: Report, warn) -> bool:
    path = os.path.join(root, name)
    try:
        if not stat.S_ISDIR(os.lstat(path).st_mode):
            raise OSError("not a real directory")
        size = tree_bytes(path)
        if report.dry_run:
            report.freed += size
            return True
        doomed = path
        if rename:
            doomed = os.path.join(root, "%s%s-%d" % (LEFTOVER, name, os.getpid()))
            os.rename(path, doomed)
        shutil.rmtree(doomed)
    except OSError as error:
        report.failed += 1
        warn("COPY_PRUNE_FAILED %s %s" % (name, error.__class__.__name__))
        return False
    report.freed += size
    return True


def prune(targets, protect=(), live=(), dry_run=False, strict=True, say=None, warn=None) -> Report:
    """Run the retention rule over every target. Raises Abort before any deletion."""
    say = say or (lambda text: None)
    warn = warn or (lambda text: print(text, file=sys.stderr))
    report = Report(dry_run)
    protected = set()
    for name in protect:
        if not name:
            continue
        if strict and not SHA_NAME.fullmatch(name):
            raise Abort("INVALID_PROTECT")
        protected.add(name)
    roots = {target.label: resolve_target(target) for target in targets}
    protected |= live_names(live, [root for root in roots.values() if root])
    plans = []
    for target in targets:
        root = roots[target.label]
        if root is None:
            continue
        copies, leftovers, links = scan(root, strict)
        report.links += links
        held = [item for item in copies if item[1] in protected]
        rest = [item for item in copies if item[1] not in protected]
        places = max(target.keep - len(held), 0)
        plans.append((target.label, root, [name for _, name in rest[places:]], leftovers))
    for label, root, doomed, leftovers in plans:
        report.removed[label] = 0
        for name in doomed:
            if remove_tree(root, name, True, report, warn):
                report.removed[label] += 1
                say("COPY_PRUNE_REMOVE %s %s" % (label, name))
        for name in leftovers:
            if remove_tree(root, name, False, report, warn):
                report.swept += 1
    return report


def record(status: str, report: Report, keeps: str, stop: object = None) -> str:
    parts = ["COPY_PRUNE=" + status]
    if stop is not None:
        parts += ["reason=" + stop.reason, "target=" + (stop.target or "-")]
    # A dry run says what it would do, in words that cannot be read as done.
    removed, freed = ("would_remove", "would_free_bytes") if report.dry_run else ("removed", "freed_bytes")
    parts += ["%s=%d" % (removed, report.removed_total), "%s=%d" % (freed, report.freed)]
    parts += ["%s_%s=%d" % (removed, label, count) for label, count in report.removed.items()]
    parts += ["swept=%d" % report.swept, "links_skipped=%d" % report.links,
              "failed=%d" % report.failed, "keep=" + keeps]
    return " ".join(parts)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Keep the newest per-release copies; see the module text.")
    parser.add_argument("--target", nargs=4, action="append", default=[],
                        metavar=("LABEL", "ROOT", "WITHIN", "KEEP"),
                        help="a folder of <sha> copies, the folder it must stay inside, copies to keep")
    parser.add_argument("--protect", action="append", default=[], help="a SHA that is never removed")
    parser.add_argument("--live", action="append", default=[],
                        help="a service path whose links name the copies it runs")
    parser.add_argument("--dry-run", action="store_true", help="report only, delete nothing")
    parser.add_argument("--verbose", action="store_true", help="name every copy on stderr")
    args = parser.parse_args(argv)
    say = (lambda text: print(text, file=sys.stderr)) if args.verbose else None
    targets = [Target(*item) for item in args.target]
    keeps = ",".join("%s:%s" % (item[0], item[3]) for item in args.target)
    try:
        report = prune(targets, args.protect, args.live, args.dry_run, True, say)
    except Abort as stop:
        print(record("ABORT", Report(args.dry_run), keeps, stop))
        return 2
    if report.failed:
        print(record("PARTIAL", report, keeps))
        return 1
    print(record("DRYRUN" if args.dry_run else "PASS", report, keeps))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

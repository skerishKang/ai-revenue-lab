"""#9103. Run with --list for the file:line/reason inventory or --prune after migration.

The TSV stores a path fingerprint, original line, reason and expression fingerprint.
This keeps source literals out of the inventory. Position is diagnostic only: moving
a line is harmless; adding a second copy consumes a second allowance.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
from pathlib import Path
import subprocess

from tier_limit_scan import python_findings, text_findings

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ".github/ci/tier_limit_allowlist.tsv"
TABLES = {
    "packages/padiem-ai-core/padiem_ai_core/pc_tool_limits.py",
    "packages/padiem-ai-core/padiem_ai_core/tier_limits.py",
}
SKIP = {"test", "tests", "__tests__", "fixtures", "node_modules", "vendor", "dist", "docs"}
EXTENSIONS = {".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".json", ".kt", ".swift"}


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT, timeout=120)


def fingerprint(value):
    return sha256(value.encode()).hexdigest()[:20]


def source_paths():
    for item in git("ls-files", "-z", "--", "apps", "packages").decode().split("\0"):
        path = Path(item)
        if (path.suffix not in EXTENSIONS or item in TABLES or SKIP.intersection(path.parts)
                or path.name in {"package-lock.json", "tsconfig.json"}
                or path.name.startswith("test_") or ".test." in path.name or ".spec." in path.name):
            continue
        if (ROOT / path).is_file():
            yield item


def inventory():
    found = defaultdict(list)
    for path in source_paths():
        file_id = fingerprint(path)
        source = (ROOT / path).read_text(encoding="utf-8-sig")
        scan = python_findings if path.endswith(".py") else text_findings
        for line, reason, expression in scan(source):
            key = file_id, reason, fingerprint(expression)
            found[key].append((path, line))
    return found


def parse_manifest(lines):
    result = defaultdict(list)
    for row in lines.splitlines():
        file_id, line, reason, expr = row.split("\t")
        result[file_id, reason, expr].append(int(line))
    return result


def render(allowed):
    return "".join(sorted(
        f"{file_id}\t{line}\t{reason}\t{expr}\n"
        for (file_id, reason, expr), lines in allowed.items() for line in lines
    ))


def check_base(base, manifest):
    # ls-tree must succeed even when introducing the file for the first time.
    if git("ls-tree", base, "--", MANIFEST):
        previous = git("show", f"{base}:{MANIFEST}").decode()
        if Counter(manifest.splitlines()) - Counter(previous.splitlines()):
            raise SystemExit("The tier limit allowlist can only shrink.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--list", action="store_true")
    group.add_argument("--prune", action="store_true")
    parser.add_argument("--base", help="PR base commit for the append guard")
    options = parser.parse_args()
    manifest_path = ROOT / MANIFEST
    contents = manifest_path.read_text(encoding="ascii")
    if options.base:
        check_base(options.base, contents)
    allowed = parse_manifest(contents)
    found = inventory()
    if options.list:
        for (_, reason, _), sites in found.items():
            for path, line in sites:
                print(f"{path}:{line}\t{reason}")
        return
    new = [
        f"{path}:{line} ({key[1]})"
        for key, sites in found.items() for path, line in sites[len(allowed.get(key, ())):]
    ]
    if new:
        raise SystemExit("New numeric bounds: use tier limits or tier-limit-keep: N reason.\n"
                         "N is the reason the number stays (#9097):\n"
                         "  1 보안\n  2 중복 방지\n  3 받는 쪽 한계\n"
                         "  4 물리 보호\n  5 회원 등급 값\n  6 익명 남용 방지\n"
                         + "\n".join(new))
    remaining = {key: allowed[key][:len(sites)] for key, sites in found.items()}
    updated = render(remaining)
    if updated != contents:
        if not options.prune:
            raise SystemExit("Remove stale allowances with tier_limit_guard.py --prune.")
        manifest_path.write_bytes(updated.encode("ascii"))
    print(f"Tier limit allowlist: {sum(map(len, allowed.values()))} -> {sum(map(len, remaining.values()))}")


if __name__ == "__main__":
    main()

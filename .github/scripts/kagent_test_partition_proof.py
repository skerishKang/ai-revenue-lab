"""Prove the split KAgent CI suites cover every discovered test exactly once.

This is a read-only check: it discovers unittest cases and derives the pytest
selection, but it never executes a test. It fails closed unless:

* the unittest job's three internal groups are a complete, disjoint multiset
  partition of ordinary unittest discovery;
* the pytest-style job selects exactly the declared test functions that
  unittest discovery cannot collect;
* no test function is both unittest-collected and pytest-selected, and no
  declared test function is missing from both suites.

The proof runs as its own lightweight job so the evidence for the split is
independent of either test job's execution result.
"""

from __future__ import annotations

import os
import sys
from collections import Counter
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS.parents[1]
APP_ROOT = REPO_ROOT / "apps" / "korean-ai-code-agent"
TESTS_DIR = APP_ROOT / "tests"

sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(APP_ROOT / "src"))

import kagent_parallel_contract_tests as parallel  # noqa: E402
import kagent_pytest_style_contract_tests as pytest_style  # noqa: E402


def _fail(message: str) -> None:
    print(f"KAGENT_TEST_PARTITION_PROOF_FAIL {message}", file=sys.stderr)
    raise SystemExit(2)


def _case_identity(case) -> tuple[str, tuple[str | None, str]]:
    parts = case.id().split(".")
    if len(parts) == 2:
        return parts[0], (None, parts[1])
    return parts[0], (parts[-2], parts[-1])


def _selected_identities(
    args: list[str],
    declared: dict[str, set[tuple[str | None, str]]],
    collected: dict[str, set[tuple[str | None, str]]],
) -> list[tuple[str, tuple[str | None, str]]]:
    selected: list[tuple[str, tuple[str | None, str]]] = []
    for arg in args:
        if "::" in arg:
            path_part, node = arg.split("::", 1)
            module = Path(path_part).stem
            have = collected.get(module, set())
            node_parts = node.split("::")
            if len(node_parts) == 2:
                wanted = (node_parts[0], node_parts[1])
                candidates = [wanted] if wanted in declared.get(module, set()) else []
            else:
                candidates = [
                    identity
                    for identity in declared.get(module, set())
                    if identity[1] == node
                ]
            candidates = [identity for identity in candidates if identity not in have]
            if len(candidates) != 1:
                _fail(
                    f"ambiguous_or_missing_pytest_target target={arg} "
                    f"candidates={len(candidates)}"
                )
            selected.append((module, candidates[0]))
        else:
            module = Path(arg).stem
            if collected.get(module):
                _fail(f"whole_file_pytest_target_overlaps_unittest module={module}")
            identities = declared.get(module)
            if not identities:
                _fail(f"pytest_target_has_no_declared_tests target={arg}")
            for identity in sorted(identities):
                selected.append((module, identity))
    return selected


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")

    os.chdir(APP_ROOT)

    discovered = parallel._discover()
    if not discovered:
        _fail("unittest_discovery_empty")
    groups = {group: parallel._select(discovered, group) for group in parallel._GROUPS}
    if any(not tests for tests in groups.values()):
        _fail("unittest_internal_group_empty")
    if sum(len(tests) for tests in groups.values()) != len(discovered):
        _fail("unittest_internal_count_mismatch")
    discovered_ids = Counter(case.id() for case in discovered)
    grouped_ids = Counter(
        case.id() for tests in groups.values() for case in tests
    )
    if discovered_ids != grouped_ids:
        _fail("unittest_internal_id_mismatch")

    import_failures = pytest_style._import_failures()
    if import_failures:
        _fail("unittest_import_failures=" + ",".join(import_failures[:20]))

    collected, collected_total = pytest_style._collected_identities()
    if collected_total != len(discovered):
        _fail(
            f"unittest_baseline_mismatch discovered={len(discovered)} "
            f"collected={collected_total}"
        )

    declared: dict[str, set[tuple[str | None, str]]] = {}
    for path in sorted(TESTS_DIR.glob(pytest_style.PATTERN)):
        identities = pytest_style._declared_test_functions(path)
        if len(identities) != len(set(identities)):
            _fail(f"duplicate_declared_identity module={path.stem}")
        if identities:
            declared[path.stem] = set(identities)

    expected_pytest = {
        (module, identity)
        for module, identities in declared.items()
        for identity in identities
        if identity not in collected.get(module, set())
    }
    args, _notes = pytest_style._select()
    selected_list = _selected_identities(args, declared, collected)
    selected = Counter(selected_list)
    if selected != Counter(expected_pytest):
        missing = sorted(set(expected_pytest) - set(selected))
        extra = sorted(set(selected) - set(expected_pytest))
        duplicated = sorted(key for key, count in selected.items() if count > 1)
        _fail(
            f"pytest_selection_mismatch missing={len(missing)} "
            f"extra={len(extra)} duplicated={len(duplicated)}"
        )

    if len(args) != len(set(args)):
        _fail("duplicate_pytest_target_argument")

    all_declared = {
        (module, identity)
        for module, identities in declared.items()
        for identity in identities
    }
    unittest_covered = {
        (module, identity)
        for module, identities in declared.items()
        for identity in identities
        if identity in collected.get(module, set())
    }
    pytest_covered = set(expected_pytest)
    overlap = unittest_covered & pytest_covered
    missing = all_declared - (unittest_covered | pytest_covered)
    if overlap or missing:
        _fail(
            f"combined_partition_mismatch overlap={len(overlap)} "
            f"missing={len(missing)}"
        )

    unittest_files = sorted({case.id().split(".", 1)[0] for case in discovered})
    pytest_files = sorted({arg.split("::", 1)[0].removeprefix("tests/") for arg in args})
    pytest_modules = sorted({Path(arg.split("::", 1)[0]).stem for arg in args})

    print(
        "KAGENT_TEST_PARTITION_PROOF_PASS "
        f"test_files={len(declared)} "
        f"declared_functions={len(all_declared)} "
        f"unittest_cases={len(discovered)} "
        f"unittest_groups={len(groups)} "
        f"pytest_targets={len(args)} "
        f"unittest_modules={len(unittest_files)} "
        f"pytest_modules={len(pytest_modules)} "
        f"pytest_source_files={len(pytest_files)}",
        flush=True,
    )
    for group in parallel._GROUPS:
        print(
            f"KAGENT_PARTITION_UNITTEST_GROUP group={group} "
            f"cases={len(groups[group])} digest={parallel._digest(groups[group])}",
            flush=True,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

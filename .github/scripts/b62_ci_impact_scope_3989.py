#!/usr/bin/env python3
"""Fail-closed B62 change-impact classification for CI lanes.

Exact static-only edits select static JavaScript parse and DOM/origin/privacy
audits, with separate path-scoped browser QA; unchanged Python/Worker/Core
regression and vendoring jobs are skipped. Chat tests-tree edits -- test
modules, helpers those tests import, and plain docs -- run exactly the affected
modules; a helper nothing imports or conftest.py falls back to the full suite.
B14-only edits retain Chat pytest and Worker packaging but skip unchanged real
Worker boots; source/runtime changes retain their full applicable gates.
Changes to package paths the Chat app imports (padiem-ai-core modules proved
in its import closure, padiem-control-plane, padiem-auth-verify, the Engine
client and the kagent adapter) select the full Chat suite and the focused
Core tests covering the affected modules; docs/test-only edits there do not.
Pull requests that touch no Chat path (complete, count-proven list) get the
unrelated scope and run no Chat lane. Unknown event/API/changes => full.
"""
from __future__ import annotations

import ast
import functools
import json
import os
from pathlib import Path
import re
import sys
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ci_core_import_scope import (  # noqa: E402
    core_affected_plan,
    core_change_touches_product,
    core_focused_plan,
)
from b62_chat_pr_paths import chat_pr_unrelated  # noqa: E402
from b62_css_token_scope import (  # noqa: E402
    css_token_proof,
    is_css_token_evidence_change,
    token_test_modules,
)

REPO_ROOT = Path(__file__).resolve().parents[2]

MAX_FILES = 100
FULL = "full"
CHAT_ONLY = "chat_only"
STATIC_ONLY = "static_only"
UI_MIXED = "ui_mixed"
CSS_TOKEN_ONLY = "css_token_only"
TESTS_ONLY = "tests_only"
B14_ONLY = "b14_only"
B14_TESTS_ONLY = "b14_tests_only"
CORE_FOCUSED_ONLY = "core_focused_only"
# The workflow runs on every ready PR so the Chat merge gate always reports.
# A PR that touches no Chat path gets this scope and every Chat lane skips.
UNRELATED = "unrelated"
B14_ATTEMPT_ONLY = "b14_attempt_only"
# B14 pilot fallback/retry/routing policy sources. A change here (or to the
# direct B14 test modules) can alter the Chat-side B14 attempt contract, so it
# selects the existing focused B14 attempt-policy lane.
B14_ATTEMPT_POLICY_PATHS = frozenset({
    "apps/korean-ai-platform/app/pilot/router_core.py",
    "apps/korean-ai-platform/app/pilot/gateway.py",
    "apps/korean-ai-platform/app/pilot/stream_gateway.py",
    "apps/korean-ai-platform/app/pilot/prestream_retry.py",
    "apps/korean-ai-platform/app/pilot/platform.py",
    "apps/korean-ai-platform/app/pilot/errors.py",
    "apps/korean-ai-platform/app/pilot/tier_fallback.py",
})
_B14_TEST_MODULE = re.compile(r"apps/korean-ai-platform/tests/test_[^/]+\.py")

# #4459: source-invariant static UI and changed pytest modules. Run every
# changed test in the UI-mixed job; no deploy/auth/Worker/CI script ever qualifies.
UI_MIXED_MAX_FILES = 25
# #7865: runtime/safety bound only, not a per-module test-count rule. The job
# runs the discovered modules with a 20-minute timeout; over the cap the
# discovery fails closed to the full Chat suite. Raised 400 -> 450 because the
# real UI-contract scanner reached 401 valid modules with #7865's new test.
# Raised 520 -> 640 when main reached the old cap exactly (#8742/#8749).
# Raised 640 -> 800 when main reached 90% (577 modules, 11-28)
# Raised 800 -> 900 when main reached 720/800 (90%) and #9758's phone device-list
# test (executes static/claw-local-handoff.js) brought it to 721 (12-18).
UI_CONTRACT_MAX_MODULES = 900
_UI_MIXED_STATIC = re.compile(
    r"apps/padiem-chat/static/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+\.(?:css|html|js)"
)
_UI_MIXED_TEST = re.compile(r"apps/padiem-chat/tests/test_[A-Za-z0-9_]+\.py")
# #7186: a flat member of Chat's tests tree or the _support package: a test module, an imported helper
# or plain documentation. A helper is not runnable on its own, so the changed
# set is covered by the flat tests that import it. A doc's filename carries no
# import contract, so it does not have to be an ASCII identifier.
_TESTS_TREE_PY = re.compile(r"apps/padiem-chat/tests/(?:_support/(?:[A-Za-z0-9_]+/)*)?[A-Za-z0-9_]+\.py")
_TESTS_TREE_DOC = re.compile(r"apps/padiem-chat/tests/[^/\\]+\.md")
_TESTS_TREE_CONFTEST = "apps/padiem-chat/tests/conftest.py"
# Indirect staging/E2E consumers belong to the existing nightly/manual full
# regression. Match filename tokens, not substrings (e.g. "test_restaging").
_DEFERRED_CONSUMER = re.compile(r"_(?:staging|e2e)(?:_|\.py$)")
_TESTS_ONLY_MANIFEST_GUARD = "tests/test_5002_model_path_classification.py"


def _is_static_segment(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, str) \
        and node.value.strip().strip("/\\") == "static"


def _references_static_source(tree: ast.AST) -> bool:
    """True when a test module reads a path that includes the static root.

    Detects the three shapes the repository actually uses:
    ``ROOT / "static" / "app.js"``, ``Path("static")`` / ``os.path.join(..., "static", ...)``,
    and literal paths such as ``"static/index.html"`` or ``.../static/app.js``.
    """
    for node in ast.walk(tree):
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            if _is_static_segment(node.left) or _is_static_segment(node.right):
                return True
        elif isinstance(node, ast.Call):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else (
                func.id if isinstance(func, ast.Name) else "")
            if name in {"join", "Path", "PurePath"} and any(
                    _is_static_segment(argument) for argument in node.args):
                return True
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            value = node.value
            if (value.startswith(("static/", "static\\"))
                    or "/static/" in value or "\\static\\" in value):
                return True
    return False


def _static_reading_helpers(tests_dir: Path) -> tuple[str, ...]:
    """Non-test files under tests/ whose own source reads a path under static/.

    A pytest module can read a shipped static file THROUGH one of these
    helpers (a node harness .cjs/.mjs/.js or a shared source reader such as
    ``_r5_function_source.py``) without ever naming "static" itself. #7433:
    a static-only PR changed chat-transport.js / claw-device-manager.js, the
    classifier saw no direct reader for the two harness tests, and both
    merged broken to main. The helper list closes that indirection.
    """
    helpers: list[str] = []
    try:
        candidates = sorted(tests_dir.iterdir())
    except OSError:
        return ()
    for path in candidates:
        if not path.is_file():
            continue
        if path.suffix == ".py" and path.name.startswith("test_"):
            continue
        if path.suffix not in {".py", ".js", ".cjs", ".mjs"}:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            continue
        if ("static/" in text or "static\\" in text
                or '"static"' in text or "'static'" in text):
            helpers.append(path.name)
    return tuple(helpers)


def _mentions_static_reading_helper(tree: ast.AST, helpers: tuple[str, ...]) -> bool:
    names = set(helpers)
    return any(
        isinstance(node, ast.Constant) and isinstance(node.value, str)
        and node.value.replace("\\", "/").rsplit("/", 1)[-1] in names
        for node in ast.walk(tree)
    )


def ui_contract_tests(repo_root: Path | None = None) -> tuple[str, ...]:
    """Every B62 pytest module whose source reads a path under static/,
    directly or through a static-reading helper under tests/.

    The list is derived from the sources, so a new UI-contract module is
    covered without editing this classifier. An unreadable module invalidates discovery; an empty result for a static change fails closed in main().
    """
    root = Path(repo_root) if repo_root is not None else REPO_ROOT
    tests_dir = root / "apps/padiem-chat/tests"
    graph = _test_import_graph(tests_dir)
    if graph is None:
        return ()
    paths, seeds, harnesses, edges = graph
    # A same-stem Python/CJS pair is an existing conservative contract
    # association, not an import. Keep that pair covered and follow the
    # Python hub's shared support providers to their other consumers.
    paired = {harness.rsplit(".", 1)[0] for harness in harnesses} & paths.keys()
    seeds.update(paired)
    for name in paired:
        seeds.update(dep for dep in edges[name] if dep.startswith("_support."))
    helpers = {name for name in paths if not paths[name].startswith("test_")}
    helper_edges = {name: imports & helpers for name, imports in edges.items()}
    affected = seeds | _reverse_closure(helper_edges, seeds & helpers)
    modules = list(_runnable_modules(paths, affected))
    # #7599: deployed parity audit is a load-bearing UI contract that verifies
    # deployed assets against static sources; ensure it is always in the UI contract list.
    parity_test = "tests/test_deployed_parity_audit.py"
    if (tests_dir / "test_deployed_parity_audit.py").is_file() and parity_test not in modules:
        modules.append(parity_test)
        modules.sort()
    if len(modules) > UI_CONTRACT_MAX_MODULES:
        return ()
    return tuple(modules)


def _has_static_change(files: object) -> bool:
    return isinstance(files, list) and any(
        isinstance(row, dict) and isinstance(row.get("filename"), str)
        and row["filename"].startswith("apps/padiem-chat/static/")
        for row in files
    )


# Package paths the Chat app actually imports or loads at runtime, beyond
# its own tree: padiem-control-plane and the Engine client / kagent adapter
# are path dependencies in apps/padiem-chat/pyproject.toml, and
# padiem-auth-verify is imported (``auth_shadow_verify`` /
# ``cpython_shared_login``) and loaded from the repo package by
# ``session_revocation_guard``. A source change under one of these paths can
# change what Chat runs, so the full Chat suite is load-bearing for it.
# packages/padiem-ai-core is proved per module by import closure in main()
# instead of a blanket prefix. Test files and docs under these paths carry
# no runtime surface and keep the reduced lanes.
_CHAT_USED_PACKAGE_PREFIXES = (
    "packages/padiem-control-plane/",
    "packages/padiem-auth-verify/",
    "apps/padiem-ai-engine/clients/python/",
    "apps/korean-ai-code-agent/",
)


def _is_chat_used_package_source(path: str) -> bool:
    if not path.endswith(".py"):
        return False
    if not any(path.startswith(prefix) for prefix in _CHAT_USED_PACKAGE_PREFIXES):
        return False
    parts = path.split("/")
    return "tests" not in parts and not parts[-1].startswith("test_")


def chat_source_changed(files: object) -> bool:
    """True when a change touches the shipped Chat Python surface.

    #6801: chat_only PRs used to run no Chat pytest module at all. The full
    suite is the load-bearing lane for these changes. A malformed/ambiguous
    file listing returns True at the caller so the lane fails closed.
    """
    if not isinstance(files, list):
        return False
    for row in files:
        if not isinstance(row, dict):
            continue
        path = row.get("filename")
        if not isinstance(path, str):
            continue
        # Withdrawal tests derive the reviewed product boundary from this
        # authority source; a boundary change must exercise those consumers.
        if path in {
            "apps/padiem-chat/worker.py",
            "tools/identity_rpc_journal_summary.py",
            # #7542: changing a relay/authority dependency must execute its
            # Chat integration consumers even when no Chat source changes.
            "packages/padiem-control-plane/identity_authority_worker.py",
            "packages/padiem-control-plane/canonical_connector_account_rpc.py",
            "packages/padiem-control-plane/com2_identity_rpc_ingress.py",
            "packages/padiem-control-plane/com2_identity_do_proxy.py",
            "packages/padiem-control-plane/internal_rpc_ingress.py",
        } or (
            path.startswith("apps/padiem-chat/app/") and path.endswith(".py")
        ) or _is_chat_used_package_source(path):
            return True
    return False


def ui_mixed_test_modules(files: object) -> tuple[str, ...]:
    """Safe relative pytest arguments, only for strictly proven static+tests."""
    if not isinstance(files,list) or not 2 <= len(files) <= UI_MIXED_MAX_FILES:
        return ()
    static_count = 0
    modules: list[str] = []
    seen: set[str] = set()
    for row in files:
        if not isinstance(row,dict) or row.get("status") not in {"added","modified"}:
            return ()
        path = row.get("filename")
        if not isinstance(path,str) or path in seen or "\\" in path or ".." in Path(path).parts:
            return ()
        seen.add(path)
        if _UI_MIXED_STATIC.fullmatch(path):
            static_count += 1
        elif _UI_MIXED_TEST.fullmatch(path):
            modules.append(path.removeprefix("apps/padiem-chat/"))
        else:
            return ()
    return tuple(sorted(modules)) if static_count and modules else ()


def _is_tests_tree_file(path: str) -> bool:
    """A flat tests-tree file or a Python module under _support."""
    return bool(_TESTS_TREE_PY.fullmatch(path) or _TESTS_TREE_DOC.fullmatch(path))


def _is_tests_tree_path(path: str) -> bool:
    """A supported tests-tree file that a narrow selection can cover.

    ``conftest.py`` is loaded by pytest around every module in the directory, so
    no reduced module list covers its effect; it stays on the full path.
    """
    return _is_tests_tree_file(path) and not path.endswith("/conftest.py")


def _is_tests_tree_change(files: object) -> bool:
    """True when every changed path is a supported Chat tests-tree file.

    Shape only, mirroring the ``impact_scope`` tests-tree branch, so main() can
    settle the lane and the runner together. Whether a runnable module set
    exists is ``tests_only_modules``.
    """
    if not isinstance(files, list) or not 0 < len(files) <= MAX_FILES:
        return False
    paths: list[str] = []
    for row in files:
        if not isinstance(row, dict) or row.get("status") not in {"added", "modified"}:
            return False
        path = row.get("filename")
        if not isinstance(path, str) or "\\" in path or ".." in Path(path).parts:
            return False
        if not _is_tests_tree_file(path):
            return False
        paths.append(path)
    return any(path.endswith(".py") for path in paths)


def _imported_module_names(tree: ast.AST, module_name: str) -> set[str]:
    """Resolve static and literal dynamic Python imports to dotted names."""
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            package = module_name.split(".")[:-1]
            if node.level:
                if node.level > len(package):
                    continue
                package = package[:len(package) - node.level + 1]
                base = ".".join([*package, *([node.module] if node.module else [])])
            else:
                base = node.module or ""
            if base:
                names.add(base)
                names.update(f"{base}.{alias.name}" for alias in node.names if alias.name != "*")
        elif isinstance(node, ast.Call):
            func = node.func
            target = func.attr if isinstance(func, ast.Attribute) else (
                func.id if isinstance(func, ast.Name) else "")
            if target in {"import_module", "__import__"} and node.args:
                argument = node.args[0]
                if isinstance(argument, ast.Constant) and isinstance(argument.value, str):
                    names.add(argument.value)
    # Some consumers use tests._support while others put tests/ on sys.path.
    return {name.removeprefix("tests.") for name in names}


def _test_import_graph(tests_dir: Path):
    """Return module paths, static readers, harnesses and resolved import edges.

    Refuse an unreadable/invalid candidate: an incomplete graph is not proof.
    The supported scope is flat tests/ Python files and the _support package.

    Callers mutate the returned containers (e.g. seed sets), so the cached
    parse is handed out as fresh copies; the parse itself happens once per
    tests directory in a process. Repeated classification in one process
    (e.g. the contract tests) used to re-parse every test module per call.
    """
    graph = _test_import_graph_parsed(tests_dir)
    if graph is None:
        return None
    paths, static_readers, harnesses, edges = graph
    return dict(paths), set(static_readers), harnesses, {
        name: set(imports) for name, imports in edges.items()}


@functools.lru_cache(maxsize=4)
def _test_import_graph_parsed(tests_dir: Path):
    paths = {}
    static_readers = set()
    imported = {}
    harnesses = tuple(name for name in _static_reading_helpers(tests_dir)
                      if not name.endswith(".py"))
    try:
        candidates = sorted(tests_dir.glob("*.py")) + sorted(
            (tests_dir / "_support").rglob("*.py"))
        for path in candidates:
            relative = path.relative_to(tests_dir)
            name = ".".join(relative.with_suffix("").parts)
            if name.endswith(".__init__"):
                name = name.removesuffix(".__init__")
            if name in paths:
                return None
            source = path.read_text(encoding="utf-8-sig")
            paths[name] = relative.as_posix()
            tree = ast.parse(source)
            context = name + ".__init__" if relative.name == "__init__.py" else name
            imported[name] = _imported_module_names(tree, context)
            if (_references_static_source(tree)
                    or (not relative.as_posix().startswith("test_") and
                        ("static/" in source or "static\\" in source
                         or '"static"' in source or "'static'" in source))
                    or _mentions_static_reading_helper(tree, harnesses)):
                static_readers.add(name)
    except (OSError, UnicodeError, SyntaxError, ValueError):
        return None
    edges = {}
    for name, imports in imported.items():
        # Importing a submodule executes its package initializers too.
        parents = {part for item in imports for part in (
            ".".join(item.split(".")[:i]) for i in range(1, len(item.split("."))))}
        edges[name] = (imports | parents) & paths.keys() - {name}
    return paths, static_readers, harnesses, edges


def _reverse_closure(edges, seeds: set[str]) -> set[str]:
    affected = set(seeds)
    while True:
        added = {name for name, imports in edges.items() if imports & affected}
        if added <= affected:
            return affected
        affected.update(added)


# A changed source file can be read as TEXT by a test that never imports it
# (e.g. a structure/ratchet assertion). Import graphs cannot see that edge, and
# #8212 moved a service loop out of the executor while a pytest module read the
# executor source verbatim: CI selected no test, main went red. Cap the focused
# list and fail closed to the full suite above it, as with the UI contract cap.
SOURCE_READ_MAX_MODULES = 120
_SOURCE_READ_MARKERS = (".read_text", ".read_bytes", "open(", ".open(")


def _normalize_path(value: str) -> str:
    return value.replace("\\", "/").lstrip("/").removeprefix("./")


def _path_parent(value: str) -> str:
    parts = _normalize_path(value).split("/")
    return "/".join(parts[:-1])


def _resolve_path_expr(node: ast.AST, env: dict[str, set[str]], file_rel: str) -> set[str]:
    """Repo-relative paths a Path-like expression can name, by static proof.

    Handles the shapes the tests tree actually uses: module-level path
    variables, ``Path(__file__).resolve().parents[N]`` / ``.parent``, ``/`` path
    joins, ``Path(...)`` / ``PurePath(...)`` and ``os.path.join``. Anything it
    cannot prove resolves to nothing, which makes the selection conservative.
    """
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return {_normalize_path(node.value)} if node.value else set()
    if isinstance(node, ast.Name):
        if node.id == "__file__":
            return {_normalize_path(file_rel)}
        return set(env.get(node.id, ()))
    if isinstance(node, ast.Attribute):
        if node.attr == "parent":
            return {_path_parent(value) for value in _resolve_path_expr(node.value, env, file_rel)}
        if node.attr in {"resolve", "absolute"}:
            return _resolve_path_expr(node.value, env, file_rel)
        return set()
    if isinstance(node, ast.Subscript):
        base_node = node.value
        if isinstance(base_node, ast.Attribute) and base_node.attr == "parents":
            try:
                level = ast.literal_eval(node.slice)
            except (ValueError, TypeError, SyntaxError):
                return set()
            if not isinstance(level, int) or isinstance(level, bool) or level < 0:
                return set()
            resolved = set()
            for value in _resolve_path_expr(base_node.value, env, file_rel):
                parts = _normalize_path(value).split("/")[:-1]
                for _ in range(level):
                    if parts:
                        parts = parts[:-1]
                resolved.add("/".join(parts))
            return resolved
        return set()
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        left = _resolve_path_expr(node.left, env, file_rel)
        right = _resolve_path_expr(node.right, env, file_rel)
        return {
            (l.rstrip("/") + "/" + r.lstrip("/")).lstrip("/")
            for l in left for r in right if r
        }
    if isinstance(node, ast.Call):
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else (
            func.id if isinstance(func, ast.Name) else "")
        if name in {"Path", "PurePath", "PurePosixPath", "join"} and node.args:
            parts = [_resolve_path_expr(arg, env, file_rel) for arg in node.args]
            resolved = parts[0]
            for more in parts[1:]:
                resolved = {
                    (l.rstrip("/") + "/" + r.lstrip("/")).lstrip("/")
                    for l in resolved for r in more if r
                }
            return resolved
        if name in {"resolve", "absolute"} and isinstance(func, ast.Attribute):
            return _resolve_path_expr(func.value, env, file_rel)
    return set()


def _source_read_paths(tree: ast.AST, file_rel: str) -> set[str]:
    """Source paths this test module opens as text; module path vars resolved."""
    env: dict[str, set[str]] = {}
    # A few passes cover path variables defined in terms of earlier ones.
    for _ in range(3):
        for node in tree.body:
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.AST):
                value = _resolve_path_expr(node.value, env, file_rel)
                if not value:
                    continue
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        env[target.id] = value
    reads: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        if node.func.attr in {"read_text", "read_bytes"}:
            reads |= _resolve_path_expr(node.func.value, env, file_rel)
        elif node.func.attr == "open":
            reads |= _resolve_path_expr(node.func.value, env, file_rel)
    return reads


def source_read_tests(files: object, repo_root: Path | None = None) -> tuple[str, ...] | None:
    """Flat pytest modules that read any changed file verbatim.

    ``None`` means discovery was incomplete (unreadable/unparseable candidate or
    cap overflow) and the caller must fail closed to the full suite. An empty
    tuple is a proven "no test reads this change". Only test sources carrying a
    read marker are parsed, so this scan stays cheap on ordinary PRs.
    """
    if not isinstance(files, list) or not 0 < len(files) <= MAX_FILES:
        return ()
    changed = set()
    for row in files:
        if not isinstance(row, dict) or row.get("status") not in {"added", "modified"}:
            return None
        path = row.get("filename")
        if not isinstance(path, str) or "\\" in path or ".." in Path(path).parts:
            return None
        normalized = _normalize_path(path)
        # Static assets already have their own UI-contract lane; do not let a
        # high reader count there overflow this cap and change that lane's
        # documented signal.
        if normalized.startswith("apps/padiem-chat/static/"):
            continue
        changed.add(normalized)
    if not changed:
        return ()
    root = Path(repo_root) if repo_root is not None else REPO_ROOT
    tests_dir = root / "apps/padiem-chat/tests"
    try:
        candidates = sorted(tests_dir.glob("test_*.py"))
    except OSError:
        return None
    # Cheap pre-filter: a test that reads a source names that source somewhere
    # (a literal path or a path variable built from one). Only those few modules
    # get an AST parse, so an ordinary PR stays near the old classifier cost.
    needles: set[str] = set()
    for path in changed:
        needles.add(path)
        base = path.rsplit("/", 1)[-1]
        needles.add(base)
        needles.add(base.rsplit(".", 1)[0])
        parts = path.split("/")
        if len(parts) >= 2:
            needles.add("/".join(parts[-2:]))
    selected: set[str] = set()
    for path in candidates:
        try:
            text = path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError):
            return None
        if not any(needle in text for needle in needles):
            continue
        if not any(marker in text for marker in _SOURCE_READ_MARKERS):
            continue
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError):
            return None
        if _source_read_paths(tree, path.relative_to(root).as_posix()) & changed:
            selected.add(f"tests/{path.name}")
    if len(selected) > SOURCE_READ_MAX_MODULES:
        return None
    return tuple(sorted(selected))


def _runnable_modules(paths, affected: set[str]) -> tuple[str, ...]:
    modules = []
    for name in affected:
        relative = paths[name]
        if "/" not in relative and relative.startswith("test_"):
            if not re.fullmatch(r"test_[A-Za-z0-9_]+\.py", relative):
                return ()
            modules.append(f"tests/{relative}")
    return tuple(sorted(modules))


def test_module_importers(module_name: str, repo_root: Path | None = None) -> tuple[str, ...]:
    """All flat pytest modules that transitively import a local module."""
    root = Path(repo_root) if repo_root is not None else REPO_ROOT
    graph = _test_import_graph(root / "apps/padiem-chat/tests")
    if graph is None:
        return ()
    paths, _, _, edges = graph
    if module_name not in paths:
        return ()
    return _runnable_modules(paths, _reverse_closure(edges, {module_name}))


def tests_only_modules(files: object, repo_root: Path | None = None) -> tuple[str, ...]:
    """Safe relative pytest arguments for a Chat tests-tree-only change.

    A changed ``test_*.py`` runs itself, including staging/E2E. A changed
    helper runs its transitive flat test consumers except indirect staging/E2E
    consumers, which run in the nightly/manual full regression. A helper no
    test imports (or conftest.py) cannot be
    covered by a reduced lane, so the result is empty and the caller fails
    closed to the full Chat suite. ``.md`` files carry no executable contract
    and are ignored. The shape is re-proven here so a malformed API listing can
    never turn into a silently wrong pytest invocation.
    """
    if not isinstance(files, list) or not 1 <= len(files) <= MAX_FILES:
        return ()
    modules: set[str] = set()
    helpers: set[str] = set()
    seen: set[str] = set()
    for row in files:
        if not isinstance(row, dict) or row.get("status") not in {"added", "modified"}:
            return ()
        path = row.get("filename")
        if not isinstance(path, str) or path in seen or "\\" in path or ".." in Path(path).parts:
            return ()
        if not _is_tests_tree_path(path):
            return ()
        seen.add(path)
        if path.endswith(".md"):
            continue
        relative = path.removeprefix("apps/padiem-chat/tests/")
        if "/" not in relative and relative.startswith("test_"):
            modules.add(f"tests/{relative}")
        else:
            name = relative.removesuffix(".py").replace("/", ".")
            helpers.add(name.removesuffix(".__init__"))
    if not helpers:
        return tuple(sorted(modules))
    root = Path(repo_root) if repo_root is not None else REPO_ROOT
    graph = _test_import_graph(root / "apps/padiem-chat/tests")
    if graph is None:
        return ()
    paths, _, _, edges = graph
    for helper in helpers:
        if helper not in paths:
            return ()
        importers = _runnable_modules(paths, _reverse_closure(edges, {helper}))
        if not importers:
            return ()
        modules.update(path for path in importers if not _DEFERRED_CONSUMER.search(path))
    # A proven set containing only deferred consumers is not an unknown graph.
    # Keep the mandatory cheap guard on the PR; nightly/manual still collects
    # all of those consumers. Unknown/unparseable graphs return above.
    if not modules:
        modules.add(_TESTS_ONLY_MANIFEST_GUARD)
    return tuple(sorted(modules)) if len(modules) <= MAX_FILES else ()


def impact_scope(files: object, repo_root: Path | None = None) -> str:
    if not isinstance(files, list) or not 0 < len(files) <= MAX_FILES:
        return FULL
    paths = []
    for row in files:
        if not isinstance(row, dict) or row.get("status") not in {"added", "modified"}:
            return FULL
        path = row.get("filename")
        if not isinstance(path, str) or not (
            path.startswith("apps/padiem-chat/")
            or path.startswith("apps/korean-ai-platform/")
            or path.startswith("packages/padiem-ai-core/")
            # #8688: padiem-reports evidence is read-only CI output. The
            # css_token proof below is the only branch allowed to accept it.
            or path.startswith("padiem-reports/")
        ):
            return FULL
        # Do not accept malformed paths, explicit traversal or duplicates.
        if not path or "\\" in path or ".." in Path(path).parts or path in paths:
            return FULL
        paths.append(path)
    b14_attempt_paths = {
        "apps/padiem-chat/app/b14_client.py",
        "apps/padiem-chat/tests/test_3977_provider_default_temperature_bridge.py",
        "apps/padiem-chat/tests/test_owner_tier_fallback_dispatch_261015.py",
        "apps/padiem-chat/tests/test_attachments.py",
        "apps/padiem-chat/tests/test_dispatch_quota_refund.py",
        "apps/padiem-chat/tests/test_documents.py",
        "apps/padiem-chat/tests/test_grounding.py",
        "apps/padiem-chat/tests/test_service_binding.py",
        "apps/padiem-chat/tests/test_skills.py",
    }
    if "apps/padiem-chat/app/b14_client.py" in paths and set(paths) <= b14_attempt_paths:
        return B14_ATTEMPT_ONLY
    if paths and all(
        p in B14_ATTEMPT_POLICY_PATHS or _B14_TEST_MODULE.fullmatch(p)
        for p in paths
    ):
        return B14_ATTEMPT_ONLY
    # #5341: a shared Core change that no product imports cannot change that
    # product's runtime. The static import-scope proof decides it; anything the
    # proof cannot establish stays on the full path.
    core_paths = [p for p in paths if p.startswith("packages/padiem-ai-core/")]
    if core_paths:
        if len(core_paths) != len(paths):
            return FULL
        plan = core_focused_plan(repo_root or REPO_ROOT, files, "b62")
        return CORE_FOCUSED_ONLY if plan else FULL
    # B14 unit-test-only changes never alter either product's shipped sources,
    # pinned dependencies or runtime probes. B14's independent validate-b14-alpha
    # workflow runs the *complete* B14 test suite on every such PR and main push.
    # Keep the B14 pilot contract check here and the stable b62-test check context,
    # but omit unchanged B62 host/Worker jobs only for this exact narrow case.
    if all(re.fullmatch(r"apps/korean-ai-platform/tests/test_[^/]+\.py", p) for p in paths):
        return B14_TESTS_ONLY

    # B14 pilot source/tests are a separate deployed application: they cannot
    # change B62 Worker/Pyodide probe entrypoints, pinned vendor locks or
    # B62 Core source. Keep full B62 Chat integration + B14 tests + bundle,
    # but do not launch four source-identical B62 local Workerd runtimes.
    # Deliberately EXCLUDE B14 pyproject/locks/scripts and mixed changes.
    if all(
        re.fullmatch(r"apps/korean-ai-platform/app/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+\.(?:py|json)", p)
        or re.fullmatch(r"apps/korean-ai-platform/tests/test_[^/]+\.py", p)
        for p in paths
    ):
        return B14_ONLY
    # #8688: a stylesheet plus colour/token contract tests and padiem-reports
    # evidence is runtime-invariant. The shared proof is the same one the
    # browser QA planner uses to select only its smoke lanes.
    proof = css_token_proof(files)
    if proof is not None and is_css_token_evidence_change(
        proof[0], proof[1], expected_files=proof[2]
    ):
        return CSS_TOKEN_ONLY
    if all(p.startswith("apps/padiem-chat/static/") for p in paths):
        return STATIC_ONLY
    if ui_mixed_test_modules(files):
        return UI_MIXED
    # #3989/#7186: a Chat tests-tree-only change cannot alter the bundled
    # Worker code or its locked Pyodide dependencies. Run exactly the affected
    # test modules -- changed test modules, plus the tests that import a
    # changed helper. A helper with no importing test, and conftest.py, prove
    # no reduced set; they must not drift into CHAT_ONLY, which runs no pytest
    # either, so the answer is the fail-closed full path.
    if any(path.endswith(".py") for path in paths) and all(
        _is_tests_tree_file(path) for path in paths
    ):
        return TESTS_ONLY if tests_only_modules(files, repo_root) else FULL
    # A B62-only dependency/Worker configuration change can alter the Core
    # execution environment without editing Core sources. Never fast-route it.
    if any(p.startswith("apps/padiem-chat/tests/") and (
        p.startswith("apps/padiem-chat/tests/_support/") or not _is_tests_tree_file(p)
    ) for p in paths):
        # A mixed/unsupported helper change must not bypass its consumers.
        return FULL
    source_roots = ("apps/padiem-chat/app/", "apps/padiem-chat/tests/")
    if all(
        p.startswith("apps/padiem-chat/static/")
        or (p.startswith(source_roots) and p.endswith(".py"))
        or p == "apps/padiem-chat/worker.py"
        for p in paths
    ):
        return CHAT_ONLY
    return FULL


def changed_files(event: dict, event_name: str, repository: str, token: str):
    if not token or not re.fullmatch(r"[\w.-]+/[\w.-]+", repository):
        return None
    if not isinstance(event, dict) or event.get("repository", {}).get("full_name") != repository:
        return None
    if event_name == "pull_request":
        pr = event.get("pull_request") or {}
        base = (pr.get("base") or {}).get("sha")
        head = (pr.get("head") or {}).get("sha")
    elif event_name == "push":
        base, head = event.get("before"), event.get("after")
    elif event_name == "merge_group":
        group = event.get("merge_group") or {}
        base, head = group.get("base_sha"), group.get("head_sha")
    else:
        return None
    if not all(isinstance(s, str) and re.fullmatch("[0-9a-f]{40}", s) and set(s) != {"0"} for s in (base, head)):
        return None

    url = f"https://api.github.com/repos/{repository}/compare/{base}...{head}"
    request = urllib.request.Request(url, headers={
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "padiem-b62-ci-impact/1.0",
    })
    with urllib.request.urlopen(request, timeout=15) as response:
        result = json.load(response)
    if not isinstance(result, dict):
        return None
    status = result.get("status")
    if status not in {"ahead", "identical", "diverged"}:
        return None
    files = result.get("files")
    if not isinstance(files, list) or len(files) > MAX_FILES:
        return None
    # A PR branch can legitimately be behind main: GitHub compare returns
    # 'diverged' even when its merge-base..head diff touches only one CSS file.
    # Accept this PR-only case only with an exact changed-file count, so
    # truncated/uncertain API responses never turn into a reduced CI lane.
    if status == "diverged":
        if event_name != "pull_request":
            return None
        count = pr.get("changed_files")
        ahead = result.get("ahead_by")
        if (type(count) is not int or not 0 < count <= MAX_FILES
                or type(ahead) is not int or ahead < 1
                or len(files) != count):
            return None
    elif event_name == "pull_request":
        count = pr.get("changed_files")
        if type(count) is int and count != len(files):
            return None
    return files


def _load_event_files() -> tuple[dict, str, object | None]:
    with Path(os.environ["GITHUB_EVENT_PATH"]).open(encoding="utf-8") as f:
        event = json.load(f)
    event_name = os.getenv("GITHUB_EVENT_NAME", "")
    files = changed_files(event, event_name,
                          os.getenv("GITHUB_REPOSITORY", ""),
                          os.getenv("GITHUB_TOKEN", ""))
    return event, event_name, files


def core_product_scope(product: str) -> dict[str, object]:
    """Focused Core plan for another product lane (Engine) or the safe full path."""
    plan: dict[str, object] | None = None
    try:
        _, _, files = _load_event_files()
        plan = core_focused_plan(REPO_ROOT, files, product)
    except (OSError, ValueError, KeyError, TypeError, TimeoutError):
        plan = None
    except Exception:
        # Network/API ambiguity must never silently shrink a CI test lane.
        plan = None
    if plan is None:
        return {"independent": False, "modules": [], "tests": []}
    return plan


def _core_product_argument() -> str | None:
    """Read the optional ``--core-product`` argument without argparse.

    The classifier is imported and called directly by its contract tests, so
    it must not consume or reject unrelated process arguments.
    """
    argv = sys.argv[1:]
    if "--core-product" not in argv:
        return None
    index = argv.index("--core-product")
    if index + 1 >= len(argv):
        return None
    product = argv[index + 1]
    return product if product in ("b62", "engine") else None


def tests_only_runner(event, event_name, repository, scope, chat_source, attempt):
    """Only a proven same-repository PR may select the private runner label."""
    if event_name != "pull_request" or scope != TESTS_ONLY or chat_source is not False:
        return "hosted"
    if not repository or attempt != "1":
        return "hosted"
    try:
        head_repo = event["pull_request"]["head"]["repo"]["full_name"]
    except (KeyError, TypeError):
        return "hosted"
    return "self-hosted" if head_repo == repository else "hosted"


class _UnrelatedPullRequest(Exception):
    """A complete PR file list that touches no Chat path."""


def main() -> None:
    if "--print-ui-contract" in sys.argv[1:]:
        print(" ".join(ui_contract_tests(REPO_ROOT)))
        return

    core_product = _core_product_argument()

    if core_product:
        plan = core_product_scope(core_product)
        modules = plan.get("modules") or []
        tests = plan.get("tests") or []
        with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as out:
            out.write(f"core_independent={'true' if plan.get('independent') else 'false'}\n")
            out.write(f"core_modules={' '.join(modules)}\n")
            out.write(f"core_tests={' '.join(tests)}\n")
        print(
            f"CORE_IMPACT_SCOPE={core_product}:"
            f"{'INDEPENDENT' if plan.get('independent') else 'FULL'}"
        )
        return

    event, event_name = {}, ""
    scope = FULL
    static_changed = False
    chat_source = False
    ui_contract: tuple[str, ...] = ()
    ui_tests: tuple[str, ...] = ()
    tests_only_tests: tuple[str, ...] = ()
    source_read_tests_value: tuple[str, ...] = ()
    core_tests: tuple[str, ...] = ()
    core_modules: tuple[str, ...] = ()
    try:
        event, event_name, files = _load_event_files()
        if event_name == "pull_request":
            pr = event.get("pull_request") if isinstance(event, dict) else None
            count = pr.get("changed_files") if isinstance(pr, dict) else None
            # Also require that no Chat-imported source changed and that no
            # Chat test reads a changed file verbatim (#8212); an incomplete
            # discovery (None) is never proof, so the normal lanes run.
            if (chat_pr_unrelated(files, count)
                    and not chat_source_changed(files)
                    and source_read_tests(files, REPO_ROOT) == ()):
                raise _UnrelatedPullRequest
        # An unprovable change set runs the full Chat suite (fail closed).
        chat_source = True if files is None else chat_source_changed(files)
        scope = impact_scope(files)
        if scope == CSS_TOKEN_ONLY:
            # Keep this reduced lane strictly PR-scoped and count-proven.
            pr = event.get("pull_request") if isinstance(event, dict) else None
            count = pr.get("changed_files") if isinstance(pr, dict) else None
            proof = css_token_proof(files)
            if event_name != "pull_request" or type(count) is not int or count != len(files) or proof is None:
                scope = FULL
            else:
                # Changed token test modules, the structure ratchet and the
                # static UI contract are the load-bearing checks here. Full
                # Chat pytest shards stay skipped for this proven shape.
                ui_tests = token_test_modules(proof[0]) + ("tests/test_structure_ratchet.py",)
        static_changed = _has_static_change(files)
        if static_changed:
            # #6783: a static-only PR used to run no pytest module that reads
            # static. Every module that proves a shipped UI contract runs here.
            ui_contract = ui_contract_tests(REPO_ROOT)
            if not ui_contract:
                # An empty derivation is never evidence that a static change
                # is safe (unreadable sources, or the module cap overflowed).
                # Run the full Chat suite instead of skipping every pytest.
                print("B62_UI_CONTRACT_DISCOVERY=EMPTY", file=sys.stderr)
                chat_source = True
        if scope == UI_MIXED:
            # Require complete PR metadata, not just a possibly truncated
            # compare listing. Main pushes and incomplete PR metadata use FULL.
            pr = event.get("pull_request") if isinstance(event,dict) else None
            count = pr.get("changed_files") if isinstance(pr,dict) else None
            if event_name != "pull_request" or type(count) is not int or count != len(files):
                scope = FULL
            # #7599: A static+tests PR used to skip Chat full pytest, allowing
            # broken tests to merge green (#7617, #7618). Full Chat pytest runs
            # in ~8m15s (<10m), so UI_MIXED always runs full Chat pytest.
            chat_source = True
        if scope == UI_MIXED:
            ui_tests = ui_mixed_test_modules(files)
        if _is_tests_tree_change(files):
            # #6810: a tests-only PR used to run no pytest module at all; the
            # affected modules are now the load-bearing check.
            # #7186: the same proof decides the lane and the runner. When no
            # runnable set exists (helper nothing imports, conftest.py), the
            # reduced lane is not evidence and the full Chat suite must run --
            # the flag below is what selects that job.
            tests_only_tests = tests_only_modules(files, REPO_ROOT)
            if tests_only_tests:
                scope = TESTS_ONLY
            else:
                scope = FULL
                chat_source = True
        if scope == FULL and isinstance(files, list) and any(
            isinstance(row, dict) and isinstance(row.get("filename"), str)
            and row["filename"].startswith("apps/padiem-chat/tests/")
            and not row["filename"].endswith(".md") for row in files
        ):
            chat_source = True
        # #8212: a test can read a changed source as text without importing it.
        # Select those modules in their own lane; an incomplete discovery runs
        # the full Chat suite so an unchanged test can never merge green.
        discovered = () if scope == CSS_TOKEN_ONLY else source_read_tests(files, REPO_ROOT)
        if discovered is None:
            chat_source = True
        else:
            source_read_tests_value = discovered
        if scope == CORE_FOCUSED_ONLY:
            plan = core_focused_plan(REPO_ROOT, files, "b62")
            if plan is None:
                scope = FULL
            else:
                core_tests = tuple(plan.get("tests") or ())
                core_modules = tuple(plan.get("modules") or ())
        if isinstance(files, list) and any(
            isinstance(row, dict) and isinstance(row.get("filename"), str)
            and row["filename"].startswith("packages/padiem-ai-core/padiem_ai_core/")
            and row["filename"].endswith(".py")
            for row in files
        ):
            # A Core source change that reaches the B62 runtime closure (or
            # cannot be proved disjoint) is a Chat change: #9741 altered the
            # exact system context Chat assembles, yet chat_source_changed
            # stayed false and the full Chat suite was skipped. Run the full
            # Chat suite for such changes, and select the Core tests that
            # cover the affected modules either way; when no focused Core
            # selection is provable, the full Chat suite is the backstop.
            touches = core_change_touches_product(REPO_ROOT, files, "b62")
            affected_plan = None
            if scope != CORE_FOCUSED_ONLY:
                affected_plan = core_affected_plan(REPO_ROOT, files, "b62")
                if affected_plan is not None:
                    core_tests = tuple(affected_plan.get("tests") or ())
                    core_modules = tuple(affected_plan.get("modules") or ())
            if touches is not False or (
                scope != CORE_FOCUSED_ONLY and affected_plan is None
            ):
                chat_source = True
    except _UnrelatedPullRequest:
        scope = UNRELATED
        chat_source = False
    except (OSError, ValueError, KeyError, TypeError, TimeoutError):
        scope = FULL
        chat_source = True
    except Exception:
        # Network/API ambiguity must never silently shrink a CI test lane.
        scope = FULL
        chat_source = True
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as out:
        out.write(f"scope={scope}\n")
        runner = tests_only_runner(event, event_name, os.environ.get("GITHUB_REPOSITORY"), scope, chat_source, os.environ.get("GITHUB_RUN_ATTEMPT"))
        out.write(f"tests_only_runner={runner}\n")
        out.write(f"static_changed={'true' if static_changed else 'false'}\n")
        out.write(f"chat_source_changed={'true' if chat_source else 'false'}\n")
        out.write(f"ui_contract={' '.join(ui_contract)}\n")
        out.write(f"ui_tests={' '.join(ui_tests)}\n")
        out.write(f"tests_only_tests={' '.join(tests_only_tests if scope == TESTS_ONLY else ())}\n")
        out.write(f"source_read_tests={' '.join(source_read_tests_value)}\n")
        out.write(f"core_tests={' '.join(core_tests)}\n")
        out.write(f"core_modules={' '.join(core_modules)}\n")
    print(f"B62_CI_IMPACT_SCOPE={scope}")
    if static_changed:
        print(f"B62_UI_CONTRACT_MODULES={len(ui_contract)}")


if __name__ == "__main__":
    main()

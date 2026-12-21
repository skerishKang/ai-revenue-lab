"""#9938: generic task shared symbols and independence from retiring windows."""
from __future__ import annotations

import ast
from pathlib import Path

from app.pilot import (
    conversation_policy,
    generic_task,
    generic_task_runtime,
    generic_task_shared,
)

PILOT_DIR = Path(__file__).resolve().parents[1] / "app" / "pilot"
RETIRING_WINDOWS = (
    "lovetree_assistant", "scout_draft", "translate", "community_moderation",
)


def _imported_names(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8-sig"))
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                names.append(node.module)
            names.extend(alias.name for alias in node.names)
    return names


def _is_retiring_window(name: str) -> bool:
    parts = [part for part in name.split(".") if part]
    return any(
        part == window or part.startswith(window + "_")
        for part in parts for window in RETIRING_WINDOWS
    )


def test_generic_task_modules_do_not_import_retiring_windows():
    offenders: list[str] = []
    files = sorted(PILOT_DIR.glob("generic_task*.py"))
    assert files, "generic_task*.py files are missing"
    for path in files:
        for name in _imported_names(path):
            if _is_retiring_window(name):
                offenders.append(f"{path.name}: {name}")
    assert offenders == []


def test_shared_module_uses_generic_names_without_old_window_words():
    names = [
        name for name in vars(generic_task_shared)
        if "scout" in name.lower() or "lovetree" in name.lower()
    ]
    assert names == []
    assert not hasattr(generic_task_shared, "SCOUT_FIRST_BYTE_SECONDS")
    assert not hasattr(generic_task_shared, "SCOUT_ATTEMPT_SECONDS")


def test_conversation_policy_uses_the_shared_wire_depth():
    assert conversation_policy.WireDepth is generic_task_shared.WireDepth
    assert generic_task_runtime.WireDepth is generic_task_shared.WireDepth


def test_shared_values_match_the_generic_window_aliases():
    assert generic_task.GENERIC_FIRST_BYTE_SECONDS == generic_task_shared.FIRST_BYTE_SECONDS == 10.0
    assert generic_task.GENERIC_ATTEMPT_SECONDS == generic_task_shared.ATTEMPT_SECONDS == 25.0
    assert generic_task_shared.JSON_MODE_PROVIDER_IDS == frozenset({
        "tokenrouter", "openrouter", "kilo",
    })
    assert generic_task_shared.RESPONSE_FORMAT_JSON_OBJECT == {"type": "json_object"}

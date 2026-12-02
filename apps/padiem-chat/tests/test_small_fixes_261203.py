"""Startup warnings and the runtime values of two small Chat-side repairs.

Every module under app/ must compile with SyntaxWarning raised as an error, so
the Chat server does not print an invalid-escape warning at boot. The two
repaired literals keep the exact runtime values they had before the repair.
"""

from __future__ import annotations

import ast
import warnings
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[1] / "app"


def test_every_app_module_compiles_without_syntax_warnings():
    offenders = []
    for path in sorted(APP_DIR.rglob("*.py")):
        with warnings.catch_warnings():
            warnings.simplefilter("error", SyntaxWarning)
            try:
                compile(path.read_bytes(), str(path), "exec")
            except SyntaxError as exc:
                offenders.append(
                    f"{path.relative_to(APP_DIR).as_posix()}:{exc.lineno}: {exc.msg}")
    assert offenders == []


def _parse_quietly(module: str) -> ast.Module:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        return ast.parse((APP_DIR / module).read_bytes())


def _docstring_of(function: str, module: str) -> str:
    for node in ast.walk(_parse_quietly(module)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == function:
            return ast.get_docstring(node) or ""
    raise AssertionError(f"{function} is not defined in {module}")


def test_bash_probe_docstring_keeps_its_windows_path_text():
    doc = _docstring_of("build_pc_shell_command", "mcp_gateway_shell.py")
    # Pinned to the runtime value the docstring had before the repair. Its
    # ``\b`` was already a backspace escape, so that value is kept byte for byte.
    assert "C:\\Windows\\System32\x08ash.exe`` (WSL)" in doc


def test_pc_search_regex_keeps_its_digit_group_text():
    values = [
        node.value
        for node in ast.walk(_parse_quietly("claw_pc_search_command.py"))
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
        and "$line -match" in node.value
    ]
    assert [value.strip() for value in values] == [
        "if($line -match '^(.*?):(\\d+):(\\d+):(.*)$'){"
    ]

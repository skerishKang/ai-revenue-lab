"""#10034 — 조용한 예외 삼킴(silent swallow) 래칫.

`except Exception:` 또는 bare `except:`의 본문이 pass·continue·return만으로
되어 있고 블록 안에 로그 호출이 없으면 '조용한 삼킴' 하나로 센다.
AST로만 세고, tests 폴더는 대상에서 뺀다.

기준값은 `silent_swallow_baseline.json`의 파일별 개수다. 파일별 개수가 기준보다
늘면 실패한다(새 파일은 기준 0). 줄어든 것은 실패가 아니며 기준값을 자동으로
낮추지 않는다. 기준을 실제로 낮추려면 같은 JSON의 값을 낮춰 달라.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parent
ROOT = TESTS_DIR.parents[2]
BASELINE_PATH = TESTS_DIR / "silent_swallow_baseline.json"
TARGET_DIRS = (
    "apps/padiem-chat/app",
    "apps/padiem-ai-engine/app",
    "apps/korean-ai-platform/app",
)

#: `_LOG.*`, `logger.*`, `log.*`, `logging.*` 루트 이름.
_LOG_ROOTS = frozenset({"_LOG", "logger", "log", "logging"})
_HELPER_MESSAGE = "log_swallowed_failure로 기록을 남기세요"


def _attribute_root(node: ast.AST) -> str | None:
    while isinstance(node, ast.Attribute):
        node = node.value
    return node.id if isinstance(node, ast.Name) else None


def _is_log_call(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Name):
        return func.id == "log_swallowed_failure"
    if isinstance(func, ast.Attribute):
        return _attribute_root(func) in _LOG_ROOTS
    return False


def _is_general_exception_handler(handler: ast.ExceptHandler) -> bool:
    if handler.type is None:
        return True
    return isinstance(handler.type, ast.Name) and handler.type.id == "Exception"


def _is_silent_swallow(handler: ast.ExceptHandler) -> bool:
    if not _is_general_exception_handler(handler):
        return False
    if not all(isinstance(stmt, (ast.Pass, ast.Continue, ast.Return)) for stmt in handler.body):
        return False
    return not any(_is_log_call(node) for stmt in handler.body for node in ast.walk(stmt))


def silent_swallow_lines(source: str) -> list[int]:
    """Return sorted line numbers of silent swallow handlers in Python source."""
    tree = ast.parse(source)
    return sorted(
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.ExceptHandler) and _is_silent_swallow(node)
    )


def _iter_target_files(root: Path):
    root = Path(root)
    for relative_dir in TARGET_DIRS:
        base = root / relative_dir
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.py")):
            relative = path.relative_to(root)
            if any(part in {"tests", "test"} for part in relative.parts[:-1]):
                continue
            try:
                source = path.read_text(encoding="utf-8-sig")
            except OSError:
                continue
            yield relative.as_posix(), source


def scan_tree(root: Path) -> dict[str, list[int]]:
    """Map relative path -> silent swallow line numbers for one checkout."""
    found: dict[str, list[int]] = {}
    for relative, source in _iter_target_files(root):
        lines = silent_swallow_lines(source)
        if lines:
            found[relative] = lines
    return found


def load_baseline(path: Path = BASELINE_PATH) -> dict[str, int]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("silent swallow baseline must be a JSON object")
    baseline: dict[str, int] = {}
    for relative, count in data.items():
        if not isinstance(relative, str) or not relative:
            raise ValueError("baseline path must be a non-empty string")
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise ValueError(f"baseline count must be a non-negative integer: {relative}")
        baseline[relative] = count
    return baseline


def ratchet_failures(root: Path, baseline: dict[str, int]) -> list[str]:
    """Return failure messages when any file has more silent swallows than baseline."""
    failures: list[str] = []
    for relative, lines in sorted(scan_tree(root).items()):
        allowance = baseline.get(relative, 0)
        if len(lines) <= allowance:
            continue
        locations = ", ".join(f"{relative}:{line}" for line in lines)
        failures.append(
            f"{locations} — 조용한 삼킴 {len(lines)}개(기준 {allowance}개). "
            f"{_HELPER_MESSAGE}."
        )
    if failures:
        failures.append(
            f"조용한 삼킴이 기준을 넘었다. {_HELPER_MESSAGE}. "
            "줄어든 파일이 있으면 silent_swallow_baseline.json의 기준을 낮춰 달라"
            "(자동으로 낮추지 않는다)."
        )
    return failures


def _write_source(root: Path, relative: str, source: str) -> str:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")
    return relative


def test_current_tree_does_not_exceed_silent_swallow_baseline() -> None:
    failures = ratchet_failures(ROOT, load_baseline())
    assert not failures, "\n".join(failures)


def test_unlogged_pass_continue_and_returns_are_counted() -> None:
    source = (
        "def f(items):\n"
        "    for item in items:\n"
        "        try:\n"
        "            work(item)\n"
        "        except Exception:\n"
        "            continue\n"
        "    try:\n"
        "        work()\n"
        "    except:\n"
        "        pass\n"
        "    try:\n"
        "        work()\n"
        "    except Exception as exc:\n"
        "        return None\n"
        "    try:\n"
        "        work()\n"
        "    except Exception:\n"
        "        return 7\n"
    )
    assert silent_swallow_lines(source) == [5, 9, 13, 17]


def test_strings_and_comments_are_not_counted_as_swallows() -> None:
    source = (
        '"""except Exception:\n    pass"""\n'
        "# except Exception: return None\n"
        "value = 'except Exception: pass'\n"
    )
    assert silent_swallow_lines(source) == []


@pytest.mark.parametrize(
    "body",
    [
        "return log_swallowed_failure(_LOG, event='e', stage='s', exc=exc)",
        "return _LOG.warning('w')",
        "return logger.warning('w')",
        "return log.warning('w')",
        "return logging.warning('w')",
    ],
)
def test_block_with_logging_call_is_not_counted(body: str) -> None:
    source = (
        "def f():\n"
        "    try:\n"
        "        work()\n"
        "    except Exception as exc:\n"
        f"        {body}\n"
    )
    assert silent_swallow_lines(source) == []


def test_standard_logged_swallow_is_not_counted() -> None:
    source = (
        "def f():\n"
        "    try:\n"
        "        work()\n"
        "    except Exception as exc:\n"
        "        log_swallowed_failure(_LOG, event='e', stage='s', exc=exc)\n"
        "        return None\n"
    )
    assert silent_swallow_lines(source) == []


@pytest.mark.parametrize(
    "header",
    [
        "except (KeyError, ValueError):",
        "except FileNotFoundError:",
        "except ValueError as exc:",
        "except BaseException:",
        "except (Exception, ValueError):",
    ],
)
def test_expected_or_narrow_exceptions_are_not_counted(header: str) -> None:
    source = (
        "def f():\n"
        "    try:\n"
        "        work()\n"
        f"    {header}\n"
        "        return None\n"
    )
    assert silent_swallow_lines(source) == []


def test_handler_with_extra_statement_is_not_counted() -> None:
    source = (
        "def f():\n"
        "    try:\n"
        "        work()\n"
        "    except Exception:\n"
        "        value = 1\n"
        "        return value\n"
    )
    assert silent_swallow_lines(source) == []


def test_ratchet_catches_new_file_and_names_line_and_helper(tmp_path: Path) -> None:
    relative = _write_source(
        tmp_path,
        "apps/padiem-chat/app/new_file.py",
        "def f():\n    try:\n        work()\n    except Exception:\n        return None\n",
    )
    failures = ratchet_failures(tmp_path, {})
    text = "\n".join(failures)
    assert f"{relative}:4" in text
    assert _HELPER_MESSAGE in text
    assert "기준을 낮춰 달라" in text


def test_ratchet_catches_growth_in_existing_file(tmp_path: Path) -> None:
    relative = _write_source(
        tmp_path,
        "apps/padiem-ai-engine/app/grown.py",
        "def f():\n"
        "    try:\n        work()\n    except Exception:\n        pass\n"
        "    try:\n        work()\n    except:\n        return None\n",
    )
    failures = ratchet_failures(tmp_path, {relative: 1})
    text = "\n".join(failures)
    assert f"{relative}:4" in text
    assert f"{relative}:8" in text
    assert "조용한 삼킴 2개(기준 1개)" in text
    assert _HELPER_MESSAGE in text


def test_ratchet_allows_equal_and_shrunk_counts_without_rewriting_baseline(
    tmp_path: Path,
) -> None:
    relative = _write_source(
        tmp_path,
        "apps/korean-ai-platform/app/stable.py",
        "def f():\n    try:\n        work()\n    except Exception:\n        continue\n",
    )
    baseline = {relative: 2}
    assert ratchet_failures(tmp_path, baseline) == []
    assert baseline == {relative: 2}
    assert ratchet_failures(tmp_path, {relative: 1}) == []


def test_scan_tree_covers_all_three_apps_and_skips_tests(tmp_path: Path) -> None:
    source = "def f():\n    try:\n        work()\n    except Exception:\n        pass\n"
    chat = _write_source(tmp_path, "apps/padiem-chat/app/a.py", source)
    engine = _write_source(tmp_path, "apps/padiem-ai-engine/app/b.py", source)
    platform = _write_source(tmp_path, "apps/korean-ai-platform/app/c.py", source)
    _write_source(tmp_path, "apps/padiem-chat/app/tests/test_bad.py", source)
    _write_source(tmp_path, "apps/padiem-ai-engine/app/test/test_bad.py", source)
    assert scan_tree(tmp_path) == {
        chat: [4],
        engine: [4],
        platform: [4],
    }

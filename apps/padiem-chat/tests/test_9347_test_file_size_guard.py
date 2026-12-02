"""시험 파일 크기 가드 (#9347).

리팩터링 기준(파일 500~1,000줄)을 시험 파일에도 적용한다.
- 시험 파일 = 경로에 tests/ 또는 test/ 디렉터리가 있는 *.py·*.js·*.mjs·*.ts,
  그리고 .github/tests/ 아래 파일.
- fixtures/ 아래 파일은 데이터라서 뺀다.
- 500줄 초과는 경고, 1,000줄 초과는 실패.
- 이미 1,000줄을 넘던 파일은 `_test_file_size_caps.TEST_FILE_CAPS` 의
  "지금 줄 수 + 100" 개별 상한으로 묶는다. 상한 상향 금지, 쪼개기는 별도 차례다.

줄 수는 기존 가드와 같이 splitlines() 로 센다.
이 파일과 상한 사전 파일은 가드 대상에서 이름으로 뺀다.
"""
from __future__ import annotations

import importlib.util
import os
import warnings
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
_EXTS = tuple("." + ext for ext in ("py", "js", "mjs", "ts"))
_IGNORED_NAMES = {"_test_file_size_caps.py", "test_9347_test_file_size_guard.py"}
# 저장소 파일만 본다. 실행 환경이 만든 .venv/site-packages·node_modules 등은 대상이 아니다.
_SKIP_DIRS = {".git", ".venv", "venv", "site-packages", "node_modules", "dist", "__pycache__", ".pytest_cache"}

FAIL_MSG = ("시험 파일이 상한을 넘었다. 상한은 커지는 것을 알리는 장치이므로 "
            "쪼개지 말고 새 시험 파일로 나눈다. 상한 상향 금지(#9347).")


def _load_caps() -> dict[str, int]:
    path = Path(__file__).with_name("_test_file_size_caps.py")
    spec = importlib.util.spec_from_file_location("_test_file_size_caps", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return dict(module.TEST_FILE_CAPS)


TEST_FILE_CAPS = _load_caps()


def _lines(path: Path) -> int:
    return len(path.read_text(encoding="utf-8").splitlines())


def _is_test_file(rel: str) -> bool:
    parts = Path(rel).parts
    if not rel.endswith(_EXTS):
        return False
    if "fixtures" in parts[:-1]:
        return False
    return "tests" in parts[:-1] or "test" in parts[:-1] or rel.startswith(".github/tests/")


def _collect(root: Path) -> list[tuple[str, int]]:
    found: list[tuple[str, int]] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
        for name in sorted(filenames):
            path = Path(dirpath) / name
            rel = path.relative_to(root).as_posix()
            if not _is_test_file(rel):
                continue
            if name in _IGNORED_NAMES:
                continue
            found.append((rel, _lines(path)))
    found.sort()
    return found


def _judge(
    files: list[tuple[str, int]],
    caps: dict[str, int],
    warn: bool = False,
) -> list[str]:
    failures: list[str] = []
    for rel, n in files:
        cap = caps.get(rel, 1000)
        if n > cap:
            failures.append(f"{rel} {n} > {cap}")
        elif n > 500 and warn:
            warnings.warn(f"{rel} {n} lines (>500). 새 시험은 새 파일로. {FAIL_MSG}")
    return failures


def test_test_files_stay_under_cap() -> None:
    failures = _judge(_collect(ROOT), TEST_FILE_CAPS, warn=True)
    assert not failures, f"{FAIL_MSG}\n" + "\n".join(failures)


def test_guard_itself_new_file_over_1000_fails(tmp_path: Path) -> None:
    d = tmp_path / "tests"
    d.mkdir()
    (d / "test_new.py").write_text("\n".join(["x"] * 1001) + "\n", encoding="utf-8")
    failures = _judge(_collect(tmp_path), {})
    assert failures and "test_new.py 1001 > 1000" in failures[0]


def test_guard_itself_capped_file_over_cap_fails(tmp_path: Path) -> None:
    d = tmp_path / "tests"
    d.mkdir()
    name = "test_big.py"
    (d / name).write_text("\n".join(["x"] * 1101) + "\n", encoding="utf-8")
    caps = {f"tests/{name}": 1100}
    failures = _judge(_collect(tmp_path), caps)
    assert failures and f"tests/{name} 1101 > 1100" in failures[0]


def test_guard_itself_fixtures_are_ignored(tmp_path: Path) -> None:
    d = tmp_path / "tests" / "fixtures"
    d.mkdir(parents=True)
    (d / "test_data.py").write_text("\n".join(["x"] * 3000) + "\n", encoding="utf-8")
    assert _collect(tmp_path) == []
    assert _judge(_collect(tmp_path), {}) == []


def test_guard_itself_over_500_warns_only(tmp_path: Path) -> None:
    d = tmp_path / "tests"
    d.mkdir()
    (d / "test_mid.py").write_text("\n".join(["x"] * 501) + "\n", encoding="utf-8")
    files = _collect(tmp_path)
    assert [n for _, n in files] == [501]
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        failures = _judge(files, {}, warn=True)
    assert failures == []
    assert any("501" in str(w.message) for w in caught)

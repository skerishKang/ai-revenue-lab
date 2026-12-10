"""Cross-platform test entry defaults for the Windows lanes.

Only one thing changes here and only on Windows: pytest's default temporary
root is ``%LOCALAPPDATA%\\Temp\\pytest-of-<user>``, which this fleet's Windows
accounts cannot write (WinError 5), so every ``tmp_path`` test errors before it
runs. Windows uses a short, user/process-specific directory under
``%SystemDrive%\\pt`` (override the parent with ``PADIEM_PYTEST_TEMP_ROOT``).
An explicit ``--basetemp`` wins. Linux and macOS keep pytest's own default.
"""
from __future__ import annotations

import os
import time
from pathlib import Path

# Internal audit H2 (2026-11-10): the compatibility-cookie user-row check is
# enforced in production (startup gate + request-time refusal). This suite's
# store doubles are partial and answer nothing for user rows, so the test
# process turns the enforcement off explicitly here — the one test-suite
# switch — while suites that exercise the check itself turn it back on in
# their own settings.
os.environ.setdefault("PADIEM_CHAT_SESSION_USER_ROW_CHECK", "false")

# Keep the full default basetemp below 20 characters: the deepest test
# suffix is 239 characters and Windows still enforces the 259-character limit.
def _temp_root() -> Path:
    return Path(os.environ.get(
        "PADIEM_PYTEST_TEMP_ROOT",
        os.environ.get("SystemDrive", "C:") + "\\pt",
    ))


def _user_key() -> str:
    import getpass
    import hashlib

    user = os.environ.get("USERDOMAIN", "") + "\\" + getpass.getuser()
    return hashlib.sha256(user.encode("utf-8")).hexdigest()[:4]


def _windows_basetemp() -> Path:
    return _temp_root() / f"c{_user_key()}{os.getpid():x}"


# #9695: stale own-session basetemp folders are pruned at session start so
# %SystemDrive%\pt stops growing without bound (one PC accumulated ~48GB of
# c<hash><pid> folders). Only this suite's own c<user-hash><pid-hex> folders
# older than the window are candidates; the current session's folder is
# never touched, and links (symlinks and junctions) are unlinked themselves,
# never followed into. A clean exit also removes this session's own folder;
# anything a crash leaves behind is caught by the next session's prune.
_STALE_BASETEMP_SECONDS = 48 * 3600  # tier-limit-keep: 3 48h age before an own basetemp folder is pruned (#9695)
_REPARSE_POINT_ATTR = 0x400  # FILE_ATTRIBUTE_REPARSE_POINT: marks symlinks and junctions alike.

_SESSION_BASETEMP: Path | None = None


def _is_reparse_point(path: Path) -> bool:
    """True for symlinks and junctions (Python 3.11 reports junctions as dirs)."""
    try:
        if path.is_symlink():
            return True
        attrs = getattr(path.lstat(), "st_file_attributes", 0)
        if attrs & _REPARSE_POINT_ATTR:
            return True
        is_junction = getattr(path, "is_junction", None)
        return bool(is_junction is not None and is_junction())
    except (OSError, RuntimeError):
        return True  # fail closed: an entry we cannot inspect is unlinked, never entered


def _remove_entry(path: Path) -> None:
    """Remove a file, directory tree, or link without ever following a link."""
    if _is_reparse_point(path):
        try:
            path.unlink()
        except IsADirectoryError:
            path.rmdir()
        return
    if path.is_dir():
        for child in path.iterdir():
            _remove_entry(child)
        path.rmdir()
        return
    path.unlink()


def _is_own_basetemp_name(name: str, prefix: str, user_key: str) -> bool:
    token = prefix + user_key
    if not name.startswith(token):
        return False
    rest = name[len(token):]
    return bool(rest) and all(ch in "0123456789abcdef" for ch in rest)


def _prune_stale_basetemps(
    root: Path,
    prefix: str,
    user_key: str,
    current: Path | None,
    *,
    now: float | None = None,
) -> int:
    """#9695: delete only this suite's basetemp items older than the window.

    Other programs' folders, other users' folders, fresh folders, and the
    current session's folder stay. Failures skip one item and continue.
    Returns how many items were removed.
    """
    try:
        entries = list(root.iterdir())
    except OSError:
        return 0
    cutoff = (time.time() if now is None else now) - _STALE_BASETEMP_SECONDS
    current_key: Path | None = None
    if current is not None:
        try:
            current_key = current.resolve()
        except (OSError, RuntimeError):
            current_key = current
    removed = 0
    skipped = 0
    for entry in entries:
        if not _is_own_basetemp_name(entry.name, prefix, user_key):
            continue
        if current_key is not None:
            try:
                if entry.resolve() == current_key:
                    continue
            except (OSError, RuntimeError):
                pass
        try:
            stale = entry.lstat().st_mtime < cutoff
        except OSError:
            skipped += 1
            continue
        if not stale:
            continue
        try:
            _remove_entry(entry)
            removed += 1
        except OSError:
            skipped += 1
    if skipped:
        print(f"[#9695] stale basetemp prune skipped {skipped} item(s) under {root}")
    return removed


def pytest_configure(config) -> None:
    """Use a short, user/process-specific root unless --basetemp was given.

    #9695: first prune this suite's stale folders under the temp root, then
    claim this session's folder (an explicit --basetemp is never deleted).
    """
    if os.name != "nt":
        return
    global _SESSION_BASETEMP
    root = _temp_root()
    key = _user_key()
    explicit = config.option.basetemp
    current = Path(explicit) if explicit else root / f"c{key}{os.getpid():x}"
    _prune_stale_basetemps(root, "c", key, current)
    if explicit:
        return
    current.mkdir(parents=True, exist_ok=True)
    _SESSION_BASETEMP = current
    config.option.basetemp = str(current)


def pytest_sessionfinish(session, exitstatus) -> None:
    """#9695: a clean exit removes this session's own basetemp folder."""
    target = _SESSION_BASETEMP
    if target is None:
        return
    try:
        _remove_entry(target)
    except OSError as exc:
        print(f"[#9695] own basetemp cleanup skipped: {target} ({exc})")


# 261106 · the subject→product_user reverse-lookup cache added in
# perf/identity-resolve-subject-261106 is process-wide on purpose (it removes
# one Control-Plane DO RPC per repeated request). Every test therefore starts
# with an empty cache, so suites never observe each other's entries and
# response-shape tests still reach the RPC path.
import pytest


# 2026-11-09 · #7216 R5 1단계: app.js는 설정·사이드바 구역을 두 모듈 파일에서
# 가져온다. 실제 페이지는 index.html이 모듈을 먼저 로드하지만, 기존 Node
# 하네스 다수는 app.js 한 파일만 vm에 넣는다. 테스트 전용 preload가 하네스의
# app.js 읽기에 두 모듈을 앞에 붙여 같은 로드 순서를 재현한다(제품 코드 불변).
_NODE_PRELOAD = Path(__file__).resolve().parent / "tests" / "_node_appjs_modules_preload.js"


@pytest.fixture(autouse=True)
def _r5_node_module_preload(monkeypatch):
    if not _NODE_PRELOAD.exists():
        return
    existing = os.environ.get("NODE_OPTIONS", "").strip()
    flag = f"--require {_NODE_PRELOAD.as_posix()}"
    monkeypatch.setenv("NODE_OPTIONS", f"{existing} {flag}".strip())


@pytest.fixture(autouse=True)
def _fresh_identity_subject_cache():
    try:
        from app.control_plane_identity_worker import _product_user_cache
    except Exception:
        yield
        return
    _product_user_cache.clear()
    yield
    _product_user_cache.clear()


# 261109 · #6828 3단계: the registry switch is mandatory and the repository
# ships no model value. An unconfigured test process runs as a switched host
import _registry_switch_default as _registry_switch

_registry_switch.ensure_default_registry_switch()

"""Cross-platform test entry defaults for the Windows lanes.

Only one thing changes here and only on Windows: pytest's default temporary
root is ``%LOCALAPPDATA%\\Temp\\pytest-of-<user>``, which this fleet's Windows
accounts cannot write (WinError 5), so every ``tmp_path`` test errors before it
runs. Windows uses a short, user/process-specific directory under
``%SystemDrive%\\pt`` (override the parent with ``PADIEM_PYTEST_TEMP_ROOT``).
An explicit ``--basetemp`` wins. Linux and macOS keep pytest's own default.
"""
from __future__ import annotations

import ctypes
import os
import stat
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


# #9695 + 261224: own-session basetemp folders are pruned at session start so
# %SystemDrive%\pt stops growing without bound (one PC accumulated ~48GB of
# c<hash><pid> folders). A folder named c<user-hash><pid-hex> belongs to the
# session carrying that pid: when the pid is confirmed dead the folder goes at
# once instead of waiting out the window, because a pid may have been recycled
# by another program and an alive (or unverifiable) pid must never be deleted
# on a hunch. Only this suite's own folders are candidates; the current
# session's folder is never touched, and links (symlinks and junctions) are
# unlinked themselves, never followed into. A clean exit also removes this
# session's own folder; anything a crash leaves behind is caught by the next
# session's prune.
_STALE_BASETEMP_SECONDS = 48 * 3600  # tier-limit-keep: 3 48h age before an own basetemp folder is pruned (#9695)
_REPARSE_POINT_ATTR = 0x400  # FILE_ATTRIBUTE_REPARSE_POINT: marks symlinks and junctions alike.
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000  # OpenProcess right needed to read a process exit code.
_STILL_ACTIVE = 259  # GetExitCodeProcess value while a process is still running.
_ERROR_ACCESS_DENIED = 5
_ERROR_INVALID_PARAMETER = 87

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


def _pid_alive(pid: int) -> bool | None:
    """True if pid runs, False if it is gone, None if it cannot be told.

    Windows: OpenProcess + GetExitCodeProcess. A confirmed-dead pid frees its
    folder at once; an alive pid (possibly recycled by another program) or an
    unknown one falls back to the age rule. POSIX: signal 0 probes existence;
    EPERM means the process exists under another owner.
    """
    if pid <= 0:
        return None
    if os.name == "nt":
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = ctypes.c_void_p
        kernel.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        kernel.GetExitCodeProcess.restype = ctypes.c_int
        kernel.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
        kernel.CloseHandle.restype = ctypes.c_int
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        handle = kernel.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            error = ctypes.get_last_error()
            if error == _ERROR_ACCESS_DENIED:
                return None  # it exists; we just cannot ask it
            if error == _ERROR_INVALID_PARAMETER:
                return False  # no process with this pid any more
            return None  # anything else: cannot tell, let the age rule decide
        try:
            code = ctypes.c_uint32()
            if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)):
                return None
            return code.value == _STILL_ACTIVE
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # it exists, under another owner
    except OSError:
        return None
    return True


def _unlink_entry(path: Path) -> None:
    """Unlink a file or link, clearing a read-only attribute and retrying once."""
    try:
        path.unlink()
    except PermissionError:
        os.chmod(path, stat.S_IWRITE)
        path.unlink()


def _rmdir_entry(path: Path) -> None:
    """Remove an empty directory, clearing a read-only attribute and retrying."""
    try:
        path.rmdir()
    except PermissionError:
        os.chmod(path, stat.S_IWRITE)
        path.rmdir()


def _remove_entry(path: Path) -> None:
    """Remove a file, directory tree, or link without ever following a link.

    Read-only entries (git objects and the like) refuse the first delete;
    the attribute is cleared and the delete retried once (#261224).
    """
    if _is_reparse_point(path):
        try:
            _unlink_entry(path)
        except IsADirectoryError:
            _rmdir_entry(path)
        return
    if path.is_dir():
        for child in path.iterdir():
            _remove_entry(child)
        _rmdir_entry(path)
        return
    _unlink_entry(path)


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
    alive=None,
) -> int:
    """Delete this suite's basetemp items whose process is gone, plus stale ones.

    A folder named <prefix><user-hash><pid-hex> belongs to the session whose
    pid it carries. A confirmed-dead pid removes the folder at once — no 48h
    wait for crash leftovers. An alive pid (it may have been recycled by
    another program) or one that cannot be checked falls back to the age rule
    as before. Other programs' folders, other users' folders, and the current
    session's folder stay. Failures skip one item and continue. Returns how
    many items were removed.
    """
    try:
        entries = list(root.iterdir())
    except OSError:
        return 0
    if alive is None:
        alive = _pid_alive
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
        pid = int(entry.name[len(prefix) + len(user_key):], 16)
        if pid > 0 and alive(pid) is False:
            try:
                _remove_entry(entry)
                removed += 1
            except OSError:
                skipped += 1
            continue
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

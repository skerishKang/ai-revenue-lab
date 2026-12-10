"""#9695: session-start prune of stale own basetemp folders.

Both Windows lanes (chat ``c<hash><pid>``, mesh-queue ``q<hash><pid>``) keep
their prune helper in their own conftest; this file loads each conftest by
path and drives the same pure function against a synthetic temp root, so the
contract is pinned on every platform (the junction case needs Windows cmd).
"""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[3]
_HOUR = 3600
_USER_KEY = "a1b2"


def _load_conftest(module_name: str, relative: str):
    path = _REPO_ROOT / relative
    spec = importlib.util.spec_from_file_location(module_name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module", params=[
    ("chat", "apps/padiem-chat/conftest.py", "c"),
    ("mesh", "apps/padiem-mesh-queue/conftest.py", "q"),
], ids=["chat-c", "mesh-q"])
def lane(request):
    label, relative, prefix = request.param
    module = _load_conftest(f"_pt9695_{label}_conftest", relative)
    return module, prefix


def _folder(root: Path, name: str, age_seconds: float, *, now: float) -> Path:
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "payload.txt").write_text("x", encoding="utf-8")
    stamp = now - age_seconds
    os.utime(folder, (stamp, stamp))
    return folder


def test_only_stale_own_folders_are_pruned(lane, tmp_path):
    module, prefix = lane
    now = time.time()
    stale_own = _folder(tmp_path, f"{prefix}{_USER_KEY}dead", 49 * _HOUR, now=now)
    fresh_own = _folder(tmp_path, f"{prefix}{_USER_KEY}beef", 1 * _HOUR, now=now)
    other_program = _folder(tmp_path, "some-other-tool", 49 * _HOUR, now=now)
    other_user = _folder(tmp_path, f"{prefix}ffffdead", 49 * _HOUR, now=now)
    bad_suffix = _folder(tmp_path, f"{prefix}{_USER_KEY}zzzz", 49 * _HOUR, now=now)

    removed = module._prune_stale_basetemps(
        tmp_path, prefix, _USER_KEY, current=None, now=now)

    assert removed == 1
    assert not stale_own.exists()
    assert fresh_own.exists()
    assert other_program.exists()
    assert other_user.exists()
    assert bad_suffix.exists()


def test_current_session_folder_survives_even_when_old(lane, tmp_path):
    module, prefix = lane
    now = time.time()
    current = _folder(tmp_path, f"{prefix}{_USER_KEY}cafe", 72 * _HOUR, now=now)
    stale = _folder(tmp_path, f"{prefix}{_USER_KEY}dead", 72 * _HOUR, now=now)

    removed = module._prune_stale_basetemps(
        tmp_path, prefix, _USER_KEY, current=current, now=now)

    assert removed == 1
    assert current.exists()
    assert not stale.exists()


def test_missing_root_prunes_nothing(lane, tmp_path):
    module, prefix = lane
    assert module._prune_stale_basetemps(
        tmp_path / "does-not-exist", prefix, _USER_KEY, current=None) == 0


def _junction(link: Path, target: Path) -> bool:
    if link.exists() or link.is_symlink():
        subprocess.run(["cmd", "/c", "rmdir", str(link)], capture_output=True)
    result = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True)
    return result.returncode == 0


@pytest.mark.skipif(sys.platform != "win32", reason="junctions need Windows cmd")
def test_prune_never_follows_a_junction_inside_a_stale_folder(lane, tmp_path):
    module, prefix = lane
    now = time.time()
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "keep-me.txt"
    sentinel.write_text("outside content", encoding="utf-8")

    stale = _folder(tmp_path, f"{prefix}{_USER_KEY}dead", 49 * _HOUR, now=now)
    assert _junction(stale / "link", outside) is True
    # Creating the junction refreshes the parent; re-age it so it is stale.
    stamp = now - 49 * _HOUR
    os.utime(stale, (stamp, stamp))

    removed = module._prune_stale_basetemps(
        tmp_path, prefix, _USER_KEY, current=None, now=now)

    assert removed == 1
    assert not stale.exists()
    assert sentinel.read_text(encoding="utf-8") == "outside content"
    assert outside.exists()
